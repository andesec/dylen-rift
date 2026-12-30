//! Tries which ports of a target are open. Only the Gateway can tell: to every program, a
//! connection it made for them looks open.

use std::collections::{BTreeMap, VecDeque};
use std::net::{IpAddr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use chrono::Utc;
use core_security::ScopeEnforcer;
use tokio::io::{AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::sync::Semaphore;
use tokio::task::JoinSet;

use super::pipe::Pipe;
use super::pace::Lane;
use super::{connect, Gateway};

pub const METHOD: &str = "FINDPORTS";
/// Long enough for the system to try a second time when a packet got lost.
const PATIENCE: Duration = Duration::from_secs(3);
/// Connections being tried at the same time.
const AT_ONCE: usize = 512;
/// Tried first on every address of a range. One that answers on none of them is skipped.
const USUAL: [u16; 6] = [80, 443, 22, 445, 3389, 8080];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Port {
    Open,
    Closed,
    Silent,
}

/// Where to try ports.
struct Wanted {
    /// One after the other: a range can have more addresses than fit into memory.
    addresses: Box<dyn Iterator<Item = IpAddr> + Send>,
    is_range: bool,
    /// What the address was looked up for.
    name: Option<String>,
}

impl Gateway {
    /// Answers `FINDPORTS <host or range> HTTP/1.1` with a `Ports:` header, one line at a time:
    /// `open <address> <port>`, then `done <addresses that answered> <ports tried>`, or
    /// `refused <reason>`. Ends when whoever asked is gone.
    pub(super) async fn find_ports(&self, client: Pipe, slot: u8, target: &str, ports: &str) {
        let (mut reads, mut writes) = tokio::io::split(client.io);
        let gone = async {
            let mut more = [0; 64];
            while matches!(reads.read(&mut more).await, Ok(count) if count > 0) {}
        };
        let answer = async {
            writes.write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").await?;
            match self.addresses(target).await {
                Ok(wanted) => {
                    self.try_ports(&mut writes, slot, wanted, &ports_in(ports)).await?;
                }
                Err(why) => writes.write_all(format!("refused {why}\n").as_bytes()).await?,
            }
            writes.shutdown().await
        };
        tokio::select! {
            _ = answer => {}
            () = gone => {}
        }
    }

    async fn addresses(&self, target: &str) -> Result<Wanted, String> {
        let in_words = |failed| match failed {
            connect::Failed::Blocked(_, reason) | connect::Failed::NoAnswer(_, reason) => reason,
        };
        let scope = self.scope();
        connect::in_hours(&scope).map_err(in_words)?;
        // Each address is checked with its port before it is tried.
        if let Ok(range) = target.parse::<ipnet::IpNet>() {
            return Ok(Wanted { addresses: Box::new(range.hosts()), is_range: true, name: None });
        }
        let (ip, name) = match target.parse::<IpAddr>() {
            Ok(ip) => (ip, None),
            Err(_) => {
                let ip = connect::look_up(&scope, target).await.map_err(in_words)?;
                (ip, Some(target.to_string()))
            }
        };
        Ok(Wanted { addresses: Box::new(std::iter::once(ip)), is_range: false, name })
    }

    /// Waits while the testing hours are over. The program that asked is on hold then, too.
    async fn until_open(&self) {
        let mut scope = self.scope.clone();
        loop {
            let hours = scope.borrow_and_update().testing_hours.clone();
            let now = Utc::now();
            if hours.is_open(now) {
                return;
            }
            let left = hours.next_change(now).and_then(|next| (next - now).to_std().ok());
            tokio::select! {
                () = tokio::time::sleep(left.unwrap_or_default()) => {}
                changed = scope.changed() => {
                    if changed.is_err() {
                        return;
                    }
                }
            }
        }
    }

    async fn try_ports(
        &self,
        client: &mut (impl AsyncWrite + Unpin),
        slot: u8,
        Wanted { mut addresses, is_range, name }: Wanted,
        ports: &[u16],
    ) -> std::io::Result<()> {
        let mut answered = 0_u64;
        let mut tried = 0_u64;
        // One after the other, so memory stays small however large the range is.
        loop {
            let block: Vec<IpAddr> = addresses.by_ref().take(256).collect();
            if block.is_empty() {
                break;
            }
            let mut known: BTreeMap<IpAddr, BTreeMap<u16, Port>> = BTreeMap::new();
            let mut rounds: Vec<Vec<(IpAddr, u16)>> = Vec::new();
            if is_range {
                let usual: Vec<u16> =
                    USUAL.iter().copied().filter(|port| ports.contains(port)).collect();
                let usual = if usual.is_empty() { ports[..ports.len().min(3)].to_vec() } else { usual };
                rounds.push(pairs(&block, &usual));
            }
            rounds.push(pairs(&block, ports));
            for (round, pairs) in rounds.into_iter().enumerate() {
                let wanted: Vec<(IpAddr, u16)> = pairs
                    .into_iter()
                    .filter(|(ip, port)| {
                        let of_host = known.get(ip);
                        let done = of_host.is_some_and(|ports| ports.contains_key(port));
                        let gone = is_range
                            && round > 0
                            && of_host.is_none_or(|ports| {
                                ports.values().all(|port| *port == Port::Silent)
                            });
                        !done && !gone
                    })
                    .collect();
                tried += wanted.len() as u64;
                self.try_all(client, slot, wanted, name.as_deref(), &mut known).await?;
            }
            answered += known
                .values()
                .filter(|ports| ports.values().any(|port| *port != Port::Silent))
                .count() as u64;
        }
        client.write_all(format!("done {answered} {tried}\n").as_bytes()).await
    }

    async fn try_all(
        &self,
        client: &mut (impl AsyncWrite + Unpin),
        slot: u8,
        wanted: Vec<(IpAddr, u16)>,
        name: Option<&str>,
        known: &mut BTreeMap<IpAddr, BTreeMap<u16, Port>>,
    ) -> std::io::Result<()> {
        let room = Arc::new(Semaphore::new(AT_ONCE));
        let mut trying = JoinSet::new();
        let mut left = VecDeque::from(wanted);
        loop {
            if let Some((ip, port)) = left.pop_front() {
                self.until_open().await;
                let scope = self.scope();
                let host = name.map_or_else(|| ip.to_string(), str::to_string);
                if ScopeEnforcer::check_port(&scope, &host, ip, port).allowed {
                    self.pace.turn(Lane::Slot(slot)).await;
                    let places =
                        (room.clone().acquire_owned().await, self.room.clone().acquire_owned().await);
                    trying.spawn(async move {
                        let _places = places;
                        ((ip, port), try_one((ip, port).into()).await)
                    });
                } else {
                    // A large range outside the scope must not keep everything else waiting.
                    tokio::task::yield_now().await;
                }
            }
            // Reports what is ready, and at the end everything that is left.
            let waits = left.is_empty();
            while let Some(done) =
                if waits { trying.join_next().await } else { trying.try_join_next() }
            {
                let Ok(((ip, port), state)) = done else { continue };
                if state == Port::Silent && connect::in_hours(&self.scope()).is_err() {
                    // The firewall closed while it was on its way, so this says nothing.
                    left.push_back((ip, port));
                    continue;
                }
                known.entry(ip).or_default().insert(port, state);
                if state == Port::Open {
                    client.write_all(format!("open {ip} {port}\n").as_bytes()).await?;
                    client.flush().await?;
                }
            }
            if left.is_empty() {
                return Ok(());
            }
        }
    }
}

async fn try_one(address: SocketAddr) -> Port {
    match tokio::time::timeout(PATIENCE, TcpStream::connect(address)).await {
        Ok(Ok(_)) => Port::Open,
        Ok(Err(err)) if err.kind() == std::io::ErrorKind::ConnectionRefused => Port::Closed,
        _ => Port::Silent,
    }
}

fn pairs(addresses: &[IpAddr], ports: &[u16]) -> Vec<(IpAddr, u16)> {
    // Port by port, so a single host isn't hit with everything at once.
    ports.iter().flat_map(|port| addresses.iter().map(|ip| (*ip, *port))).collect()
}

/// `80,443,8000-8100`, without repeats and in the order given.
pub fn ports_in(text: &str) -> Vec<u16> {
    let mut seen = std::collections::HashSet::new();
    text.split(',')
        .filter_map(|part| {
            let (first, last) = part.trim().split_once('-').unwrap_or((part.trim(), part.trim()));
            Some(first.parse::<u16>().ok()?..=last.parse::<u16>().ok()?)
        })
        .flatten()
        .filter(|port| *port != 0 && seen.insert(*port))
        .collect()
}
