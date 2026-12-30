//! Notices when a target stops answering, finds out why, and keeps a run from talking to nobody.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use chrono::Utc;
use core_domain::{
    Exchange, ExchangeOutcome, GatewayEvent, SlotUse, Trouble, TroubleCause, GATEWAY_OWN,
};
use core_security::ScopeEnforcer;
use tokio::sync::watch;

use super::connect::{self, Failed, Why};
use super::pace::Lane;
use super::pipe::Pipe;
use super::{exchange, http, still_allowed, tls, Gateway, Place};

/// Failures in a row before Rift looks into it.
const ENOUGH: u32 = 3;
/// How long looking into it may take.
const CHECK_TAKES: Duration = Duration::from_secs(10);
/// How often, and how many times, a target that is gone is looked at again.
const LOOK_AGAIN: Duration = Duration::from_secs(30);
const LOOKS: u32 = 10;

/// What went wrong with one request.
pub struct Failure {
    pub words: String,
    /// The target said itself that this is too fast.
    pub too_fast: bool,
}

#[derive(Default)]
pub struct Health {
    slots: Mutex<HashMap<u8, Slot>>,
}

#[derive(Default)]
struct Slot {
    /// Differs for everything that uses the slot, one after the other.
    round: u64,
    /// Goes away with this use of the slot.
    in_use: watch::Sender<()>,
    usage: SlotUse,
    /// The user said to go on whatever happens.
    left_alone: bool,
    hosts: HashMap<(String, u16), Host>,
}

struct Host {
    failures: u32,
    /// It was looked into since the last success, and seemed fine.
    seemed_fine: bool,
    /// Requests to it may go.
    open: watch::Sender<bool>,
    /// How often they were stopped. Tells one time from the next.
    stops: u64,
}

impl Default for Host {
    fn default() -> Self {
        Self { failures: 0, seemed_fine: false, open: watch::channel(true).0, stops: 0 }
    }
}

impl Health {
    fn slots(&self) -> MutexGuard<'_, HashMap<u8, Slot>> {
        self.slots.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Something new uses a slot. Whatever still waited for the one before is dropped.
    pub fn start(&self, slot: u8, usage: SlotUse) {
        let mut slots = self.slots();
        let round = slots.get(&slot).map_or(0, |slot| slot.round + 1);
        slots.insert(slot, Slot { round, usage, ..Slot::default() });
    }

    pub fn usage(&self, slot: u8) -> SlotUse {
        self.slots().get(&slot).map(|slot| slot.usage).unwrap_or_default()
    }

    /// Returns when something else uses a slot than now.
    pub async fn over(&self, slot: u8) {
        let in_use = self.slots().get(&slot).map(|slot| slot.in_use.subscribe());
        match in_use {
            Some(mut in_use) => while in_use.changed().await.is_ok() {},
            None => std::future::pending().await,
        }
    }

    /// Whether requests to a host may go right now.
    pub fn is_open(&self, slot: u8, place: &Place) -> bool {
        self.slots()
            .get(&slot)
            .and_then(|slot| slot.hosts.get(&(place.host.clone(), place.port)))
            .is_none_or(|host| *host.open.borrow())
    }

    /// Lets everything of a run go on.
    pub fn release(&self, slot: u8, dont_hold_again: bool) {
        if let Some(slot) = self.slots().get_mut(&slot) {
            slot.left_alone |= dont_hold_again;
            for host in slot.hosts.values_mut() {
                host.failures = 0;
                host.seemed_fine = false;
                host.open.send_replace(true);
            }
        }
    }

    /// Waits while a host is being looked into, or is gone. False when something else uses the slot
    /// by then: what waited belongs to a run that is over.
    pub async fn wait(&self, slot: u8, place: &Place) -> bool {
        let open = self
            .slots()
            .get(&slot)
            .and_then(|slot| slot.hosts.get(&(place.host.clone(), place.port)))
            .map(|host| host.open.subscribe());
        match open {
            Some(mut open) => open.wait_for(|open| *open).await.is_ok(),
            None => true,
        }
    }

    /// Notes how a request went. Returns which stop this is when it is time to look into it, and
    /// whether that was done before without finding anything.
    fn note(&self, slot: u8, place: &Place, failed: bool, too_fast: bool) -> Option<(Stop, bool)> {
        let mut slots = self.slots();
        let slot = slots.get_mut(&slot)?;
        if !slot.usage.watched || slot.left_alone {
            return None;
        }
        let round = slot.round;
        let host = slot.hosts.entry((place.host.clone(), place.port)).or_default();
        if !*host.open.borrow() {
            // Was under way already when the others failed.
            return None;
        }
        if !failed {
            host.failures = 0;
            host.seemed_fine = false;
            return None;
        }
        host.failures += 1;
        if host.failures < ENOUGH {
            return None;
        }
        host.failures = 0;
        host.open.send_replace(false);
        host.stops += 1;
        let before = std::mem::replace(&mut host.seemed_fine, true);
        Some((Stop { round, number: host.stops }, before || too_fast))
    }

    /// Whether a run still waits for this host, and because of this stop.
    fn waits(&self, slot: u8, stop: Stop, place: &Place) -> bool {
        self.slots().get(&slot).is_some_and(|slot| {
            slot.round == stop.round
                && slot
                    .hosts
                    .get(&(place.host.clone(), place.port))
                    .is_some_and(|host| host.stops == stop.number && !*host.open.borrow())
        })
    }

    fn reopen(&self, slot: u8, stop: Stop, place: &Place) {
        if !self.waits(slot, stop, place) {
            return;
        }
        if let Some(slot) = self.slots().get_mut(&slot) {
            if let Some(host) = slot.hosts.get_mut(&(place.host.clone(), place.port)) {
                host.open.send_replace(true);
            }
        }
    }
}

