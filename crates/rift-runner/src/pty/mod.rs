mod interactive;
mod osc;

use std::io::{Read, Write};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use alacritty_terminal::event::VoidListener;
use alacritty_terminal::grid::Dimensions;
use alacritty_terminal::index::{Column, Line};
use alacritty_terminal::term::{Config as TermConfig, Term, TermMode};
use alacritty_terminal::vte::ansi::Processor as AnsiProcessor;
use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use core_domain::{
    MAX_RPC_FRAME_BYTES, PTY_TAG_EVENT, PTY_TAG_RAW, PtyClientMsg, PtyEvent,
};
use portable_pty::{native_pty_system, CommandBuilder, PtySize};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::mpsc;

use crate::pty::interactive::InteractiveDetector;
use crate::pty::osc::{
    MAX_BLOCK_CAPTURE_BYTES, OscMarker, OscScanner, posix_single_quote, strip_ansi_lossy,
};
use crate::workspace::{
    ensure_engagement_workspace, sanitize_relative_path, validate_slug,
};

struct ShadowDims {
    cols: usize,
    rows: usize,
}

impl Dimensions for ShadowDims {
    fn total_lines(&self) -> usize {
        self.rows
    }

    fn screen_lines(&self) -> usize {
        self.rows
    }

    fn columns(&self) -> usize {
        self.cols
    }
}

struct ShadowGrid {
    term: Term<VoidListener>,
    processor: AnsiProcessor,
}

impl ShadowGrid {
    fn new(cols: u16, rows: u16) -> Self {
        let dims = ShadowDims {
            cols: cols.max(20) as usize,
            rows: rows.max(5) as usize,
        };
        Self {
            term: Term::new(TermConfig::default(), &dims, VoidListener),
            processor: AnsiProcessor::new(),
        }
    }

    fn advance(&mut self, bytes: &[u8]) {
        self.processor.advance(&mut self.term, bytes);
    }

    fn resize(&mut self, cols: u16, rows: u16) {
        let dims = ShadowDims {
            cols: cols.max(20) as usize,
            rows: rows.max(5) as usize,
        };
        self.term.resize(dims);
    }

    fn alt_screen(&self) -> bool {
        self.term.mode().contains(TermMode::ALT_SCREEN)
    }

    fn snapshot_text(&self) -> String {
        let grid = self.term.grid();
        let rows = grid.screen_lines();
        let cols = grid.columns();
        let mut lines = Vec::with_capacity(rows);
        for r in 0..rows {
            let mut line = String::with_capacity(cols);
            for c in 0..cols {
                line.push(grid[Line(r as i32)][Column(c)].c);
            }
            lines.push(line.trim_end().to_string());
        }
        while lines.last().map(|l| l.is_empty()).unwrap_or(false) {
            lines.pop();
        }
        lines.join("\n")
    }
}

struct ActiveBlock {
    command_id: String,
    started_at: Instant,
    captured_bytes: usize,
}

fn write_shell_rcfile(workspace_dir: &str) -> std::io::Result<String> {
    let rc_path = format!("{workspace_dir}/.rift_bashrc");
    let rc_content = r#"# Dylen Rift OSC 133 + OSC 7 shell integration (auto-generated inside engagement workspace)
export TERM="${TERM:-xterm-256color}"
export HISTFILE="${HOME}/.rift_history"
export HISTCONTROL=ignoreboth
shopt -s histappend 2>/dev/null || true

__rift_last_rc=0
__rift_in_cmd=0
__rift_at_prompt=0

__rift_urlencode() {
  local s="$1"
  local i c
  for (( i=0; i<${#s}; i++ )); do
    c="${s:$i:1}"
    case "$c" in
      [a-zA-Z0-9.~_-/]) printf '%s' "$c" ;;
      *) printf '%%%02X' "'$c" ;;
    esac
  done
}

__rift_prompt_cmd() {
  __rift_last_rc=$?
  __rift_at_prompt=0
  if [ "$__rift_in_cmd" -eq 1 ]; then
    printf '\033]133;D;%s\007' "$__rift_last_rc"
    __rift_in_cmd=0
  fi
  printf '\033]7;file://rift%s\007' "$(__rift_urlencode "$PWD")"
  printf '\033]133;A\007'
  __rift_at_prompt=1
}

PROMPT_COMMAND=__rift_prompt_cmd
PS0='\e]133;C\a'
trap 'if [ "$__rift_at_prompt" -eq 1 ] && [ "$BASH_COMMAND" != "__rift_prompt_cmd" ]; then __rift_in_cmd=1; __rift_at_prompt=0; fi' DEBUG
PS1='\[\033[36m\]rift\[\033[0m\]:\[\033[34m\]\w\[\033[0m\]\$ '
"#;
    std::fs::write(&rc_path, rc_content)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&rc_path, std::fs::Permissions::from_mode(0o600));
    }
    Ok(rc_path)
}

