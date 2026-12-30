//! Keeps everything that leaves an engagement to its one speed limit, by making it wait in line.

use std::collections::{BTreeMap, VecDeque};
use std::ops::Bound;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use core_domain::ScopePolicy;
use tokio::sync::{oneshot, watch};
use tokio::time::Instant;

/// Who waits for a turn. The order counts: whoever is `First` never waits for the others, and those
/// take turns, so that none of them can keep the rest from getting on.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Lane {
    /// Single requests of the user, and Rift's own look at a target that doesn't answer.
    First,
    /// Single requests of the agent.
    Agent,
    /// A run or a shell tab.
    Slot(u8),
}

pub struct Pace {
    scope: watch::Receiver<Arc<ScopePolicy>>,
    line: Arc<Mutex<Line>>,
}

#[derive(Default)]
struct Line {
    waiting: BTreeMap<Lane, VecDeque<oneshot::Sender<()>>>,
    /// Someone is calling up those who wait.
    is_called: bool,
    /// Who had the last turn, apart from `First`.
    last: Option<Lane>,
    /// When the last turn was due.
    last_at: Option<Instant>,
    /// Turns since this was last asked for.
    taken: u32,
}

fn locked(line: &Mutex<Line>) -> MutexGuard<'_, Line> {
    // The line is whole after every change.
    line.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

impl Pace {
    pub fn new(scope: watch::Receiver<Arc<ScopePolicy>>) -> Self {
        Self { scope, line: Arc::default() }
    }

    /// Waits for a turn. Dropping this leaves the line without using one up.
    pub async fn turn(&self, lane: Lane) {
        let (call, called) = oneshot::channel();
        {
            let mut line = locked(&self.line);
            line.waiting.entry(lane).or_default().push_back(call);
            if !std::mem::replace(&mut line.is_called, true) {
                tokio::spawn(call_up(self.line.clone(), self.scope.clone()));
            }
        }
        let _ = called.await;
    }

    /// How many turns there were since the last time this was asked.
    pub fn taken(&self) -> u32 {
        std::mem::take(&mut locked(&self.line).taken)
    }
}

/// Gives turns, evenly spread, until nobody waits anymore.
async fn call_up(line: Arc<Mutex<Line>>, mut scope: watch::Receiver<Arc<ScopePolicy>>) {
    loop {
        // A limit that changes counts for the turn that is waited for now.
        let (due, every) = loop {
            let limit = u64::from(scope.borrow_and_update().max_requests_per_sec.max(1));
            // Rounded up, so that a second never holds one too many.
            let every = Duration::from_nanos(1_000_000_000_u64.div_ceil(limit));
            let last = locked(&line).last_at;
            let due = last.map_or_else(Instant::now, |last| last + every);
            tokio::select! {
                biased;
                () = tokio::time::sleep_until(due) => break (due, every),
                changed = scope.changed() => {
                    if changed.is_err() {
                        tokio::time::sleep_until(due).await;
                        break (due, every);
                    }
                }
            }
        };
        // Timers are late by a little, which would add up. More than that isn't caught up on,
        // because it would come out as a burst.
        let now = Instant::now();
        let at = if now < due + every { due } else { now };
        let mut line = locked(&line);
        if !line.call_next(at) {
            line.is_called = false;
            return;
        }
    }
}

impl Line {
    /// Whose turn it is.
    fn next(&self) -> Option<Lane> {
        let first = *self.waiting.keys().next()?;
        if first == Lane::First {
            return Some(first);
        }
        let after = self.last.map_or(Bound::Unbounded, Bound::Excluded);
        let next = self.waiting.range((after, Bound::Unbounded)).next();
        Some(next.map_or(first, |(lane, _)| *lane))
    }