/// One time that requests to a host were stopped.
#[derive(Clone, Copy)]
struct Stop {
    round: u64,
    number: u64,
}

impl Gateway {
    /// Notes how a request of a run went, and looks into it when the target keeps failing.
    pub(super) fn went(&self, slot: u8, place: &Place, failure: Option<Failure>) {
        let too_fast = failure.as_ref().is_some_and(|failure| failure.too_fast);
        let Some((stop, hold)) = self.health.note(slot, place, failure.is_some(), too_fast) else {
            return;
        };
        let (Some(gateway), Some(failure)) = (self.me.upgrade(), failure) else { return };
        let place = place.clone();
        tokio::spawn(async move { gateway.look_into(slot, stop, place, failure, hold).await });
    }

    /// `hold`: an ordinary answer from the target doesn't explain the failures.
    async fn look_into(
        self: Arc<Self>,
        slot: u8,
        stop: Stop,
        place: Place,
        failure: Failure,
        hold: bool,
    ) {
        let at = Utc::now();
        let (found, checked) = self.examine(&place).await;
        let cause = match found {
            _ if failure.too_fast => TroubleCause::AsksToSlowDown,
            Some(cause) => cause,
            None if hold => TroubleCause::DropsThese,
            None => return self.health.reopen(slot, stop, &place),
        };
        if !self.health.waits(slot, stop, &place) {
            return;
        }
        let trouble = Trouble {
            at,
            host: place.host.clone(),
            port: place.port,
            cause,
            failed: failure.words,
            checked,
            came_back: false,
        };
        self.tell(GatewayEvent::Trouble { slot, trouble }).await;
        // Only a target that is gone can come back. Anything else needs a decision.
        let gone = matches!(
            cause,
            TroubleCause::NoAddress
                | TroubleCause::RefusesConnections
                | TroubleCause::DoesntAnswer
                | TroubleCause::NoEncryption
        );
        for _ in 0..if gone { LOOKS } else { 0 } {
            tokio::time::sleep(LOOK_AGAIN).await;
            if !self.health.waits(slot, stop, &place) {
                return;
            }
            if self.examine(&place).await.0.is_none() {
                self.tell(GatewayEvent::Back { slot }).await;
                return self.health.reopen(slot, stop, &place);
            }
        }
        if self.health.waits(slot, stop, &place) {
            self.tell(GatewayEvent::GaveUp { slot }).await;
        }
    }

    /// Asks a target for its start page the way a browser would. Returns what is wrong with it, or
    /// `None` when it answers, and what was tried.
    async fn examine(&self, place: &Place) -> (Option<TroubleCause>, Vec<String>) {
        let mut checked = Vec::new();
        self.pace.turn(Lane::First).await;
        let result = tokio::time::timeout(CHECK_TAKES, self.ask_start_page(place, &mut checked));
        match result.await {
            Ok(cause) => (cause, checked),
            Err(_) => {
                checked.push("Nothing came back within 10 seconds.".into());
                (Some(TroubleCause::DoesntAnswer), checked)
            }
        }
    }

    async fn ask_start_page(
        &self,
        place: &Place,
        checked: &mut Vec<String>,
    ) -> Option<TroubleCause> {
        let scope = self.scope();
        // The scope or the testing hours changed. The next request says so.
        if !still_allowed(&scope, place) {
            return None;
        }
        let mut place = place.clone();
        let mut target = match connect::to_host(&scope, &place.host, place.port).await {
            Ok(target) => Pipe::new(target),
            Err(Failed::Blocked(..)) => return None,
            Err(Failed::NoAnswer(why, words)) => {
                checked.push(words);
                return Some(match why {
                    Why::NoAddress => TroubleCause::NoAddress,
                    Why::Refused => TroubleCause::RefusesConnections,
                    Why::Silent => TroubleCause::DoesntAnswer,
                });
            }
        };
        checked.push("It accepts connections.".into());
        if place.encrypted {
            target = match tls::to_target(target, &place.host).await {
                Ok((target, seen)) => {
                    place.remark = seen.problem;
                    target
                }
                Err(words) => {
                    checked.push(words);
                    return Some(TroubleCause::NoEncryption);
                }
            };
            checked.push("An encrypted connection works.".into());
        }
        if !place.web || ScopeEnforcer::excluded_path(&scope, "/").is_some() {
            return None;
        }

        let since = Instant::now();
        let bytes = format!(
            "GET / HTTP/1.1\r\nHost: {}\r\nUser-Agent: Mozilla/5.0\r\nAccept: */*\r\n\
             Connection: close\r\n\r\n",
            http::host_header(&place)
        );
        let (taken, outcome) = http::once(target, bytes.as_bytes(), CHECK_TAKES).await;
        let status = match &outcome {
            ExchangeOutcome::Answered { status } => *status,
            _ => None,
        };
        self.seen(Exchange {
            method: Some("GET".into()),
            target: Some("/".into()),
            ..taken.into_exchange(exchange(GATEWAY_OWN, &place, since, outcome.clone()))
        });
        match (status, outcome) {
            (Some(429 | 503), _) => {
                checked.push("Its start page answers that there are too many requests.".into());
                Some(TroubleCause::AsksToSlowDown)
            }
            (Some(status), _) => {
                checked.push(format!("Its start page answers with {status}."));
                None
            }
            (None, ExchangeOutcome::Answered { .. }) => {
                checked.push("What it answers isn't a web page.".into());
                Some(TroubleCause::Unclear)
            }
            _ => {
                checked.push("It closes the connection instead of answering.".into());
                Some(TroubleCause::Unclear)
            }
        }
    }
}
