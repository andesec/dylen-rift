//! Sends one request as someone wrote it in the editor.

use std::time::{Duration, Instant};

use core_domain::{BlockedBy, Captured, ExactRequest, Exchange, ExchangeOutcome};

use super::pace::Lane;
use super::pipe::Pipe;
use super::{blocked, connect, exchange, http, outcome_of, tls, Gateway, Place};

/// How long a target may take to answer. What arrived by then is kept.
const PATIENCE: Duration = Duration::from_secs(30);

impl Gateway {
    /// Checks a request like any other, sends it and brings back what came of it.
    pub(super) async fn send_exactly(&self, slot: u8, request: ExactRequest) -> Exchange {
        self.pace.turn(if request.by_agent { Lane::Agent } else { Lane::First }).await;
        let since = Instant::now();
        let host = request.host.trim().trim_end_matches('.').to_ascii_lowercase();
        let mut place = Place::new(host, true, request.port);
        place.web = true;
        let line = http::first_line(&request.bytes);
        let written = Captured::whole(http::head_of(&request.bytes).to_vec());
        let failed = |place: &Place, outcome| Exchange {
            method: line.as_ref().map(|(method, _)| method.clone()),
            target: line.as_ref().map(|(_, target)| target.clone()),
            request_head: written.clone(),
            ..exchange(slot, place, since, outcome)
        };

        let (bytes, target) = {
            let scope = self.scope();
            let parsed = match http::whole_request(&request.bytes) {
                Ok(parsed) => parsed,
                Err(reason) => return failed(&place, blocked(BlockedBy::Unreadable, reason)),
            };
            place.encrypted = request.encrypted;
            match http::resolve(&scope, &parsed, Some(&place)) {
                Ok((_, target)) => {
                    let mut bytes = parsed.for_target(&target);
                    bytes.extend_from_slice(&request.bytes[parsed.len..]);
                    (bytes, target)
                }
                Err((_, by, reason)) => return failed(&place, blocked(by, reason)),
            }
        };

        let mut pipe = match connect::to_host(&self.scope(), &place.host, place.port).await {
            Ok(connected) => Pipe::new(connected),
            Err(why) => return failed(&place, outcome_of(why)),
        };
        if place.encrypted {
            pipe = match tls::to_target(pipe, &place.host).await {
                Ok((pipe, seen)) => {
                    place.remark = seen.problem;
                    pipe
                }
                Err(reason) => return failed(&place, ExchangeOutcome::NoAnswer { reason }),
            };
        }
        let (taken, outcome) = http::once(pipe, &bytes, PATIENCE).await;
        Exchange {
            target: Some(target),
            method: line.as_ref().map(|(method, _)| method.clone()),
            ..taken.into_exchange(exchange(slot, &place, since, outcome))
        }
    }
}
