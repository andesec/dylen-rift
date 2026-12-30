//! Reads web requests one at a time, checks each, and passes it on byte for byte.
//!
//! Servers forgive different mistakes. If one reads a request differently than Rift does, a path
//! the scope excludes could hide in it, so a request with more than one reading isn't sent.

use std::sync::Arc;
use std::time::{Duration, Instant};

use core_domain::{BlockedBy, Captured, Exchange, ExchangeOutcome, ScopePolicy};
use core_security::ScopeEnforcer;
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};

use super::pipe::{fill, Pipe};
use super::health::Failure;
use super::{
    blocked, connect, excludes_paths, exchange, outcome_of, ports, tls, Gateway, Place, PAID_FOR,
};

const LARGEST_HEAD: usize = 256 * 1024;
const MOST_HEADERS: usize = 256;
const LONGEST_CHUNK_LINE: usize = 8 * 1024;
/// So much of a body is kept. All of it is passed on.
const KEPT_BODY: usize = 2 * 1024 * 1024;
/// How long a target may take to answer when nothing else says so. Only there so that a connection
/// nobody waits for anymore ends one day.
const LONGEST_WAIT: Duration = Duration::from_secs(300);
/// Tells a program that its tunnel is open. Nuclei's raw requests read five bytes past the first
/// line before they go on, so without a header here they wait until the target hangs up.
pub const TUNNEL_OPEN: &str = "HTTP/1.1 200 Connection established\r\nProxy-Agent: Rift\r\n\r\n";

/// What is kept of an exchange while it goes through.
#[derive(Default)]
pub struct Taken {
    request_head: Vec<u8>,
    request_body: Captured,
    answer_head: Vec<u8>,
    answer_body: Captured,
}

impl Taken {
    pub fn into_exchange(self, exchange: Exchange) -> Exchange {
        Exchange {
            sent_bytes: self.request_head.len() as u64 + self.request_body.size,
            received_bytes: self.answer_head.len() as u64 + self.answer_body.size,
            request_head: Captured::whole(self.request_head),
            request_body: self.request_body,
            answer_head: Captured::whole(self.answer_head),
            answer_body: self.answer_body,
            ..exchange
        }
    }
}

fn keep(kept: &mut Captured, bytes: &[u8]) {
    let room = KEPT_BODY.saturating_sub(kept.bytes.len()).min(bytes.len());
    kept.bytes.extend_from_slice(&bytes[..room]);
    kept.size += bytes.len() as u64;
}

/// How requests on a connection say where they go.
pub enum Route {
    /// The program uses the Gateway as its proxy, so every request names its host.
    Proxy,
    /// The connection was made to one place. `target` is open and unused so far, `since` then.
    Direct { place: Place, target: Pipe, since: Instant },
}

/// How the end of a body is found.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Body {
    None,
    Length(u64),
    Chunked,
    UntilClosed,
}

pub struct Request {
    method: String,
    /// As it stands in the first line.
    target: String,
    minor: u8,
    headers: Vec<(String, String)>,
    /// The header lines exactly as they were written.
    lines: Vec<Vec<u8>>,
    body: Body,
    /// How many bytes its head took.
    pub len: usize,
}

impl Request {
    fn all<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a str> + 'a {
        self.headers
            .iter()
            .filter(move |(known, _)| known.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
    }

    fn says(&self, name: &str, word: &str) -> bool {
        self.all(name).any(|value| has_word(value, word))
    }

    fn opens_websocket(&self) -> bool {
        self.says("upgrade", "websocket")
    }

    /// The request as it goes to the target: untouched, but for lines meant for a proxy and for
    /// offers to change to a protocol Rift couldn't read.
    pub fn for_target(&self, target: &str) -> Vec<u8> {
        let mut out = format!("{} {target} HTTP/1.{}\r\n", self.method, self.minor).into_bytes();
        for ((name, _), line) in self.headers.iter().zip(&self.lines) {
            let name = name.to_ascii_lowercase();
            let ours = matches!(
                name.as_str(),
                "proxy-connection" | "proxy-authorization" | "http2-settings"
            );
            if !ours && (name != "upgrade" || self.opens_websocket()) {
                out.extend_from_slice(line);
            }
        }
        out.extend_from_slice(b"\r\n");
        out
    }
}

