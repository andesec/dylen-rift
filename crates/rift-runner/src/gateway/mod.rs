//! The Gateway: the one way out of an engagement's container.
//!
//! The firewall leads every connection of the engagement's user here, whether or not a program
//! knows about it, and lets only this process out. Each connection and each web request in it is
//! checked against the scope before anything is sent. What can't be read for certain isn't sent.

mod connect;
mod exact;
mod health;
mod http;
mod pace;
mod pipe;
mod ports;
mod tls;

use std::future::Future;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Weak};
use std::time::{Duration, Instant};

use chrono::Utc;
use core_domain::{BlockedBy, Captured, Exchange, ExchangeOutcome, GatewayEvent, ScopePolicy};
use core_security::ScopeEnforcer;
use tokio::io::AsyncWriteExt;
use tokio::net::TcpStream;
use tokio::sync::{mpsc, watch, Semaphore};

use connect::Failed;
use health::{Failure, Health};
use pace::{Lane, Pace};
use pipe::{first_words, Pipe, Words};
use tls::{Authority, Certificates};

pub use ports::METHOD as FIND_PORTS;
pub use tls::{SeenCertificate, CERTIFICATE};

#[cfg(target_os = "linux")]
pub use process::{environment, group_of, launch, work};

#[cfg(not(target_os = "linux"))]
pub fn group_of(_slot: u8, uid: u32) -> u32 {
    uid
}

#[cfg(not(target_os = "linux"))]
pub fn environment(_slug: &str, _slot: u8) -> Vec<(String, String)> {
    Vec::new()
}

/// Where the firewall check connects to, and what it has to hear.
const SELF_TEST_PLACE: &str = "198.18.255.254:9";
pub const SELF_TEST_ANSWER: &str = "rift-gateway";

/// Ports that carry web traffic unless something shows otherwise.
const WEB_PORTS: [u16; 4] = [80, 443, 8080, 8443];

/// Bodies that wait to be reported take up at most this much memory. Beyond it they are left out:
/// a scan is worth more than a copy of every page it saw.
const HELD_BODIES: usize = 64 * 1024 * 1024;

/// A connection's turn also counts for the request it was made for. One that comes later than this
/// needs a turn of its own, or connections made ahead of time could send all at once.
const PAID_FOR: Duration = Duration::from_secs(1);

pub struct Gateway {
    me: Weak<Gateway>,
    scope: watch::Receiver<Arc<ScopePolicy>>,
    authority: Authority,
    events: mpsc::Sender<GatewayEvent>,
    /// Bytes of bodies in `events`.
    held: Arc<AtomicUsize>,
    health: Health,
    pace: Pace,
    certificates: Certificates,
    /// Open files are limited. Connections that find no room here wait to be accepted.
    room: Arc<Semaphore>,
}

/// Where a connection goes.
#[derive(Clone)]
struct Place {
    /// A name, or the bare address when nothing told the name.
    host: String,
    named: bool,
    port: u16,
    encrypted: bool,
    /// Web requests go there, rather than something else.
    web: bool,
    /// What is wrong with its encryption.
    remark: Option<String>,
}

impl Place {
    fn new(host: String, named: bool, port: u16) -> Self {
        Self { host, named, port, encrypted: false, web: false, remark: None }
    }

    fn unknown() -> Self {
        Self::new(String::new(), false, 0)
    }
}

fn weight(exchange: &Exchange) -> usize {
    exchange.request_body.bytes.len() + exchange.answer_body.bytes.len()
}

impl Gateway {
    fn new(
        scope: watch::Receiver<Arc<ScopePolicy>>,
        authority: Authority,
        events: mpsc::Sender<GatewayEvent>,
        room: usize,
    ) -> Arc<Self> {
        Arc::new_cyclic(|me| Self {
            me: me.clone(),
            pace: Pace::new(scope.clone()),
            scope,
            authority,
            events,
            held: Arc::default(),
            health: Health::default(),
            certificates: Certificates::default(),
            room: Arc::new(Semaphore::new(room)),
        })
    }

    fn scope(&self) -> Arc<ScopePolicy> {
        self.scope.borrow().clone()
    }

