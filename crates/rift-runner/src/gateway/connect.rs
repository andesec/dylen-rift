//! Making connections to targets. Nothing else in the Gateway does, apart from trying ports.

use std::io::ErrorKind;
use std::net::{IpAddr, SocketAddr};
use std::time::Duration;

use core_domain::{BlockedBy, ScopePolicy};
use core_security::ScopeEnforcer;
use tokio::net::TcpStream;

/// How long a target gets to accept a connection.
const PATIENCE: Duration = Duration::from_secs(10);

/// Why there is no connection, in the user's words.
pub enum Failed {
    Blocked(BlockedBy, String),
    NoAnswer(Why, String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Why {
    NoAddress,
    Refused,
    Silent,
}

/// Outside the testing hours nothing leaves. The firewall sees to that, too, but can't say why.
pub fn in_hours(scope: &ScopePolicy) -> Result<(), Failed> {
    if scope.testing_hours.is_open(chrono::Utc::now()) {
        Ok(())
    } else {
        let hours = scope.testing_hours.describe();
        let reason = format!("Outside the testing hours ({hours})");
        Err(Failed::Blocked(BlockedBy::TestingHours, reason))
    }
}

/// The addresses of a host, through the scoped DNS service.
async fn addresses(host: &str, port: u16) -> Result<Vec<SocketAddr>, Failed> {
    let none = || Failed::NoAnswer(Why::NoAddress, format!("The name {host} has no address."));
    let found: Vec<SocketAddr> =
        tokio::net::lookup_host((host, port)).await.map_err(|_| none())?.collect();
    if found.is_empty() {
        return Err(none());
    }
    Ok(found)
}

/// The first address of a host. Which ports of it may be tried is checked for each.
pub async fn look_up(scope: &ScopePolicy, host: &str) -> Result<IpAddr, Failed> {
    in_hours(scope)?;
    Ok(addresses(host, 0).await?[0].ip())
}

/// Looks a host up, unless it is an address already, and connects to an address the scope allows. The address that was checked is the
/// one that is used, so a name that changes its address in between changes nothing.
pub async fn to_host(scope: &ScopePolicy, host: &str, port: u16) -> Result<TcpStream, Failed> {
    in_hours(scope)?;
    let mut failed = None;
    for address in addresses(host, port).await? {
        let checked = ScopeEnforcer::check_resolved_ip(scope, address.ip(), Some(port));
        if !checked.allowed {
            failed = Some(Failed::Blocked(BlockedBy::Scope, checked.reason));
            continue;
        }
        match to_address(address).await {
            Ok(target) => return Ok(target),
            Err(why) => failed = Some(why),
        }
    }
    Err(failed.unwrap_or_else(|| {
        Failed::NoAnswer(Why::NoAddress, format!("The name {host} has no address."))
    }))
}

/// Connects to an address that was checked.
pub async fn to_address(address: SocketAddr) -> Result<TcpStream, Failed> {
    let target = match tokio::time::timeout(PATIENCE, TcpStream::connect(address)).await {
        Ok(Ok(target)) => target,
        Ok(Err(err)) if err.kind() == ErrorKind::ConnectionRefused => {
            return Err(Failed::NoAnswer(Why::Refused, format!("{address} refuses connections.")));
        }
        Ok(Err(err)) => {
            tracing::info!("no connection: {err}");
            return Err(Failed::NoAnswer(Why::Silent, format!("{address} can't be reached.")));
        }
        Err(_) => {
            return Err(Failed::NoAnswer(Why::Silent, format!("{address} doesn't answer.")));
        }
    };
    let _ = target.set_nodelay(true);
    Ok(target)
}