/// Handles all requests of one connection.
pub async fn serve(gateway: &Gateway, mut client: Pipe, slot: u8, route: Route) {
    // `open` is the open connection to a target, and where it goes. `had_turn` is when it had its
    // turn within the speed limit, as long as no request made use of that.
    let mut open: Option<(String, u16, Pipe)> = None;
    let (fixed, mut had_turn) = match route {
        Route::Proxy => (None, None),
        Route::Direct { place, target, since } => {
            open = Some((place.host.clone(), place.port, target));
            (Some(place), Some(since))
        }
    };

    loop {
        // Waits for a request. A target that hangs up meanwhile ends a connection that was made to
        // it, as it would without the Gateway.
        let read = loop {
            match read_request(&client.waiting) {
                Ok(Some(request)) => break Ok(request),
                Err(reason) => break Err(reason),
                Ok(None) => {}
            }
            let gone = tokio::select! {
                got = client.fill() => {
                    if !matches!(got, Ok(count) if count > 0) {
                        return;
                    }
                    false
                }
                _ = closed(&mut open) => true,
            };
            if gone {
                open = None;
                if fixed.is_some() {
                    return;
                }
            }
        };
        let mut since = Instant::now();
        let mut paid = had_turn.take().is_some_and(|at| at.elapsed() < PAID_FOR);
        let unknown = Place::unknown;
        let request = match read {
            Ok(request) => request,
            Err(reason) => {
                let place = fixed.clone().unwrap_or_else(unknown);
                let outcome = blocked(BlockedBy::Unreadable, reason);
                return gateway.connection(slot, &place, since, outcome);
            }
        };
        let written = client.waiting[..request.len].to_vec();
        client.waiting.drain(..request.len);

        if fixed.is_none() && request.method == "CONNECT" {
            return tunnel(gateway, client, slot, &request).await;
        }
        if fixed.is_none() && request.method == ports::METHOD {
            let wanted = request.all("ports").next().unwrap_or_default();
            return gateway.find_ports(client, slot, &request.target, wanted).await;
        }
        if fixed.is_none() && request.method == tls::CERTIFICATE {
            return tell_certificate(gateway, client, &request.target).await;
        }

        // Waiting for a target that is gone can take minutes. A scope that changed meanwhile counts.
        let waits = !paid;
        let (scope, checked) = loop {
            let scope = gateway.scope();
            let checked = resolve(&scope, &request, fixed.as_ref());
            if let Ok((place, _)) = &checked {
                if !gateway.may_go_on(&mut client, slot, place, paid).await {
                    return;
                }
                paid = true;
                // Waiting isn't part of how long the target took.
                since = Instant::now();
            }
            if checked.is_err() || Arc::ptr_eq(&scope, &gateway.scope()) {
                break (scope, checked);
            }
        };
        let (place, target) = match checked {
            Ok(found) => found,
            Err((place, by, reason)) => {
                let place = place.or_else(|| fixed.clone()).unwrap_or_else(unknown);
                return gateway.seen(Exchange {
                    method: Some(request.method.clone()),
                    target: Some(request.target.clone()),
                    request_head: Captured::whole(written),
                    ..exchange(slot, &place, since, blocked(by, reason))
                });
            }
        };
        let report = |outcome, taken: Taken| {
            gateway.seen(Exchange {
                method: Some(request.method.clone()),
                target: Some(target.clone()),
                ..taken.into_exchange(exchange(slot, &place, since, outcome))
            });
        };

        if let Err(closed) = connect::in_hours(&scope) {
            let taken = Taken { request_head: written, ..Taken::default() };
            return report(outcome_of(closed), taken);
        }
        // Targets close connections that are quiet for a few seconds, and this one was while the
        // request waited. That says nothing about the target, and the request wasn't sent yet.
        if waits && hung_up_meanwhile(&mut open).await {
            open = None;
        }
        let fits = open.as_ref().is_some_and(|(host, port, _)| {
            fixed.is_some() || (*host == place.host && *port == place.port)
        });
        if !fits {
            let connected = match connect::to_host(&scope, &place.host, place.port).await {
                Ok(pipe) if place.encrypted => tls::to_target(Pipe::new(pipe), &place.host)
                    .await
                    .map(|(pipe, _)| pipe)
                    .map_err(|words| connect::Failed::NoAnswer(connect::Why::Silent, words)),
                Ok(pipe) => Ok(Pipe::new(pipe)),
                Err(failed) => Err(failed),
            };
            match connected {
                Ok(pipe) => open = Some((place.host.clone(), place.port, pipe)),
                Err(failed) => {
                    if let connect::Failed::NoAnswer(_, words) = &failed {
                        let failure = Failure { words: words.clone(), too_fast: false };
                        gateway.went(slot, &place, Some(failure));
                    }
                    let taken = Taken { request_head: written, ..Taken::default() };
                    return report(outcome_of(failed), taken);
                }
            }
        }
        let Some((_, _, pipe)) = open.as_mut() else { return };
        let patience = gateway.health.usage(slot).patience_secs;
        let patience = patience.map(|secs| Duration::from_secs(secs.into()));
        let mut taken = Taken::default();
        let done = pass(&mut client, pipe, &request, &target, patience, &mut taken).await;
        let failure = match &done {
            Ok(done) if matches!(done.status, Some(429 | 503)) => Some(Failure {
                words: format!("It answered with {}.", done.status.unwrap_or_default()),
                too_fast: done.status == Some(429),
            }),
            Err(Broken::Target | Broken::Late) => {
                Some(Failure { words: done.as_ref().err().map(why).unwrap_or_default(), too_fast: false })
            }
            _ => None,
        };
        // A program that gave up, or a request that made no sense, says nothing about the target.
        if !matches!(done, Err(Broken::Client | Broken::Unclear(_))) {
            gateway.went(slot, &place, failure);
        }
        let done = match done {
            Ok(done) => done,
            Err(Broken::Unclear(reason)) => {
                let reason = format!("{reason} Only its beginning was sent.");
                return report(blocked(BlockedBy::Unreadable, reason), taken);
            }
            Err(broken) => {
                return report(ExchangeOutcome::NoAnswer { reason: why(&broken) }, taken);
            }
        };
        let status = done.status;
        if status == Some(101) {
            let (_, _, pipe) = open.take().expect("it was just used");
            if !request.opens_websocket() {
                let mut place = place.clone();
                place.remark = Some(
                    "The target changed to a protocol Rift can't read, so the connection was closed."
                        .into(),
                );
                let outcome = ExchangeOutcome::Answered { status };
                return gateway.seen(Exchange {
                    method: Some(request.method.clone()),
                    target: Some(target.clone()),
                    ..taken.into_exchange(exchange(slot, &place, since, outcome))
                });
            }
            report(ExchangeOutcome::Answered { status }, taken);
            return gateway.relay(client, pipe, slot, place, since).await;
        }
        report(ExchangeOutcome::Answered { status }, taken);
        if !done.goes_on {
            return;
        }
    }
}