#[cfg(target_os = "linux")]
fn build_shell_command(workspace_dir: &str, username: &str, uid: u32) -> CommandBuilder {
    let rcfile = format!("{workspace_dir}/.rift_bashrc");
    let mut cmd = if std::path::Path::new("/usr/bin/setpriv").exists() {
        let mut c = CommandBuilder::new("/usr/bin/setpriv");
        c.arg(format!("--reuid={uid}"));
        c.arg(format!("--regid={uid}"));
        c.arg("--clear-groups");
        c.arg("--no-new-privs");
        c.arg("--");
        c.arg("/bin/bash");
        c.arg("--rcfile");
        c.arg(&rcfile);
        c.arg("-i");
        c
    } else {
        let mut c = CommandBuilder::new("su");
        c.arg("-s");
        c.arg("/bin/bash");
        c.arg(username);
        c.arg("-c");
        c.arg(format!("/bin/bash --rcfile {} -i", posix_single_quote(&rcfile)));
        c
    };
    cmd.cwd(workspace_dir);
    cmd.env("HOME", workspace_dir);
    cmd.env("USER", username);
    cmd.env("TERM", "xterm-256color");
    cmd.env("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin");
    cmd
}

#[cfg(not(target_os = "linux"))]
fn build_shell_command(workspace_dir: &str, _username: &str, _uid: u32) -> CommandBuilder {
    let mut cmd = CommandBuilder::new("/bin/bash");
    cmd.arg("-i");
    cmd.cwd(workspace_dir);
    cmd.env("TERM", "xterm-256color");
    cmd
}

#[cfg(unix)]
fn send_sigint_to_pgid(pgid: Option<i32>) {
    #[cfg(target_os = "linux")]
    if let Some(id) = pgid {
        if id > 0 {
            // SAFETY: killpg with a validated positive process group id sends SIGINT
            // cleanly to the active foreground job without touching rift-runner.
            unsafe {
                libc::killpg(id, libc::SIGINT);
            }
        }
    }
    #[cfg(not(target_os = "linux"))]
    let _ = pgid;
}

#[cfg(unix)]
fn foreground_differs_from_shell(master_fd: Option<i32>, shell_pid: Option<u32>) -> bool {
    #[cfg(target_os = "linux")]
    if let (Some(fd), Some(spid)) = (master_fd, shell_pid) {
        // SAFETY: tcgetpgrp only inspects the foreground process group of the owned PTY fd.
        let fg = unsafe { libc::tcgetpgrp(fd) };
        return fg > 0 && fg as u32 != spid;
    }
    #[cfg(not(target_os = "linux"))]
    let _ = (master_fd, shell_pid);
    false
}