    /// Reports what became of something. The run doesn't wait for the window to keep up.
    fn seen(&self, mut exchange: Exchange) {
        let mut weighs = weight(&exchange);
        if self.held.load(Ordering::Relaxed) + weighs > HELD_BODIES {
            exchange.request_body.bytes = Vec::new();
            exchange.answer_body.bytes = Vec::new();
            weighs = 0;
        }
        self.held.fetch_add(weighs, Ordering::Relaxed);
        if self.events.try_send(GatewayEvent::Seen { exchange }).is_err() {
            self.held.fetch_sub(weighs, Ordering::Relaxed);
            tracing::warn!("an exchange could not be reported");
        }
    }

    /// Reports something that must not get lost.
    async fn tell(&self, event: GatewayEvent) {
        let _ = self.events.send(event).await;
    }

    /// There is no connection to where a program wanted to go.
    fn no_connection(&self, slot: u8, place: &Place, since: Instant, failed: Failed) {
        if let Failed::NoAnswer(_, words) = &failed {
            self.went(slot, place, Some(Failure { words: words.clone(), too_fast: false }));
        }
        self.connection(slot, place, since, outcome_of(failed));
    }

    fn connection(&self, slot: u8, place: &Place, since: Instant, outcome: ExchangeOutcome) {
        self.seen(exchange(slot, place, since, outcome));
    }

    /// Takes one connection from a program to its end.
    async fn serve(self: Arc<Self>, client: TcpStream, slot: u8) {
        let _ = client.set_nodelay(true);
        let here = client.local_addr().ok();
        // A program that uses the Gateway as its proxy connected to it on purpose. Any other was
        // led here by the firewall, which remembers where it wanted to go.
        match asked_for(&client).filter(|asked| Some(*asked) != here) {
            Some(asked) if asked.to_string() == SELF_TEST_PLACE => {
                let mut client = client;
                let _ = client.write_all(format!("{SELF_TEST_ANSWER}\n").as_bytes()).await;
            }
            Some(asked) => self.caught(client, slot, asked).await,
            None => http::serve(&self, Pipe::new(client), slot, http::Route::Proxy).await,
        }
    }

    /// A connection to a bare address, made by a program that knows nothing of the Gateway.
    async fn caught(&self, client: TcpStream, slot: u8, asked: SocketAddr) {
        let mut client = Pipe::new(client);
        let place = Place::new(asked.ip().to_string(), false, asked.port());
        if !self.may_go_on(&mut client, slot, &place, false).await {
            return;
        }
        let since = Instant::now();
        let allowed = ScopeEnforcer::check_connection(&self.scope(), asked.ip(), asked.port());
        if !allowed.allowed {
            let outcome = blocked(BlockedBy::Scope, allowed.reason);
            return self.connection(slot, &place, since, outcome);
        }
        if let Err(failed) = connect::in_hours(&self.scope()) {
            return self.connection(slot, &place, since, outcome_of(failed));
        }
        match connect::to_address(asked).await {
            Ok(target) => self.carry(client, Pipe::new(target), slot, place, since).await,
            Err(failed) => self.no_connection(slot, &place, since, failed),
        }
    }

    /// Waits while the target is being looked into, or is gone, and then for a turn within the
    /// speed limit, unless it was `paid` for already. False when nobody waits for an answer
    /// anymore, so that nothing is sent for a run that is over.
    async fn may_go_on(&self, client: &mut Pipe, slot: u8, place: &Place, paid: bool) -> bool {
        let over = self.health.over(slot);
        tokio::pin!(over);
        loop {
            let goes_on = tokio::select! {
                biased;
                goes_on = self.health.wait(slot, place) => goes_on,
                () = client.hung_up() => false,
            };
            if !goes_on || paid {
                return goes_on;
            }
            // Doesn't look at the client: one that only said that it won't send more still waits
            // for its answer, and a turn comes soon.
            tokio::select! {
                biased;
                () = &mut over => return false,
                () = self.pace.turn(Lane::Slot(slot)) => {}
            }
            // What waited for a target that is back starts over, instead of all at once.
            if self.health.is_open(slot, place) {
                return true;
            }
        }
    }