fn why(broken: &Broken) -> String {
    match broken {
        Broken::Unclear(reason) => reason.clone(),
        Broken::Target => "The target closed the connection without an answer.".into(),
        Broken::Client => "The program stopped waiting for the answer.".into(),
        Broken::Late => "The target took too long to answer.".into(),
    }
}

/// Sends one request over a new connection and keeps what comes back within `patience`. `bytes` is
/// a whole request.
pub async fn once(
    mut target: Pipe,
    bytes: &[u8],
    patience: Duration,
) -> (Taken, ExchangeOutcome) {
    let mut taken = Taken::default();
    let request = match whole_request(bytes) {
        Ok(request) => request,
        Err(reason) => return (taken, blocked(BlockedBy::Unreadable, reason)),
    };
    // Its body is there already, and the answer is only kept.
    let mut client = Pipe::new(tokio::io::join(tokio::io::empty(), tokio::io::sink()));
    client.waiting = bytes[request.len..].to_vec();
    let path = request.target.clone();
    let passed = pass(&mut client, &mut target, &request, &path, Some(patience), &mut taken);
    let done = tokio::time::timeout(patience, passed).await.unwrap_or(Err(Broken::Late));
    let outcome = match done {
        Ok(done) => ExchangeOutcome::Answered { status: done.status },
        Err(Broken::Unclear(reason)) => blocked(BlockedBy::Unreadable, reason),
        // Some answers never end, such as a stream of events. What came of it is an answer.
        Err(Broken::Late | Broken::Target) if !taken.answer_head.is_empty() => {
            let status = read_answer(&taken.answer_head, &request.method).and_then(|a| a.status);
            ExchangeOutcome::Answered { status }
        }
        Err(broken) => ExchangeOutcome::NoAnswer { reason: why(&broken) },
    };
    (taken, outcome)
}