/// Runs a dedicated, length-prefixed binary PTY session attached to `bollard` stdio.
/// Emits `0x01` + raw coalesced bytes (~16ms window) and `0x02` + UTF-8 JSON `PtyEvent`.
pub async fn run_pty_session(slug: &str, cols: u16, rows: u16) -> std::io::Result<()> {
    validate_slug(slug).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e))?;

    let ws_info = ensure_engagement_workspace(slug)
        .map_err(|e| std::io::Error::other(e.to_string()))?;

    let _ = write_shell_rcfile(&ws_info.workspace_dir)?;
    #[cfg(target_os = "linux")]
    {
        let rc_path = format!("{}/.rift_bashrc", ws_info.workspace_dir);
        let owner = format!("{}:{}", ws_info.uid, ws_info.uid);
        let _ = std::process::Command::new("chown")
            .args([&owner, &rc_path])
            .status();
    }

    let pty_system = native_pty_system();
    let pair = pty_system
        .openpty(PtySize {
            rows: rows.max(5),
            cols: cols.max(20),
            pixel_width: 0,
            pixel_height: 0,
        })
        .map_err(|e| std::io::Error::other(format!("openpty failed: {e}")))?;

    let cmd = build_shell_command(&ws_info.workspace_dir, &ws_info.username, ws_info.uid);
    let mut child = pair
        .slave
        .spawn_command(cmd)
        .map_err(|e| std::io::Error::other(format!("spawn shell failed: {e}")))?;
    drop(pair.slave);

    let shell_pid = child.process_id();
    #[cfg(unix)]
    let master_fd = pair.master.as_raw_fd();
    #[cfg(not(unix))]
    let master_fd: Option<i32> = None;
    let mut pty_reader = pair
        .master
        .try_clone_reader()
        .map_err(|e| std::io::Error::other(format!("clone pty reader failed: {e}")))?;
    let pty_writer = Arc::new(Mutex::new(
        pair.master
            .take_writer()
            .map_err(|e| std::io::Error::other(format!("take pty writer failed: {e}")))?,
    ));
    let master = Arc::new(Mutex::new(pair.master));

    let shadow = Arc::new(Mutex::new(ShadowGrid::new(cols, rows)));
    let (raw_tx, mut raw_rx) = mpsc::channel::<Vec<u8>>(256);
    let (event_tx, mut event_rx) = mpsc::channel::<PtyEvent>(1024);
    let (exit_tx, mut exit_rx) = tokio::sync::oneshot::channel::<Option<i32>>();

    std::thread::spawn(move || {
        let mut buf = [0u8; 16384];
        loop {
            match pty_reader.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    if raw_tx.blocking_send(buf[..n].to_vec()).is_err() {
                        break;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
    });

    std::thread::spawn(move || {
        let code = child.wait().ok().map(|s| s.exit_code() as i32);
        let _ = exit_tx.send(code);
    });

    let _ = event_tx
        .send(PtyEvent::Ready {
            cwd: ws_info.workspace_dir.clone(),
            uid: ws_info.uid,
        })
        .await;

    let mut stdin = tokio::io::stdin();
    let mut stdout = tokio::io::stdout();
    let mut osc_scanner = OscScanner::new();
    let mut detector = InteractiveDetector::new();
    let mut active_block: Option<ActiveBlock> = None;
    let mut pending_dispatch: Option<(String, String)> = None;
    let mut current_cwd = ws_info.workspace_dir.clone();
    let mut paused = false;
    let mut raw_coalesce: Vec<u8> = Vec::with_capacity(32768);
    let mut flush_tick = tokio::time::interval(Duration::from_millis(16));
    let mut stdin_buf = Vec::<u8>::new();
    let mut read_chunk = [0u8; 8192];
    let mut seq: u64 = 0;

    loop {
        tokio::select! {
            Some(bytes) = raw_rx.recv() => {
                // 1. Update ANSI-resolved headless shadow grid.
                let alt_screen = if let Ok(mut grid) = shadow.lock() {
                    grid.advance(&bytes);
                    grid.alt_screen()
                } else {
                    false
                };
                detector.set_alt_screen(alt_screen);

                // 2. Capture bounded scrubbed text for active command block.
                if let Some(ref mut blk) = active_block {
                    if blk.captured_bytes < MAX_BLOCK_CAPTURE_BYTES {
                        let remaining = MAX_BLOCK_CAPTURE_BYTES - blk.captured_bytes;
                        let slice = &bytes[..bytes.len().min(remaining)];
                        let clean = strip_ansi_lossy(slice);
                        blk.captured_bytes += slice.len();
                        if !clean.is_empty() {
                            let _ = event_tx
                                .send(PtyEvent::BlockOutputChunk {
                                    command_id: blk.command_id.clone(),
                                    chunk: clean,
                                })
                                .await;
                        }
                    }
                }

                // 3. Scan OSC 133 / OSC 7 command markers.
                for marker in osc_scanner.feed(&bytes) {
                    match marker {
                        OscMarker::CwdChanged { cwd } => {
                            if cwd != current_cwd {
                                current_cwd = cwd.clone();
                                let _ = event_tx.try_send(PtyEvent::CwdChanged { cwd });
                            }
                        }
                        OscMarker::CommandStart => {
                            detector.on_command_started();
                            if let Some((cmd_id, cmd_text)) = pending_dispatch.take() {
                                let blk = ActiveBlock {
                                    command_id: cmd_id.clone(),
                                    started_at: Instant::now(),
                                    captured_bytes: 0,
                                };
                                active_block = Some(blk);
                                let _ = event_tx
                                    .send(PtyEvent::BlockStarted {
                                        command_id: cmd_id,
                                        is_dispatch: true,
                                        command: cmd_text,
                                        cwd: current_cwd.clone(),
                                    })
                                    .await;
                            } else {
                                seq += 1;
                                let cmd_id = format!("human-{seq}");
                                active_block = Some(ActiveBlock {
                                    command_id: cmd_id.clone(),
                                    started_at: Instant::now(),
                                    captured_bytes: 0,
                                });
                                let _ = event_tx
                                    .send(PtyEvent::BlockStarted {
                                        command_id: cmd_id,
                                        is_dispatch: false,
                                        command: "Shell command".into(),
                                        cwd: current_cwd.clone(),
                                    })
                                    .await;
                            }
                        }
                        OscMarker::CommandFinished { exit_code } => {
                            detector.on_prompt_returned();
                            if let Some(blk) = active_block.take() {
                                let duration_ms = blk.started_at.elapsed().as_millis() as u64;
                                let _ = event_tx
                                    .send(PtyEvent::BlockFinished {
                                        command_id: blk.command_id,
                                        exit_code,
                                        duration_ms,
                                    })
                                    .await;
                            }
                        }
                        OscMarker::PromptStart => {
                            detector.on_prompt_returned();
                        }
                    }
                }

                // 4. Coalesce raw bytes for ~16ms frame delivery (60fps, zero JSON bloat).
                raw_coalesce.extend_from_slice(&bytes);
                if raw_coalesce.len() >= 64 * 1024 {
                    write_pty_frame(&mut stdout, PTY_TAG_RAW, &raw_coalesce).await?;
                    raw_coalesce.clear();
                }
            }

            _ = flush_tick.tick() => {
                if !raw_coalesce.is_empty() {
                    write_pty_frame(&mut stdout, PTY_TAG_RAW, &raw_coalesce).await?;
                    raw_coalesce.clear();
                }
                detector.set_fg_pgrp_differs(foreground_differs_from_shell(master_fd, shell_pid));
                if let Some((interactive, reason)) = detector.evaluate() {
                    let _ = event_tx.try_send(PtyEvent::InteractiveChanged { interactive, reason });
                }
            }

            Some(ev) = event_rx.recv() => {
                if let Ok(json) = serde_json::to_vec(&ev) {
                    write_pty_frame(&mut stdout, PTY_TAG_EVENT, &json).await?;
                }
            }

            res = stdin.read(&mut read_chunk) => {
                match res {
                    Ok(0) => return Ok(()),
                    Ok(n) => {
                        stdin_buf.extend_from_slice(&read_chunk[..n]);
                        while stdin_buf.len() >= 4 {
                            let len = u32::from_be_bytes([
                                stdin_buf[0], stdin_buf[1], stdin_buf[2], stdin_buf[3]
                            ]) as usize;
                            if len == 0 || len > MAX_RPC_FRAME_BYTES {
                                return Ok(());
                            }
                            if stdin_buf.len() < 4 + len {
                                break;
                            }
                            let body: Vec<u8> = stdin_buf.drain(..4 + len).skip(4).collect();
                            let Ok(msg) = serde_json::from_slice::<PtyClientMsg>(&body) else {
                                let _ = event_tx.try_send(PtyEvent::Error {
                                    message: "Malformed terminal control frame".into(),
                                });
                                continue;
                            };
                            match msg {
                                PtyClientMsg::Input { data_b64 } => {
                                    if let Ok(bytes) = B64.decode(data_b64) {
                                        if let Ok(mut w) = pty_writer.lock() {
                                            let _ = w.write_all(&bytes);
                                            let _ = w.flush();
                                        }
                                    }
                                }
                                PtyClientMsg::Resize { cols: c, rows: r } => {
                                    if let Ok(m) = master.lock() {
                                        let _ = m.resize(PtySize {
                                            rows: r.max(5),
                                            cols: c.max(20),
                                            pixel_width: 0,
                                            pixel_height: 0,
                                        });
                                    }
                                    if let Ok(mut grid) = shadow.lock() {
                                        grid.resize(c, r);
                                    }
                                }
                                PtyClientMsg::RunCommand {
                                    command_id,
                                    command,
                                    ephemeral_env_file,
                                } => {
                                    if paused {
                                        let _ = event_tx.try_send(PtyEvent::Error {
                                            message: "Terminal is paused. Resume before running a queued command.".into(),
                                        });
                                        continue;
                                    }
                                    pending_dispatch = Some((command_id, command.clone()));
                                    let shell_line = if let Some(rel_env) = ephemeral_env_file {
                                        match sanitize_relative_path(&rel_env) {
                                            Ok(clean_rel) => {
                                                let full = format!("{}/{}", ws_info.workspace_dir, clean_rel.to_string_lossy());
                                                let q = posix_single_quote(&full);
                                                format!(" ( trap 'rm -f {q}' EXIT; set -a; [ -f {q} ] && . {q}; rm -f {q}; set +a; {command} )\r")
                                            }
                                            Err(_) => {
                                                let _ = event_tx.try_send(PtyEvent::Error {
                                                    message: "Rejected invalid temporary environment file path.".into(),
                                                });
                                                continue;
                                            }
                                        }
                                    } else {
                                        format!("{command}\r")
                                    };
                                    if let Ok(mut w) = pty_writer.lock() {
                                        let _ = w.write_all(shell_line.as_bytes());
                                        let _ = w.flush();
                                    }
                                }
                                PtyClientMsg::Interrupt => {
                                    if let Ok(mut w) = pty_writer.lock() {
                                        let _ = w.write_all(b"\x03");
                                        let _ = w.flush();
                                    }
                                    let pgid = master.lock().ok().and_then(|m| m.process_group_leader());
                                    send_sigint_to_pgid(pgid);
                                }
                                PtyClientMsg::Pause => {
                                    paused = true;
                                    pending_dispatch = None;
                                    if let Ok(mut w) = pty_writer.lock() {
                                        let _ = w.write_all(b"\x03");
                                        let _ = w.flush();
                                    }
                                    let pgid = master.lock().ok().and_then(|m| m.process_group_leader());
                                    send_sigint_to_pgid(pgid);
                                    let _ = event_tx.try_send(PtyEvent::PausedChanged { paused: true });
                                }
                                PtyClientMsg::Resume => {
                                    paused = false;
                                    let _ = event_tx.try_send(PtyEvent::PausedChanged { paused: false });
                                }
                                PtyClientMsg::Snapshot => {
                                    let text = shadow
                                        .lock()
                                        .map(|g| g.snapshot_text())
                                        .unwrap_or_default();
                                    let _ = event_tx.try_send(PtyEvent::Snapshot { text });
                                }
                                PtyClientMsg::Close => {
                                    let pgid = master.lock().ok().and_then(|m| m.process_group_leader());
                                    send_sigint_to_pgid(pgid);
                                    return Ok(());
                                }
                            }
                        }
                    }
                    Err(e) => return Err(e),
                }
            }

            Ok(code) = &mut exit_rx => {
                if !raw_coalesce.is_empty() {
                    let _ = write_pty_frame(&mut stdout, PTY_TAG_RAW, &raw_coalesce).await;
                }
                if let Ok(json) = serde_json::to_vec(&PtyEvent::Exited { exit_code: code }) {
                    let _ = write_pty_frame(&mut stdout, PTY_TAG_EVENT, &json).await;
                }
                return Ok(());
            }
        }
    }
}

async fn write_pty_frame(
    stdout: &mut tokio::io::Stdout,
    tag: u8,
    payload: &[u8],
) -> std::io::Result<()> {
    let total_len = (1 + payload.len()) as u32;
    stdout.write_all(&total_len.to_be_bytes()).await?;
    stdout.write_all(&[tag]).await?;
    stdout.write_all(payload).await?;
    stdout.flush().await
}