    /// Finds out what a connection carries, by who speaks first and how, and treats it as that.
    /// Boxed, because a proxied connection can carry another one.
    fn carry(
        &self,
        client: Pipe,
        target: Pipe,
        slot: u8,
        place: Place,
        since: Instant,
    ) -> Pin<Box<dyn Future<Output = ()> + Send + '_>> {
        Box::pin(self.carry_on(client, target, slot, place, since))
    }

    async fn carry_on(
        &self,
        mut client: Pipe,
        mut target: Pipe,
        slot: u8,
        mut place: Place,
        since: Instant,
    ) {
        let mut words = first_words(&mut client, &mut target).await;
        if matches!(words, Words::Tls) {
            if !place.named && self.health.usage(slot).looks_at_certificates {
                place.encrypted = true;
                let outcome = tls::show_certificate(self, client, target, &place).await;
                return self.connection(slot, &place, since, outcome);
            }
            // Nmap tries encryption on every service it doesn't know, which says nothing about it.
            let counts = place.named;
            let opened = tls::open(self, client, target, &mut place).await;
            place.encrypted = true;
            match opened {
                Ok((inner, outer)) => (client, target) = (inner, outer),
                Err(tls::Unopened::Target(reason)) => {
                    if counts {
                        let failure = Failure { words: reason.clone(), too_fast: false };
                        self.went(slot, &place, Some(failure));
                    }
                    let outcome = ExchangeOutcome::NoAnswer { reason };
                    return self.connection(slot, &place, since, outcome);
                }
                Err(tls::Unopened::Other(outcome)) => {
                    return self.connection(slot, &place, since, outcome);
                }
            }
            words = first_words(&mut client, &mut target).await;
        }
        match words {
            Words::Http => {
                let route = http::Route::Direct { place, target, since };
                http::serve(self, client, slot, route).await;
            }
            Words::Nothing => {
                self.connection(slot, &place, since, ExchangeOutcome::Answered { status: None });
            }
            Words::Unclear => {
                let reason = "It looks like a web request, but Rift can only check HTTP/1.0 and \
                              HTTP/1.1.";
                let outcome = blocked(BlockedBy::Unreadable, reason);
                self.connection(slot, &place, since, outcome);
            }
            Words::Tls | Words::Other { .. } => {
                let like_web = matches!(words, Words::Tls | Words::Other { like_web: true });
                let scope = self.scope();
                if excludes_paths(&scope) && (like_web || is_web_port(&scope, place.port)) {
                    let reason = "Rift couldn't read this connection, and your scope excludes \
                                  paths that it may lead to.";
                    let outcome = blocked(BlockedBy::Unreadable, reason);
                    return self.connection(slot, &place, since, outcome);
                }
                self.relay(client, target, slot, place, since).await;
            }
        }
    }

    /// Passes on a connection that isn't web traffic, for as long as the scope allows it.
    async fn relay(
        &self,
        mut client: Pipe,
        mut target: Pipe,
        slot: u8,
        place: Place,
        since: Instant,
    ) {
        let mut scope = self.scope.clone();
        let ended = {
            let copy = pipe::relay(&mut client, &mut target);
            tokio::pin!(copy);
            loop {
                tokio::select! {
                    counts = &mut copy => break Ok(counts),
                    changed = scope.changed() => {
                        let now = scope.borrow_and_update().clone();
                        if changed.is_err() || !still_allowed(&now, &place) {
                            break Err("The scope changed while it was open.");
                        }
                    }
                }
            }
        };
        match ended {
            Ok((sent_bytes, received_bytes)) => {
                if received_bytes > 0 {
                    self.went(slot, &place, None);
                }
                self.seen(Exchange {
                    sent_bytes,
                    received_bytes,
                    ..exchange(slot, &place, since, ExchangeOutcome::Answered { status: None })
                });
            }
            Err(reason) => {
                self.connection(slot, &place, since, blocked(BlockedBy::Scope, reason));
            }
        }
    }
}

fn blocked(by: BlockedBy, reason: impl Into<String>) -> ExchangeOutcome {
    ExchangeOutcome::Blocked { by, reason: reason.into() }
}

fn exchange(slot: u8, place: &Place, since: Instant, outcome: ExchangeOutcome) -> Exchange {
    Exchange {
        slot,
        encrypted: place.encrypted,
        host: place.host.clone(),
        port: place.port,
        method: None,
        target: None,
        outcome,
        sent_bytes: 0,
        received_bytes: 0,
        started_at: Utc::now() - since.elapsed(),
        took_ms: since.elapsed().as_millis() as u64,
        request_head: Captured::default(),
        request_body: Captured::default(),
        answer_head: Captured::default(),
        answer_body: Captured::default(),
        remark: place.remark.clone(),
    }
}