/// Reads bytes that have to be exactly one request.
pub fn whole_request(bytes: &[u8]) -> Result<Request, String> {
    let request = read_request(bytes)?
        .ok_or("It has no empty line after its headers, so it isn't complete.")?;
    let body = &bytes[request.len..];
    let complete = match request.body {
        Body::None => body.is_empty(),
        Body::Length(length) => body.len() as u64 == length,
        Body::Chunked => {
            let mut part = Part::Size;
            let mut left = body;
            loop {
                let ready = part.take(left)?;
                if ready == 0 {
                    break left.is_empty() && matches!(part, Part::Bytes(0, false));
                }
                left = &left[ready..];
            }
        }
        Body::UntilClosed => false,
    };
    if complete {
        Ok(request)
    } else {
        Err("Its body is longer or shorter than it says, or it holds more than one request.".into())
    }
}

/// Everything before the body.
pub fn head_of(bytes: &[u8]) -> &[u8] {
    let end = bytes.windows(4).position(|four| four == b"\r\n\r\n");
    &bytes[..end.map_or(bytes.len(), |end| end + 4)]
}

/// Method and target of a request, whether or not the rest makes sense.
pub fn first_line(bytes: &[u8]) -> Option<(String, String)> {
    let line = String::from_utf8_lossy(bytes.split(|byte| *byte == b'\n').next()?).into_owned();
    let mut words = line.split_whitespace();
    Some((words.next()?.to_string(), words.next()?.to_string()))
}

/// How a `Host` header names a place. The usual port is left out.
pub fn host_header(place: &Place) -> String {
    let host = if place.host.contains(':') {
        format!("[{}]", place.host)
    } else {
        place.host.clone()
    };
    if place.port == if place.encrypted { 443 } else { 80 } {
        host
    } else {
        format!("{host}:{}", place.port)
    }
}

/// Returns when an open connection to a target is closed, or says something nobody asked for.
async fn closed(open: &mut Option<(String, u16, Pipe)>) {
    match open {
        Some((_, _, pipe)) => {
            let _ = pipe.fill().await;
        }
        None => std::future::pending().await,
    }
}

/// Whether an open connection to a target was closed by now.
async fn hung_up_meanwhile(open: &mut Option<(String, u16, Pipe)>) -> bool {
    tokio::select! {
        biased;
        () = closed(open) => true,
        () = std::future::ready(()) => false,
    }
}

/// Says what is known of the certificate at an address, as JSON.
async fn tell_certificate(gateway: &Gateway, mut client: Pipe, address: &str) {
    let seen = split_authority(address, None).and_then(|address| gateway.certificates.at(&address));
    let body = serde_json::to_string(&seen).unwrap_or_default();
    let answer = format!("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{body}\n");
    let _ = client.io.write_all(answer.as_bytes()).await;
    let _ = client.io.shutdown().await;
}

/// `CONNECT host:port`: the program wants a connection of its own, usually for TLS. What it carries
/// is checked like any other.
async fn tunnel(gateway: &Gateway, mut client: Pipe, slot: u8, request: &Request) {
    let mut since = Instant::now();
    let Some((host, port)) = split_authority(&request.target, None) else {
        let place = Place::unknown();
        let reason = "The address it wants to connect to can't be read.";
        return gateway.connection(slot, &place, since, blocked(BlockedBy::Unreadable, reason));
    };
    let place = Place::new(host, true, port);
    let check = |scope: &ScopePolicy| ScopeEnforcer::check_request(scope, &place.host, port, "");
    let mut scope = gateway.scope();
    let mut checked = check(&scope);
    if checked.allowed {
        if !gateway.may_go_on(&mut client, slot, &place, false).await {
            return;
        }
        since = Instant::now();
        // It may have changed meanwhile.
        scope = gateway.scope();
        checked = check(&scope);
    }
    if !checked.allowed {
        let outcome = blocked(BlockedBy::Scope, checked.reason);
        return gateway.connection(slot, &place, since, outcome);
    }
    let target = match connect::to_host(&scope, &place.host, port).await {
        Ok(target) => Pipe::new(target),
        Err(failed) => return gateway.no_connection(slot, &place, since, failed),
    };
    let told = client.io.write_all(TUNNEL_OPEN.as_bytes()).await;
    if told.is_ok() && client.io.flush().await.is_ok() {
        gateway.carry(client, target, slot, place, since).await;
    }
}

/// The place, as far as it is known, and why a request to it isn't sent.
type Refused = (Option<Place>, BlockedBy, String);

