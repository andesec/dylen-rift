//! A connection whose first bytes can be looked at before deciding what to do with it.

use std::io;

use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

pub trait Stream: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> Stream for T {}

const CHUNK: usize = 16 * 1024;
/// A first line longer than this isn't one.
const LONGEST_LINE: usize = 8 * 1024;
/// So much is read ahead from a side that has to wait.
const LONGEST_LEAD: usize = 256 * 1024;

pub struct Pipe {
    /// Bytes that arrived and weren't used yet.
    pub waiting: Vec<u8>,
    pub io: Box<dyn Stream>,
}

impl Pipe {
    pub fn new(io: impl Stream + 'static) -> Self {
        Self { waiting: Vec::new(), io: Box::new(io) }
    }

    /// Waits for more bytes. 0 means there won't be any.
    pub async fn fill(&mut self) -> io::Result<usize> {
        fill(&mut self.io, &mut self.waiting).await
    }

    /// Returns when the other side has gone. Keeps what it says until then, up to a limit.
    pub async fn hung_up(&mut self) {
        while self.waiting.len() < LONGEST_LEAD {
            if !matches!(self.fill().await, Ok(count) if count > 0) {
                return;
            }
        }
        std::future::pending().await
    }
}

/// Giving up halfway loses nothing: what arrived is in `waiting`.
pub async fn fill(from: &mut (impl AsyncRead + Unpin), waiting: &mut Vec<u8>) -> io::Result<usize> {
    waiting.reserve(CHUNK);
    from.read_buf(waiting).await
}

/// TLS needs its bytes back, so a pipe can be read like any stream.
impl AsyncRead for Pipe {
    fn poll_read(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
        buf: &mut tokio::io::ReadBuf<'_>,
    ) -> std::task::Poll<io::Result<()>> {
        if self.waiting.is_empty() {
            return std::pin::Pin::new(&mut self.io).poll_read(cx, buf);
        }
        let count = self.waiting.len().min(buf.remaining());
        buf.put_slice(&self.waiting[..count]);
        self.waiting.drain(..count);
        std::task::Poll::Ready(Ok(()))
    }
}

impl AsyncWrite for Pipe {
    fn poll_write(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
        buf: &[u8],
    ) -> std::task::Poll<io::Result<usize>> {
        std::pin::Pin::new(&mut self.io).poll_write(cx, buf)
    }