fn excludes_paths(scope: &ScopePolicy) -> bool {
    scope.excluded_targets.iter().any(|rule| rule.trim().starts_with('/'))
}

/// A port the scope names itself, such as `shop.example:3000`, is there because of its website.
fn is_web_port(scope: &ScopePolicy, port: u16) -> bool {
    let ending = format!(":{port}");
    WEB_PORTS.contains(&port)
        || scope.allowed_targets.iter().any(|rule| rule.trim().ends_with(&ending))
}

fn still_allowed(scope: &ScopePolicy, place: &Place) -> bool {
    match place.host.parse::<std::net::IpAddr>() {
        Ok(ip) => ScopeEnforcer::check_connection(scope, ip, place.port).allowed,
        Err(_) => ScopeEnforcer::check_request(scope, &place.host, place.port, "").allowed,
    }
}

/// Where a connection was going before the firewall led it here.
fn asked_for(client: &TcpStream) -> Option<SocketAddr> {
    #[cfg(target_os = "linux")]
    {
        let socket = socket2::SockRef::from(client);
        let asked = if client.local_addr().ok()?.is_ipv4() {
            socket.original_dst_v4()
        } else {
            socket.original_dst_v6()
        };
        asked.ok()?.as_socket()
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = client;
        None
    }
}

fn outcome_of(failed: Failed) -> ExchangeOutcome {
    match failed {
        Failed::Blocked(by, reason) => blocked(by, reason),
        Failed::NoAnswer(_, reason) => ExchangeOutcome::NoAnswer { reason },
    }
}

/// Starting it, and talking to the core.
#[cfg(target_os = "linux")]
mod process {
    use std::collections::HashMap;
    use std::net::{Ipv4Addr, Ipv6Addr};
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    use std::os::unix::process::CommandExt;
    use std::path::{Path, PathBuf};

    use core_domain::{
        GatewayAddress, GatewayCommand, GATEWAY_GROUPS, GATEWAY_OWN, GATEWAY_SLOTS,
        MAX_RPC_FRAME_BYTES, PROXY_VAR, PTY_TAG_EVENT,
    };
    use tokio::io::AsyncReadExt;
    use tokio::net::TcpListener;
    use tokio::task::JoinSet;

    use super::*;
    use crate::workspace;

    /// Exchanges waiting to be reported.
    const EVENTS: usize = 4096;
    /// Open files set aside for the doors, requests from the editor, checks, and the process itself.
    const SET_ASIDE: usize = 256;
    /// More than this would only take up memory.
    const MOST_FILES: usize = 65_536;

    fn folder(slug: &str) -> PathBuf {
        PathBuf::from(format!("/run/rift/gw_{slug}"))
    }

    /// Prepares the Gateway's user and folder, and becomes the Gateway as that user. Only returns
    /// when that failed.
    pub fn launch(slug: &str) -> std::io::Error {
        let prepared = || -> std::io::Result<u32> {
            workspace::validate_slug(slug).map_err(std::io::Error::other)?;
            let home = folder(slug);
            std::fs::create_dir_all(&home)?;
            let uid = workspace::ensure_gateway_user(slug, &home).map_err(std::io::Error::other)?;
            // Others may read the certificate in it, and only the Gateway may change it.
            std::fs::set_permissions(&home, std::fs::Permissions::from_mode(0o755))?;
            std::os::unix::fs::chown(&home, Some(uid), Some(uid))?;
            Ok(uid)
        };
        let uid = match prepared() {
            Ok(uid) => uid,
            Err(err) => return err,
        };
        std::process::Command::new("/usr/bin/setpriv")
            .args([
                &format!("--reuid={uid}"),
                &format!("--regid={uid}"),
                "--clear-groups",
                "--no-new-privs",
                "--",
                "/usr/local/bin/rift-runner",
                "gateway-worker",
                "--slug",
                slug,
            ])
            .exec()
    }