/// Where a request goes, and the first line's target as the site itself gets it.
pub fn resolve(
    scope: &ScopePolicy,
    request: &Request,
    fixed: Option<&Place>,
) -> Result<(Place, String), Refused> {
    let unclear = |place, reason: &str| Err((place, BlockedBy::Unreadable, reason.to_string()));
    let outside = |place: Place, reason| Err((Some(place), BlockedBy::Scope, reason));
    let lower = request.target.to_ascii_lowercase();
    let absolute = lower.strip_prefix("http://").map(|_| 7).or_else(|| {
        // A proxy is never asked for an encrypted page this way. It would go out unencrypted.
        fixed.and_then(|_| lower.strip_prefix("https://").map(|_| 8))
    });
    let (named, target) = match absolute {
        Some(start) => {
            let rest = &request.target[start..];
            let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
            let path = &rest[end..];
            let path = if path.starts_with('/') { path.to_string() } else { format!("/{path}") };
            let default = if start == 7 { 80 } else { 443 };
            let Some(authority) = split_authority(&rest[..end], Some(default)) else {
                return unclear(None, "The address it asks for can't be read.");
            };
            (Some(authority), path)
        }
        None if request.target.starts_with('/')
            || (request.target == "*" && request.method == "OPTIONS") =>
        {
            (None, request.target.clone())
        }
        None => return unclear(None, "Its first line names no path Rift can read."),
    };
    let mut place = match (fixed, &named) {
        (Some(place), _) => place.clone(),
        (None, Some((host, port))) => Place::new(host.clone(), true, *port),
        (None, None) => return unclear(None, "It doesn't say which host it is for."),
    };

    place.web = true;
    // `*` asks about the server itself.
    let path = if target == "*" { "/" } else { target.split('?').next().unwrap_or("/") };
    if path.contains('#') && excludes_paths(scope) {
        return unclear(Some(place), "Its path contains a #, which servers read differently.");
    }
    let hosts = request.all("host").chain(request.all("x-forwarded-host"));
    let asked = named.iter().map(|(host, _)| host.as_str());
    let hosts: Vec<&str> = hosts.chain(asked).filter(|host| !host.is_empty()).collect();
    for name in &hosts {
        // A server might read another name out of anything but a plain one.
        if name.matches(':').count() < 2 && split_authority(name, Some(80)).is_none() {
            return unclear(Some(place), "The host it names can't be read.");
        }
        // An address needs its brackets to be told from a port.
        let bracketed;
        let name = if name.matches(':').count() > 1 && !name.starts_with('[') {
            bracketed = format!("[{name}]");
            &bracketed
        } else {
            *name
        };
        let checked = ScopeEnforcer::check_host_name(scope, name, &place.host);
        if !checked.allowed {
            return outside(place, checked.reason);
        }
    }
    if !place.named {
        // The connection was made to a bare address, so only the request tells the name.
        let known = request.all("host").find_map(|name| {
            let (host, _) = split_authority(name, Some(place.port))?;
            ScopeEnforcer::knows_host(scope, &host).then_some(host)
        });
        if let Some(host) = known {
            place.host = host;
            place.named = true;
        }
    }
    let excluded = ScopeEnforcer::excluded_path(scope, path);
    if let Some(rule) = excluded {
        return outside(place, format!("Matches excluded rule '{rule}'"));
    }
    let checked = match place.host.parse::<std::net::IpAddr>() {
        // The firewall led it here, so the address belongs to something in scope.
        Ok(ip) if !place.named => ScopeEnforcer::check_connection(scope, ip, place.port),
        _ => ScopeEnforcer::check_request(scope, &place.host, place.port, path),
    };
    if !checked.allowed {
        return outside(place, checked.reason);
    }
    // Some servers let a header replace the path of the first line.
    for header in ["x-original-url", "x-rewrite-url"] {
        for value in request.all(header) {
            let path = value
                .split_once("://")
                .and_then(|(_, rest)| rest.find('/').map(|at| &rest[at..]))
                .unwrap_or(value);
            if let Some(rule) = ScopeEnforcer::excluded_path(scope, path) {
                return outside(
                    place,
                    format!("Its {header} header matches excluded rule '{rule}'"),
                );
            }
        }
    }
    Ok((place, target))
}