    fn poll_flush(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<io::Result<()>> {
        std::pin::Pin::new(&mut self.io).poll_flush(cx)
    }

    fn poll_shutdown(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<io::Result<()>> {
        std::pin::Pin::new(&mut self.io).poll_shutdown(cx)
    }
}

/// What the first bytes of a connection say about it.
#[derive(Debug, PartialEq, Eq)]
pub enum Words {
    Tls,
    Http,
    /// A web request, but not one Rift can read. It could ask for any host or path.
    Unclear,
    /// `like_web`: it isn't HTTP as Rift reads it, but a server might take it for that.
    Other { like_web: bool },
    /// It closed without a word.
    Nothing,
}

/// Waits until one side has said enough. In some protocols, such as SSH, the server speaks first.
pub async fn first_words(client: &mut Pipe, target: &mut Pipe) -> Words {
    let mut blank = false;
    loop {
        if let Some(words) = judge(&client.waiting) {
            return words;
        }
        // Some services answer an empty line, and web servers skip it before a request.
        if !client.waiting.is_empty() && client.waiting.iter().all(is_line_end) {
            if target.io.write_all(&client.waiting).await.is_err() || target.io.flush().await.is_err()
            {
                return Words::Nothing;
            }
            client.waiting.clear();
            blank = true;
        }
        tokio::select! {
            biased;
            got = client.fill() => match got {
                Ok(count) if count > 0 => {}
                _ if client.waiting.is_empty() => return Words::Nothing,
                _ => return Words::Other { like_web: true },
            },
            got = target.fill(), if client.waiting.is_empty() => match got {
                Ok(count) if count > 0 => return Words::Other { like_web: blank },
                _ => return Words::Nothing,
            },
        }
    }
}

const METHODS: [&str; 9] =
    ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH", "TRACE", "CONNECT"];

fn is_line_end(byte: &u8) -> bool {
    matches!(byte, b'\r' | b'\n')
}

/// `None` when there isn't enough to tell.
fn judge(bytes: &[u8]) -> Option<Words> {
    match bytes {
        [0x16, 0x03, ..] => return Some(Words::Tls),
        [0x16] => return None,
        _ => {}
    }
    // Servers skip empty lines before a request.
    let start = bytes.iter().position(|byte| !is_line_end(byte))?;
    let bytes = &bytes[start..];
    if !bytes[0].is_ascii_graphic() {
        return Some(if bytes[0].is_ascii_whitespace() {
            Words::Unclear
        } else {
            Words::Other { like_web: false }
        });
    }
    let end = bytes.iter().position(|byte| *byte == b'\n');
    let line = String::from_utf8_lossy(&bytes[..end.unwrap_or(bytes.len())]).to_ascii_uppercase();
    let first = line.split_whitespace().next().unwrap_or_default();
    let like_web = METHODS.contains(&first);
    if line.trim_end().contains(|c: char| c.is_ascii_control() && c != '\t') {
        // Many protocols that aren't text happen to start with a letter, and have no lines.
        return Some(Words::Other { like_web });
    }
    if end.is_none() {
        // Long addresses exist. What reads the request knows how long is too long.
        let is_request = line.contains(' ') && first.bytes().all(is_method);
        return (bytes.len() > LONGEST_LINE)
            .then_some(if is_request { Words::Http } else { Words::Other { like_web: true } });
    }
    if line.contains(" HTTP/1.") {
        return Some(Words::Http);
    }
    // HTTP/2 without TLS names its host in a form Rift doesn't read.
    if line.contains("HTTP/") {
        return Some(Words::Unclear);
    }
    // HTTP/0.9, and whatever else a forgiving server would answer.
    Some(Words::Other { like_web })
}

/// What the name of a method can consist of.
fn is_method(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&byte)
}

/// Copies both ways until both are done. Returns how much went out and came back.
pub async fn relay(client: &mut Pipe, target: &mut Pipe) -> (u64, u64) {
    async fn one_way(
        mut from: impl AsyncRead + Unpin,
        waiting: &mut Vec<u8>,
        mut to: impl AsyncWrite + Unpin,
        count: &std::sync::atomic::AtomicU64,
    ) -> io::Result<()> {
        loop {
            if !waiting.is_empty() {
                to.write_all(waiting).await?;
                to.flush().await?;
                count.fetch_add(waiting.len() as u64, std::sync::atomic::Ordering::Relaxed);
                waiting.clear();
            }
            if fill(&mut from, waiting).await? == 0 {
                return to.shutdown().await;
            }
        }
    }
    let (sent, received) = Default::default();
    let (client_reads, client_writes) = tokio::io::split(&mut client.io);
    let (target_reads, target_writes) = tokio::io::split(&mut target.io);
    let _ = tokio::try_join!(
        one_way(client_reads, &mut client.waiting, target_writes, &sent),
        one_way(target_reads, &mut target.waiting, client_writes, &received),
    );
    (sent.into_inner(), received.into_inner())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_bytes_tell_what_a_connection_carries() {
        for (bytes, wanted) in [
            (&b"\x16\x03\x01\x02\x00"[..], Some(Words::Tls)),
            (b"\x16", None),
            (b"GET /admin", None),
            (b"GET / HTTP/1.1\r\n", Some(Words::Http)),
            (b"\r\n\r\nGET / HTTP/1.1\r\n", Some(Words::Http)),
            (b"PROPFIND / HTTP/1.1\n", Some(Words::Http)),
            (b"PRI * HTTP/2.0\r\n", Some(Words::Unclear)),
            (b"GET /admin\r\n", Some(Words::Other { like_web: true })),
            (b" GET / HTTP/1.1\r\n", Some(Words::Unclear)),
            (&[b"GET /?".as_slice(), &[b'a'; LONGEST_LINE]].concat(), Some(Words::Http)),
            (b"\r\n\r\n", None),
            (b":\x00\x00\x00\x01", Some(Words::Other { like_web: false })),
            (b"EHLO me\r\n", Some(Words::Other { like_web: false })),
            (b"\x00\x00\x00\x2f", Some(Words::Other { like_web: false })),
        ] {
            assert_eq!(judge(bytes), wanted, "{}", String::from_utf8_lossy(bytes));
        }
    }
}