    /// Runs until the core closes the connection. Nothing gets out without it.
    pub async fn work(slug: &str) -> std::io::Result<()> {
        workspace::validate_slug(slug).map_err(std::io::Error::other)?;
        let home = folder(slug);
        let mut commands = tokio::io::stdin();
        let Some(GatewayCommand::Scope { scope }) = next_command(&mut commands).await? else {
            return Ok(());
        };
        let (change_scope, scope) = watch::channel(Arc::new(scope));
        let (events, reports) = mpsc::channel(EVENTS);
        let authority = Authority::new().map_err(std::io::Error::other)?;
        authority.publish(&home)?;
        let gateway = Gateway::new(scope, authority, events.clone(), room_for_connections());
        let mut sending: HashMap<u64, tokio::task::AbortHandle> = HashMap::new();

        let (ports, listeners) = listen(&home).await?;
        let mut doors = JoinSet::new();
        for (slot, listener) in listeners {
            doors.spawn(accept(gateway.clone(), listener, slot));
        }
        let uid = std::fs::metadata(&home)?.uid();
        let address = GatewayAddress { uid, ports };
        let _ = events.send(GatewayEvent::Ready { address: address.clone() }).await;
        let report = tokio::spawn(report(reports, gateway.held.clone()));
        tokio::spawn(tell_speed(gateway.clone()));

        loop {
            tokio::select! {
                command = next_command(&mut commands) => match command? {
                    Some(GatewayCommand::Scope { scope }) => {
                        change_scope.send_replace(Arc::new(scope));
                        // Says that it is in force.
                        let event = GatewayEvent::Ready { address: address.clone() };
                        let _ = events.send(event).await;
                    }
                    Some(GatewayCommand::Slot { slot, usage }) => {
                        gateway.health.start(slot, usage);
                        let _ = events.send(GatewayEvent::SlotReady { slot }).await;
                    }
                    Some(GatewayCommand::Release { slot, dont_hold_again }) => {
                        gateway.health.release(slot, dont_hold_again);
                    }
                    Some(GatewayCommand::Send { id, request }) => {
                        let gateway = gateway.clone();
                        sending.retain(|_, sent| !sent.is_finished());
                        let sent = tokio::spawn(async move {
                            let exchange = gateway.send_exactly(GATEWAY_OWN, request).await;
                            gateway.tell(GatewayEvent::Sent { id, exchange }).await;
                        });
                        sending.insert(id, sent.abort_handle());
                    }
                    Some(GatewayCommand::Cancel { id }) => {
                        if let Some(sent) = sending.remove(&id) {
                            sent.abort();
                        }
                    }
                    None => return Ok(()),
                },
                Some(ended) = doors.join_next() => {
                    let why = ended.map_or_else(|err| err.to_string(), |err| err.to_string());
                    return Err(std::io::Error::other(format!("a door is broken: {why}")));
                }
                () = events.closed() => {
                    report.abort();
                    return Err(std::io::Error::other("the core stopped listening"));
                }
            }
        }
    }

    /// Says once a second how fast it goes, when that changed.
    async fn tell_speed(gateway: Arc<Gateway>) {
        let mut second = tokio::time::interval(Duration::from_secs(1));
        second.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        let mut told = 0;
        loop {
            second.tick().await;
            let per_second = gateway.pace.taken();
            // Only for show, so it isn't worth waiting for room.
            if per_second != told
                && gateway.events.try_send(GatewayEvent::Speed { per_second }).is_ok()
            {
                told = per_second;
            }
        }
    }

    /// How many files the connections of programs and to targets may have open together.
    fn room_for_connections() -> usize {
        let mut limit = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        // SAFETY: both calls only use `limit`, which is valid and outlives them.
        let files = unsafe {
            if libc::getrlimit(libc::RLIMIT_NOFILE, &mut limit) != 0 {
                1024
            } else {
                let before = limit.rlim_cur;
                limit.rlim_cur = limit.rlim_max.min(MOST_FILES as libc::rlim_t).max(before);
                let raised = libc::setrlimit(libc::RLIMIT_NOFILE, &limit) == 0;
                if raised { limit.rlim_cur } else { before }
            }
        };
        (files as usize).min(MOST_FILES).saturating_sub(SET_ASIDE).max(SET_ASIDE)
    }

    /// Only returns when no connection can be taken anymore.
    async fn accept(gateway: Arc<Gateway>, listener: TcpListener, slot: u8) -> std::io::Error {
        loop {
            // One file for the program's side, one for the target's.
            let room = match gateway.room.clone().acquire_many_owned(2).await {
                Ok(room) => room,
                Err(closed) => return std::io::Error::other(closed),
            };
            match listener.accept().await {
                Ok((client, _)) => {
                    let gateway = gateway.clone();
                    tokio::spawn(async move {
                        gateway.serve(client, slot).await;
                        drop(room);
                    });
                }
                Err(err) => match err.raw_os_error() {
                    Some(libc::EMFILE | libc::ENFILE | libc::ENOBUFS | libc::ENOMEM) => return err,
                    // Only this one connection failed.
                    _ => tracing::info!("a program's connection broke off: {err}"),
                },
            }
        }
    }