/// `host:port`, or `host` when there is a usual port. Names a user in front of it aren't accepted.
fn split_authority(text: &str, default: Option<u16>) -> Option<(String, u16)> {
    let (host, port) = if let Some(rest) = text.strip_prefix('[') {
        let (host, after) = rest.split_once(']')?;
        host.parse::<std::net::Ipv6Addr>().ok()?;
        (host, after.strip_prefix(':').or(after.is_empty().then_some(""))?)
    } else {
        text.split_once(':').unwrap_or((text, ""))
    };
    let port = if port.is_empty() { default? } else { port.parse().ok()? };
    let host = host.trim_end_matches('.').to_ascii_lowercase();
    let plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_' | ':');
    (!host.is_empty() && host.chars().all(plain)).then_some((host, port))
}

fn has_word(value: &str, word: &str) -> bool {
    value.split(',').any(|part| part.trim().eq_ignore_ascii_case(word))
}

/// Reads the head of a request. `None` when it hasn't arrived completely.
fn read_request(bytes: &[u8]) -> Result<Option<Request>, String> {
    let skipped = bytes.iter().take_while(|byte| matches!(byte, b'\r' | b'\n')).count();
    let bytes = &bytes[skipped..];
    let mut headers = vec![httparse::EMPTY_HEADER; MOST_HEADERS];
    let mut parsed = httparse::Request::new(&mut headers);
    let len = match parsed.parse(bytes) {
        Ok(httparse::Status::Complete(len)) => len,
        Ok(httparse::Status::Partial) if bytes.len() > LARGEST_HEAD => {
            return Err("Its headers are too long.".into());
        }
        Ok(httparse::Status::Partial) => return Ok(None),
        Err(err) => return Err(format!("It isn't a request every server reads the same: {err}.")),
    };
    let (Some(method), Some(target), Some(minor)) = (parsed.method, parsed.path, parsed.version)
    else {
        return Err("Its first line can't be read.".into());
    };
    let known: Vec<(String, String)> = parsed
        .headers
        .iter()
        .map(|header| {
            (header.name.to_string(), String::from_utf8_lossy(header.value).trim().to_string())
        })
        .collect();
    // One line each: headers that go on in the next line were refused above.
    let lines: Vec<Vec<u8>> = bytes[..len]
        .split_inclusive(|byte| *byte == b'\n')
        .skip(1)
        .take(known.len())
        .map(<[u8]>::to_vec)
        .collect();
    let mut request = Request {
        method: method.to_string(),
        target: target.to_string(),
        minor,
        headers: known,
        lines,
        body: Body::None,
        len: skipped + len,
    };
    if request.all("host").count() > 1 {
        return Err("It names its host more than once.".into());
    }
    request.body = body_of(&request)?;
    Ok(Some(request))
}

fn body_of(request: &Request) -> Result<Body, String> {
    let lengths: Vec<&str> = request.all("content-length").collect();
    let encodings: Vec<&str> = request.all("transfer-encoding").collect();
    match (lengths.as_slice(), encodings.as_slice()) {
        ([], []) => Ok(Body::None),
        ([length], []) => match length.parse() {
            Ok(length) if length_is_plain(lengths[0]) => Ok(Body::Length(length)),
            _ => Err("Its Content-Length isn't a number.".into()),
        },
        ([], [encoding]) if encoding.eq_ignore_ascii_case("chunked") && request.minor == 1 => {
            Ok(Body::Chunked)
        }
        _ => Err("It gives the length of its body in more than one way.".into()),
    }
}

/// `+5` would be read as a number here, and not by every server.
fn length_is_plain(length: &str) -> bool {
    length.bytes().all(|byte| byte.is_ascii_digit())
}

struct Done {
    status: Option<u16>,
    /// Both sides can go on with the next request.
    goes_on: bool,
}

enum Broken {
    Unclear(String),
    Target,
    Client,
    Late,
}

