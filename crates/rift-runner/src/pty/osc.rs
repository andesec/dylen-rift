//! Chunk-safe OSC 133 (prompt/command/exit) and OSC 7 (working directory) scanner.
//!
//! Operates directly on raw PTY byte streams without corrupting invalid UTF-8 sequences
//! or blocking output delivery.

pub const MAX_BLOCK_CAPTURE_BYTES: usize = 256 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum OscMarker {
    PromptStart,
    CommandStart,
    CommandFinished { exit_code: i32 },
    CwdChanged { cwd: String },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ScanState {
    Ground,
    Esc,
    OscBody,
    OscEsc,
}

pub struct OscScanner {
    state: ScanState,
    buf: Vec<u8>,
}

impl Default for OscScanner {
    fn default() -> Self {
        Self::new()
    }
}

impl OscScanner {
    pub fn new() -> Self {
        Self {
            state: ScanState::Ground,
            buf: Vec::with_capacity(256),
        }
    }

    /// Scans an arbitrary raw byte chunk and emits any completed OSC 133 / OSC 7 markers.
    /// Handles markers split across chunk boundaries and caps internal buffering so malformed
    /// binary noise can never exhaust memory.
    pub fn feed(&mut self, bytes: &[u8]) -> Vec<OscMarker> {
        let mut markers = Vec::new();
        for &b in bytes {
            match self.state {
                ScanState::Ground => {
                    if b == 0x1b {
                        self.state = ScanState::Esc;
                    }
                }
                ScanState::Esc => {
                    if b == b']' {
                        self.buf.clear();
                        self.state = ScanState::OscBody;
                    } else if b == 0x1b {
                        self.state = ScanState::Esc;
                    } else {
                        self.state = ScanState::Ground;
                    }
                }
                ScanState::OscBody => {
                    if b == 0x07 {
                        if let Some(m) = parse_osc_payload(&self.buf) {
                            markers.push(m);
                        }
                        self.buf.clear();
                        self.state = ScanState::Ground;
                    } else if b == 0x1b {
                        self.state = ScanState::OscEsc;
                    } else if self.buf.len() < 4096 {
                        self.buf.push(b);
                    } else {
                        // Drop runaway unterminated OSC sequence cleanly.
                        self.buf.clear();
                        self.state = ScanState::Ground;
                    }
                }
                ScanState::OscEsc => {
                    if b == b'\\' {
                        if let Some(m) = parse_osc_payload(&self.buf) {
                            markers.push(m);
                        }
                        self.buf.clear();
                        self.state = ScanState::Ground;
                    } else if b == b']' {
                        self.buf.clear();
                        self.state = ScanState::OscBody;
                    } else {
                        self.buf.clear();
                        self.state = ScanState::Ground;
                    }
                }
            }
        }
        markers
    }
}

fn parse_osc_payload(raw: &[u8]) -> Option<OscMarker> {
    let text = std::str::from_utf8(raw).ok()?;
    let (code, rest) = text.split_once(';')?;
    match code {
        "133" => {
            if rest == "A" || rest.starts_with("A;") {
                Some(OscMarker::PromptStart)
            } else if rest == "C" || rest.starts_with("C;") {
                Some(OscMarker::CommandStart)
            } else if let Some(after) = rest.strip_prefix("D") {
                let exit_code = after
                    .strip_prefix(';')
                    .and_then(|s| s.split(';').next())
                    .and_then(|n| n.trim().parse::<i32>().ok())
                    .unwrap_or(0);
                Some(OscMarker::CommandFinished { exit_code })
            } else {
                None
            }
        }
        "7" => parse_osc7_cwd(rest).map(|cwd| OscMarker::CwdChanged { cwd }),
        _ => None,
    }
}

fn parse_osc7_cwd(uri: &str) -> Option<String> {
    let rest = uri.strip_prefix("file://")?;
    let path_start = rest.find('/')?;
    let encoded = &rest[path_start..];
    Some(percent_decode_lossy(encoded))
}

fn percent_decode_lossy(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(h), Some(l)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((h << 4) | l);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// Strips ANSI CSI/OSC escape sequences for readable, secret-scrubbed SQLite command card text.
pub fn strip_ansi_lossy(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == 0x1b {
            if i + 1 >= bytes.len() {
                break;
            }
            match bytes[i + 1] {
                b'[' => {
                    // CSI sequence ends with 0x40..=0x7e.
                    i += 2;
                    while i < bytes.len() && !(0x40..=0x7e).contains(&bytes[i]) {
                        i += 1;
                    }
                    i += 1;
                }
                b']' => {
                    // OSC sequence ends with BEL (0x07) or ST (ESC \).
                    i += 2;
                    while i < bytes.len() {
                        if bytes[i] == 0x07 {
                            i += 1;
                            break;
                        }
                        if bytes[i] == 0x1b && i + 1 < bytes.len() && bytes[i + 1] == b'\\' {
                            i += 2;
                            break;
                        }
                        i += 1;
                    }
                }
                _ => {
                    i += 2;
                }
            }
            continue;
        }
        if bytes[i] == b'\r' {
            i += 1;
            continue;
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Single-quotes an arbitrary value safely for POSIX `/bin/bash`.
#[cfg(target_os = "linux")]
pub fn posix_single_quote(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 2);
    out.push('\'');
    for ch in value.chars() {
        if ch == '\'' {
            out.push_str("'\\''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn osc_scanner_handles_split_chunks_and_binary_noise() {
        let mut scanner = OscScanner::new();
        assert!(scanner.feed(b"hello \x1b]13").is_empty());
        let found = scanner.feed(b"3;A\x07prompt\x1b]7;file://box/workspaces/eng%201\x1b\\");
        assert_eq!(
            found,
            vec![
                OscMarker::PromptStart,
                OscMarker::CwdChanged {
                    cwd: "/workspaces/eng 1".into()
                }
            ]
        );
        let fin = scanner.feed(&[0xff, 0xfe, 0x1b, b']', b'1', b'3', b'3', b';', b'D', b';', b'2', 0x07]);
        assert_eq!(fin, vec![OscMarker::CommandFinished { exit_code: 2 }]);
    }

    #[test]
    fn strip_ansi_removes_csi_and_osc_without_losing_plain_text() {
        let cleaned = strip_ansi_lossy(b"\x1b]133;C\x07\x1b[32mOK\x1b[0m\r\n");
        assert_eq!(cleaned, "OK\n");
    }
}