    /// Gives the next one its turn. False when nobody waits.
    fn call_next(&mut self, at: Instant) -> bool {
        while let Some(lane) = self.next() {
            let mut called = false;
            if let Some(waiting) = self.waiting.get_mut(&lane) {
                // Fails for whoever stopped waiting.
                called = waiting.pop_front().is_some_and(|call| call.send(()).is_ok());
                if waiting.is_empty() {
                    self.waiting.remove(&lane);
                }
            }
            if called {
                if lane != Lane::First {
                    self.last = Some(lane);
                }
                self.last_at = Some(at);
                self.taken += 1;
                return true;
            }
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pace(limit: u32) -> (Arc<Pace>, watch::Sender<Arc<ScopePolicy>>) {
        let scope = |limit| ScopePolicy { max_requests_per_sec: limit, ..ScopePolicy::default() };
        let (change, scope) = watch::channel(Arc::new(scope(limit)));
        (Arc::new(Pace::new(scope)), change)
    }

    type Turns = Arc<Mutex<Vec<(Lane, Instant)>>>;

    /// Lets `count` requests of a lane wait at the same time.
    fn crowd(pace: &Arc<Pace>, turns: &Turns, lane: Lane, count: usize) {
        for _ in 0..count {
            let (pace, turns) = (pace.clone(), turns.clone());
            tokio::spawn(async move {
                pace.turn(lane).await;
                turns.lock().unwrap().push((lane, Instant::now()));
            });
        }
    }

    fn fullest_second(turns: &[(Lane, Instant)]) -> usize {
        let second = Duration::from_secs(1);
        let within = |from: Instant| {
            turns.iter().filter(|(_, at)| (from..from + second).contains(at)).count()
        };
        turns.iter().map(|(_, at)| within(*at)).max().unwrap_or(0)
    }

    #[tokio::test(start_paused = true)]
    async fn all_together_keep_the_limit_and_nobody_is_left_behind() {
        let (pace, change) = pace(15);
        let turns = Turns::default();
        // A scan that asks for far more than the others, and got there first.
        crowd(&pace, &turns, Lane::Slot(1), 300);
        tokio::time::sleep(Duration::from_millis(500)).await;
        crowd(&pace, &turns, Lane::Slot(2), 30);
        crowd(&pace, &turns, Lane::Agent, 30);
        tokio::time::sleep(Duration::from_millis(2_010)).await;
        let asked = Instant::now();
        crowd(&pace, &turns, Lane::First, 3);
        tokio::time::sleep(Duration::from_secs(3)).await;

        let so_far = turns.lock().unwrap().clone();
        assert_eq!(fullest_second(&so_far), 15);
        let after: Vec<Lane> =
            so_far.iter().filter(|(_, at)| *at >= asked).map(|(lane, _)| *lane).collect();
        assert_eq!(after[..3], [Lane::First; 3], "the user goes first");
        let of = |wanted| after[3..].iter().filter(|lane| **lane == wanted).count();
        let shares = [of(Lane::Agent), of(Lane::Slot(1)), of(Lane::Slot(2))];
        assert!(shares.iter().max().unwrap() - shares.iter().min().unwrap() <= 1, "{shares:?}");

        // A lower limit counts at once.
        let slower = ScopePolicy { max_requests_per_sec: 1, ..ScopePolicy::default() };
        change.send_replace(Arc::new(slower));
        let changed = Instant::now();
        tokio::time::sleep(Duration::from_secs(5)).await;
        let later: Vec<(Lane, Instant)> =
            turns.lock().unwrap().iter().filter(|(_, at)| *at > changed).copied().collect();
        assert_eq!(fullest_second(&later), 1);
        assert!((4..=5).contains(&later.len()), "{}", later.len());
    }

    #[tokio::test(start_paused = true)]
    async fn who_gives_up_uses_no_turn() {
        let (pace, _change) = pace(1);
        let turns = Turns::default();
        crowd(&pace, &turns, Lane::Slot(1), 1);
        tokio::time::sleep(Duration::from_millis(10)).await;
        for _ in 0..5 {
            let gave_up = tokio::time::timeout(Duration::from_millis(1), pace.turn(Lane::Slot(1)));
            assert!(gave_up.await.is_err());
        }
        crowd(&pace, &turns, Lane::Slot(2), 1);
        tokio::time::sleep(Duration::from_millis(1_100)).await;
        assert_eq!(turns.lock().unwrap().len(), 2);
        assert_eq!(pace.taken(), 2);
    }
}