/// Sends one request and brings back its answer. Both run at the same time, because a target may
/// answer before it has read everything, or ask for the body first.
async fn pass(
    client: &mut Pipe,
    target: &mut Pipe,
    request: &Request,
    path: &str,
    patience: Option<Duration>,
    taken: &mut Taken,
) -> Result<Done, Broken> {
    let head = request.for_target(path);
    let Taken { request_head, request_body, answer_head, answer_body } = taken;
    request_head.clone_from(&head);
    let patience = patience.unwrap_or(LONGEST_WAIT);
    let (mut client_reads, mut client_writes) = tokio::io::split(&mut client.io);
    let (mut target_reads, mut target_writes) = tokio::io::split(&mut target.io);
    let client_waiting = &mut client.waiting;
    let target_waiting = &mut target.waiting;

    let send = async {
        target_writes.write_all(&head).await.map_err(|_| Broken::Target)?;
        target_writes.flush().await.map_err(|_| Broken::Target)?;
        let ends = (Broken::Client, Broken::Target);
        let to = &mut target_writes;
        copy(&mut client_reads, client_waiting, to, request.body, ends, None, request_body).await
    };
    let receive = answer(
        &mut target_reads,
        target_waiting,
        &mut client_writes,
        request,
        patience,
        (answer_head, answer_body),
    );
    // Whether the whole request went out.
    let mut sent: Option<bool> = None;
    let (status, target_goes_on) = {
        tokio::pin!(send, receive);
        loop {
            tokio::select! {
                result = &mut send, if sent.is_none() => match result {
                    // The target may have answered and hung up without reading on.
                    Err(Broken::Target) => sent = Some(false),
                    Err(broken) => return Err(broken),
                    Ok(()) => sent = Some(true),
                },
                result = &mut receive => break result?,
            }
        }
    };
    // Anything more would be taken for the answer to the next request.
    let nothing_left = target.waiting.is_empty();
    let goes_on = sent == Some(true)
        && nothing_left
        && target_goes_on
        && request.minor == 1
        && !request.says("connection", "close");
    Ok(Done { status, goes_on })
}

/// Passes on the answer to a request. Returns its status and whether the target goes on.
async fn answer(
    from: &mut (impl AsyncRead + Unpin),
    waiting: &mut Vec<u8>,
    to: &mut (impl AsyncWrite + Unpin),
    request: &Request,
    patience: Duration,
    (kept_head, kept_body): (&mut Vec<u8>, &mut Captured),
) -> Result<(Option<u16>, bool), Broken> {
    let deadline = tokio::time::Instant::now() + patience;
    loop {
        let head = loop {
            if let Some(head) = read_answer(waiting, &request.method) {
                break head;
            }
            let got = tokio::time::timeout_at(deadline, fill(from, waiting));
            if got.await.map_err(|_| Broken::Late)?.map_err(|_| Broken::Target)? == 0 {
                if waiting.is_empty() {
                    return Err(Broken::Target);
                }
                break Answer { status: None, len: 0, body: Body::UntilClosed, goes_on: false };
            }
        };
        to.write_all(&waiting[..head.len]).await.map_err(|_| Broken::Client)?;
        kept_head.clear();
        kept_head.extend(waiting.drain(..head.len));
        // Notes on the way, such as "send the body now". The answer itself comes after them.
        if head.status.is_some_and(|status| (100..200).contains(&status) && status != 101) {
            to.flush().await.map_err(|_| Broken::Client)?;
            continue;
        }
        let ends = (Broken::Target, Broken::Client);
        let idle = Some(patience);
        return match copy(from, waiting, to, head.body, ends, idle, kept_body).await {
            Ok(()) => Ok((head.status, head.goes_on)),
            // A target may be wrong about its own answer. The program gets it as it is.
            Err(Broken::Unclear(_)) => {
                let ends = (Broken::Target, Broken::Client);
                copy(from, waiting, to, Body::UntilClosed, ends, idle, kept_body).await?;
                Ok((head.status, false))
            }
            Err(broken) => Err(broken),
        };
    }
}

struct Answer {
    /// `None` when it isn't HTTP. It is passed on as it is.
    status: Option<u16>,
    len: usize,
    body: Body,
    goes_on: bool,
}

/// Reads the head of an answer. `None` when it hasn't arrived completely.
fn read_answer(bytes: &[u8], method: &str) -> Option<Answer> {
    let raw = Answer { status: None, len: 0, body: Body::UntilClosed, goes_on: false };
    let mut headers = vec![httparse::EMPTY_HEADER; MOST_HEADERS];
    let mut parsed = httparse::Response::new(&mut headers);
    let len = match parsed.parse(bytes) {
        Ok(httparse::Status::Complete(len)) => len,
        Ok(httparse::Status::Partial) if bytes.len() <= LARGEST_HEAD => return None,
        _ => return Some(raw),
    };
    let status = parsed.code?;
    let all = |name: &str| -> Vec<String> {
        parsed
            .headers
            .iter()
            .filter(|header| header.name.eq_ignore_ascii_case(name))
            .map(|header| String::from_utf8_lossy(header.value).trim().to_string())
            .collect()
    };
    let lengths = all("content-length");
    let body = if method == "HEAD" || matches!(status, 100..=199 | 204 | 304) {
        Body::None
    } else if all("transfer-encoding").iter().any(|value| has_word(value, "chunked")) {
        Body::Chunked
    } else if let Some(Ok(length)) = lengths.first().map(|length| length.parse()) {
        Body::Length(length)
    } else {
        Body::UntilClosed
    };
    let closes = all("connection").iter().any(|value| has_word(value, "close"));
    let goes_on = parsed.version == Some(1) && !closes && body != Body::UntilClosed;
    Some(Answer { status: Some(status), len, body, goes_on })
}