    fn saved_ports(home: &Path) -> Vec<u16> {
        std::fs::read_to_string(home.join("ports"))
            .unwrap_or_default()
            .split_whitespace()
            .filter_map(|port| port.parse().ok())
            .collect()
    }

    /// Takes the same ports as last time when they are free, because open shells know them.
    async fn listen(home: &Path) -> std::io::Result<(Vec<u16>, Vec<(u8, TcpListener)>)> {
        let before = saved_ports(home);
        let mut ports = Vec::new();
        let mut listeners = Vec::new();
        for slot in 0..GATEWAY_SLOTS {
            let wanted = before.get(usize::from(slot)).copied().unwrap_or(0);
            let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, wanted)).await {
                Ok(listener) => listener,
                Err(_) => TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await?,
            };
            let port = listener.local_addr()?.port();
            ports.push(port);
            listeners.push((slot, listener));
            // Without it, connections over IPv6 are refused, as they are led to this port.
            match TcpListener::bind((Ipv6Addr::LOCALHOST, port)).await {
                Ok(listener) => listeners.push((slot, listener)),
                Err(err) => tracing::info!("no IPv6 at the Gateway: {err}"),
            }
        }
        let list: Vec<String> = ports.iter().map(u16::to_string).collect();
        std::fs::write(home.join("ports"), list.join(" "))?;
        Ok((ports, listeners))
    }

    async fn next_command(
        input: &mut tokio::io::Stdin,
    ) -> std::io::Result<Option<GatewayCommand>> {
        let len = match input.read_u32().await {
            Ok(len) => len as usize,
            Err(err) if err.kind() == std::io::ErrorKind::UnexpectedEof => return Ok(None),
            Err(err) => return Err(err),
        };
        if len == 0 || len > MAX_RPC_FRAME_BYTES {
            return Err(std::io::Error::other("a command of an impossible size"));
        }
        let mut body = vec![0; len];
        input.read_exact(&mut body).await?;
        serde_json::from_slice(&body).map(Some).map_err(std::io::Error::other)
    }

    /// The Linux group of a slot. It tells the firewall which door of the Gateway is its own.
    pub fn group_of(slot: u8, uid: u32) -> u32 {
        if slot == 0 || slot >= GATEWAY_SLOTS {
            uid
        } else {
            GATEWAY_GROUPS + u32::from(slot)
        }
    }

    /// What tells programs about the Gateway. Those that don't listen end up there all the same.
    pub fn environment(slug: &str, slot: u8) -> Vec<(String, String)> {
        let home = folder(slug);
        let Some(port) = saved_ports(&home).get(usize::from(slot)).copied() else {
            return Vec::new();
        };
        let proxy = format!("http://127.0.0.1:{port}");
        let trusted = home.join("bundle.pem").to_string_lossy().into_owned();
        let mut all = vec![(PROXY_VAR.to_string(), proxy.clone())];
        for name in ["http_proxy", "https_proxy", "all_proxy"] {
            all.push((name.to_string(), proxy.clone()));
            all.push((name.to_ascii_uppercase(), proxy.clone()));
        }
        for name in
            ["SSL_CERT_FILE", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"]
        {
            all.push((name.to_string(), trusted.clone()));
        }
        all
    }

    async fn report(mut events: mpsc::Receiver<GatewayEvent>, held: Arc<AtomicUsize>) {
        let mut out = tokio::io::stdout();
        while let Some(event) = events.recv().await {
            let body = serde_json::to_vec(&event);
            if let GatewayEvent::Seen { exchange } = &event {
                held.fetch_sub(weight(exchange), Ordering::Relaxed);
            }
            let Ok(body) = body else { continue };
            let sent = async {
                out.write_u32(body.len() as u32 + 1).await?;
                out.write_u8(PTY_TAG_EVENT).await?;
                out.write_all(&body).await?;
                out.flush().await
            };
            if sent.await.is_err() {
                return;
            }
        }
    }
}

#[cfg(test)]
mod tests;