/// Copies a body, and keeps the start of it. `ends` is what to say when either side breaks off, and
/// `idle` how long nothing may arrive.
async fn copy(
    from: &mut (impl AsyncRead + Unpin),
    waiting: &mut Vec<u8>,
    to: &mut (impl AsyncWrite + Unpin),
    body: Body,
    (from_broke, to_broke): (Broken, Broken),
    idle: Option<Duration>,
    kept: &mut Captured,
) -> Result<(), Broken> {
    let mut part = match body {
        Body::None => Part::Bytes(0, false),
        Body::Length(length) => Part::Bytes(length, false),
        Body::Chunked => Part::Size,
        Body::UntilClosed => Part::Rest,
    };
    loop {
        // Whatever of this part has arrived already.
        let ready = match part.take(waiting) {
            Ok(ready) => ready,
            Err(reason) => return Err(Broken::Unclear(reason)),
        };
        if ready > 0 {
            if to.write_all(&waiting[..ready]).await.is_err() {
                return Err(to_broke);
            }
            keep(kept, &waiting[..ready]);
            waiting.drain(..ready);
            continue;
        }
        if to.flush().await.is_err() {
            return Err(to_broke);
        }
        if matches!(part, Part::Bytes(0, false)) {
            return Ok(());
        }
        let filled = match idle {
            Some(idle) => match tokio::time::timeout(idle, fill(from, waiting)).await {
                Ok(filled) => filled,
                Err(_) => return Err(Broken::Late),
            },
            None => fill(from, waiting).await,
        };
        match filled {
            Ok(count) if count > 0 => {}
            _ if matches!(part, Part::Rest) => return Ok(()),
            _ => return Err(from_broke),
        }
    }
}

/// Where in a body the copying is.
enum Part {
    /// So many bytes left, and whether a line end and another chunk follow.
    Bytes(u64, bool),
    /// The line with the size of the next chunk.
    Size,
    /// The empty line after a chunk.
    AfterChunk,
    /// Headers after the last chunk, up to an empty line.
    Trailers,
    Rest,
}

impl Part {
    /// How many of the waiting bytes can be passed on, moving to the next part when this one is
    /// complete. 0 means that more have to arrive.
    fn take(&mut self, waiting: &[u8]) -> Result<usize, String> {
        let unclear = || "Its body isn't divided the way it says.".to_string();
        match self {
            Self::Rest => Ok(waiting.len()),
            Self::Bytes(left, chunk) => {
                let ready = (*left).min(waiting.len() as u64);
                *left -= ready;
                if *left == 0 && *chunk {
                    *self = Self::AfterChunk;
                }
                Ok(ready as usize)
            }
            Self::AfterChunk => match waiting {
                [b'\r', b'\n', ..] => {
                    *self = Self::Size;
                    Ok(2)
                }
                [] | [b'\r'] => Ok(0),
                _ => Err(unclear()),
            },
            Self::Size | Self::Trailers => {
                let Some(end) = waiting.iter().position(|byte| *byte == b'\n') else {
                    return if waiting.len() > LONGEST_CHUNK_LINE { Err(unclear()) } else { Ok(0) };
                };
                let line = waiting[..end].strip_suffix(b"\r").ok_or_else(unclear)?;
                if line.contains(&b'\r') {
                    return Err(unclear());
                }
                if matches!(self, Self::Trailers) {
                    if line.is_empty() {
                        *self = Self::Bytes(0, false);
                    }
                    return Ok(end + 1);
                }
                let size = line.split(|byte| *byte == b';').next().unwrap_or_default();
                let size = std::str::from_utf8(size).map_err(|_| unclear())?;
                let plain = !size.is_empty() && size.bytes().all(|byte| byte.is_ascii_hexdigit());
                let size = u64::from_str_radix(size, 16).ok().filter(|_| plain);
                *self = match size.ok_or_else(unclear)? {
                    0 => Self::Trailers,
                    size => Self::Bytes(size, true),
                };
                Ok(end + 1)
            }
        }
    }
}
