//! The core's end of an engagement's Gateway: tells it the scope and who uses which door, and
//! hears what passed.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

use bollard::container::LogOutput;
use core_domain::{
    BlockedBy, ExactRequest, Exchange, ExchangeOutcome, GatewayAddress, GatewayCommand, GatewayEvent,
    ScopePolicy, SlotUse, Traffic, TrafficOrigin, TrafficSource, GATEWAY_OWN, GATEWAY_SLOTS,
    PTY_TAG_EVENT, Captured,
};
use core_orchestrator::News;
use futures_util::StreamExt;
use tokio::sync::{mpsc, oneshot};
use tokio::task::JoinHandle;
use zeroize::Zeroizing;

use super::local_container::ExecPipes;
use super::RuntimeError;
use crate::runs::{send_message, Frames, Pipe};

/// How long the Gateway gets to start or to take over a scope.
const PATIENCE: Duration = Duration::from_secs(15);
/// How often the number of a run's requests is told.
const COUNT_EVERY: Duration = Duration::from_secs(1);

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    // Everything behind these locks is whole after every change.
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// Hears about everything that passes any Gateway.
#[derive(Default)]
pub struct Listener {
    traffic: OnceLock<Box<dyn Fn(Traffic) + Send + Sync>>,
    speed: OnceLock<Box<dyn Fn(&str, u32) + Send + Sync>>,
}

impl Listener {
    pub fn set(&self, listener: impl Fn(Traffic) + Send + Sync + 'static) {
        let _ = self.traffic.set(Box::new(listener));
    }

    /// Is told an engagement and how much left for its targets during the last second.
    pub fn set_speed(&self, listener: impl Fn(&str, u32) + Send + Sync + 'static) {
        let _ = self.speed.set(Box::new(listener));
    }

    fn hear(&self, traffic: Traffic) {
        if let Some(listener) = self.traffic.get() {
            listener(traffic);
        }
    }

    fn hear_speed(&self, engagement_id: &str, per_second: u32) {
        if let Some(listener) = self.speed.get() {
            listener(engagement_id, per_second);
        }
    }
}

/// Says that nothing leaves anymore, however the Gateway ended.
struct Silence {
    engagement_id: String,
    listener: Arc<Listener>,
}

impl Drop for Silence {
    fn drop(&mut self) {
        self.listener.hear_speed(&self.engagement_id, 0);
    }
}

/// Who uses each door of one engagement's Gateway. Outlives the Gateway, because an open shell
/// keeps its door when the Gateway starts again.
#[derive(Default)]
pub struct Doors(Mutex<DoorList>);

#[derive(Default)]
struct DoorList {
    /// Behind each slot the last one that used it, so that what arrives late still has an owner.
    used: HashMap<u8, DoorUse>,
    turns: u64,
}

struct DoorUse {
    origin: TrafficOrigin,
    /// The login its requests carry. What is kept of them has the login's name instead.
    secret: Option<Zeroizing<String>>,
    usage: SlotUse,
    news: Option<mpsc::UnboundedSender<News>>,
    /// Counts up, to give the door that has been free the longest away first.
    turn: u64,
    free: bool,
    counts: Counts,
    told: Option<Instant>,
}

/// What became of the requests of one door.
#[derive(Debug, Clone, Copy, Default)]
pub struct Counts {
    pub answered: u64,
    pub unanswered: u64,
    /// Not sent, because Rift couldn't read them.
    pub unreadable: u64,
}

impl Doors {
    fn take(
        &self,
        origin: TrafficOrigin,
        secret: Option<Zeroizing<String>>,
        usage: SlotUse,
        news: Option<mpsc::UnboundedSender<News>>,
    ) -> Option<u8> {
        let mut list = locked(&self.0);
        let slot = (1..GATEWAY_SLOTS)
            .filter(|slot| list.used.get(slot).is_none_or(|used| used.free))
            .min_by_key(|slot| list.used.get(slot).map_or(0, |used| used.turn))?;
        list.turns += 1;
        let turn = list.turns;
        list.used.insert(
            slot,
            DoorUse {
                origin,
                secret,
                usage,
                news,
                turn,
                free: false,
                counts: Counts::default(),
                told: None,
            },
        );
        Some(slot)
    }

    fn in_use(&self) -> Vec<(u8, SlotUse)> {
        let list = locked(&self.0);
        list.used.iter().filter(|(_, used)| !used.free).map(|(slot, used)| (*slot, used.usage)).collect()
    }

    fn tell(&self, slot: u8, news: News) {
        if let Some(tell) = locked(&self.0).used.get(&slot).and_then(|used| used.news.as_ref()) {
            let _ = tell.send(news);
        }
    }

    /// Whose an exchange is. Counts it for them, and takes their login out of it.
    fn owner(&self, exchange: &mut Exchange) -> TrafficOrigin {
        let nobody = |source| TrafficOrigin {
            source,
            run_id: None,
            parent_id: None,
            login_label: None,
        };
        if exchange.slot == GATEWAY_OWN {
            return nobody(TrafficSource::Rift);
        }
        let mut list = locked(&self.0);
        let Some(used) = list.used.get_mut(&exchange.slot) else {
            return nobody(TrafficSource::Shell);
        };
        match exchange.outcome {
            ExchangeOutcome::Answered { .. } => used.counts.answered += 1,
            ExchangeOutcome::NoAnswer { .. } => used.counts.unanswered += 1,
            ExchangeOutcome::Blocked { by: BlockedBy::Unreadable, .. } => {
                used.counts.unreadable += 1;
            }
            ExchangeOutcome::Blocked { .. } => {}
        }
        if let (Some(secret), Some(label)) = (&used.secret, &used.origin.login_label) {
            let head = hide_login(&exchange.request_head.bytes, secret, label);
            exchange.request_head = Captured::whole(head);
        }
        if let Some(news) = &used.news {
            if used.told.is_none_or(|told| told.elapsed() >= COUNT_EVERY) {
                used.told = Some(Instant::now());
                let _ = news.send(News::Requests(used.counts.answered + used.counts.unanswered));
            }
        }
        used.origin.clone()
    }
}

/// A request without the value of the login it was sent with. The name stands there instead.
pub fn hide_login(request: &[u8], secret: &str, label: &str) -> Vec<u8> {
    let (secret, name) = (secret.as_bytes(), format!("[{label}]"));
    let mut out = Vec::with_capacity(request.len());
    let mut at = 0;
    while at < request.len() {
        if !secret.is_empty() && request[at..].starts_with(secret) {
            out.extend_from_slice(name.as_bytes());
            at += secret.len();
        } else {
            out.push(request[at]);
            at += 1;
        }
    }
    out
}

/// A door of the Gateway, for as long as something uses it.
pub struct Door {
    doors: Arc<Doors>,
    /// The start of the Gateway it was taken at.
    pub(super) gateway: u64,
    /// 0 when all doors were taken. Its traffic is checked all the same.
    pub slot: u8,
}

impl Door {
    /// Takes a free door. `None` when there is none.
    pub(super) fn take(
        doors: &Arc<Doors>,
        gateway: u64,
        origin: TrafficOrigin,
        secret: Option<Zeroizing<String>>,
        usage: SlotUse,
        news: Option<mpsc::UnboundedSender<News>>,
    ) -> Self {
        let slot = doors.take(origin, secret, usage, news).unwrap_or_else(|| {
            tracing::warn!("every door of the Gateway is in use");
            0
        });
        Self { doors: doors.clone(), gateway, slot }
    }

    pub fn counts(&self) -> Counts {
        locked(&self.doors.0).used.get(&self.slot).map(|used| used.counts).unwrap_or_default()
    }
}

impl Drop for Door {
    fn drop(&mut self) {
        if let Some(used) = locked(&self.doors.0).used.get_mut(&self.slot) {
            used.free = true;
            used.news = None;
            used.secret = None;
        }
    }
}

enum Ready {
    Scope(GatewayAddress),
    Slot(u8),
}

type Sending = Arc<Mutex<HashMap<u64, oneshot::Sender<Exchange>>>>;

/// A Gateway that runs as long as this does.
pub struct GatewayLink {
    /// Differs for every start, so what was checked with an earlier one no longer counts.
    pub number: u64,
    /// The start of the container it runs in.
    pub container: String,
    commands: Pipe,
    ready: mpsc::UnboundedReceiver<Ready>,
    sending: Sending,
    listening: JoinHandle<()>,
}

impl GatewayLink {
    pub fn new(
        number: u64,
        container: String,
        engagement_id: String,
        (stdin, mut stdout): ExecPipes,
        doors: Arc<Doors>,
        listener: Arc<Listener>,
    ) -> Self {
        let (is_ready, ready) = mpsc::unbounded_channel();
        let sending = Sending::default();
        let sent = sending.clone();
        let silence =
            Silence { engagement_id: engagement_id.clone(), listener: listener.clone() };
        let hear = move |event| match event {
            GatewayEvent::Ready { address } => {
                let _ = is_ready.send(Ready::Scope(address));
            }
            GatewayEvent::SlotReady { slot } => {
                let _ = is_ready.send(Ready::Slot(slot));
            }
            GatewayEvent::Seen { mut exchange } => listener.hear(Traffic {
                engagement_id: engagement_id.clone(),
                origin: doors.owner(&mut exchange),
                exchange,
            }),
            GatewayEvent::Sent { id, exchange } => {
                if let Some(wants) = locked(&sent).remove(&id) {
                    let _ = wants.send(exchange);
                }
            }
            GatewayEvent::Trouble { slot, trouble } => doors.tell(slot, News::Trouble(trouble)),
            GatewayEvent::Back { slot } => doors.tell(slot, News::Back),
            GatewayEvent::GaveUp { slot } => doors.tell(slot, News::GaveUp),
            GatewayEvent::Speed { per_second } => listener.hear_speed(&engagement_id, per_second),
        };
        let listening = tokio::spawn(async move {
            let _silence = silence;
            let mut frames = Frames::default();
            while let Some(Ok(chunk)) = stdout.next().await {
                match chunk {
                    LogOutput::StdOut { message } => frames.add(&message),
                    LogOutput::StdErr { message } => {
                        tracing::info!("gateway: {}", String::from_utf8_lossy(&message).trim());
                    }
                    _ => {}
                }
                loop {
                    match frames.next() {
                        Ok(Some((PTY_TAG_EVENT, body))) => match serde_json::from_slice(&body) {
                            Ok(event) => hear(event),
                            Err(err) => tracing::error!("unreadable Gateway event: {err}"),
                        },
                        Ok(Some(_)) => {}
                        Ok(None) => break,
                        Err(err) => {
                            tracing::error!("the Gateway makes no sense: {err}");
                            return;
                        }
                    }
                }
            }
        });
        Self {
            number,
            container,
            commands: Arc::new(tokio::sync::Mutex::new(stdin)),
            ready,
            sending,
            listening,
        }
    }

    pub fn is_running(&self) -> bool {
        !self.listening.is_finished()
    }

    async fn tell(&self, command: &GatewayCommand) -> Result<(), RuntimeError> {
        send_message(&self.commands, command).await.map_err(|err| {
            tracing::error!("the Gateway can't be reached: {err}");
            RuntimeError::Unsafe("The Gateway stopped, so nothing can run.".into())
        })
    }

    async fn answer<T>(&mut self, wanted: impl Fn(Ready) -> Option<T>) -> Result<T, RuntimeError> {
        let answer = async {
            loop {
                // Something else is the answer to a question nobody waited for.
                match self.ready.recv().await {
                    Some(ready) => {
                        if let Some(answer) = wanted(ready) {
                            return Some(answer);
                        }
                    }
                    None => return None,
                }
            }
        };
        tokio::time::timeout(PATIENCE, answer).await.ok().flatten().ok_or_else(|| {
            RuntimeError::Unsafe("The Gateway didn't answer, so nothing can run.".into())
        })
    }

    /// Returns once the scope is in force, with where the firewall has to send everything.
    pub async fn set_scope(&mut self, scope: &ScopePolicy) -> Result<GatewayAddress, RuntimeError> {
        self.tell(&GatewayCommand::Scope { scope: scope.clone() }).await?;
        self.answer(|ready| match ready {
            Ready::Scope(address) => Some(address),
            Ready::Slot(_) => None,
        })
        .await
    }

    /// Says what uses a slot now. By the time it returns, everything the slot did before was heard.
    pub async fn use_slot(&mut self, slot: u8, usage: SlotUse) -> Result<(), RuntimeError> {
        self.tell(&GatewayCommand::Slot { slot, usage }).await?;
        self.answer(|ready| matches!(ready, Ready::Slot(of) if of == slot).then_some(())).await
    }

    /// Tells a new Gateway who is there already.
    pub async fn introduce(&mut self, doors: &Doors) -> Result<(), RuntimeError> {
        for (slot, usage) in doors.in_use() {
            self.use_slot(slot, usage).await?;
        }
        Ok(())
    }

    pub async fn release(&self, slot: u8, dont_hold_again: bool) {
        let _ = self.tell(&GatewayCommand::Release { slot, dont_hold_again }).await;
    }

    /// Hands a request over. What came of it arrives through the receiver, unless that is dropped,
    /// which takes the request back.
    pub async fn send(&self, id: u64, request: ExactRequest) -> Result<Sent, RuntimeError> {
        let (wants, exchange) = oneshot::channel();
        locked(&self.sending).insert(id, wants);
        let sent = Sent {
            id,
            commands: self.commands.clone(),
            sending: self.sending.clone(),
            exchange,
        };
        self.tell(&GatewayCommand::Send { id, request }).await?;
        Ok(sent)
    }
}

/// Its pipes close with it, and the Gateway ends when they do.
impl Drop for GatewayLink {
    fn drop(&mut self) {
        self.listening.abort();
        // Whoever waits for an answer learns that none will come.
        locked(&self.sending).clear();
    }
}

/// A request on its way.
pub struct Sent {
    id: u64,
    commands: Pipe,
    sending: Sending,
    exchange: oneshot::Receiver<Exchange>,
}

impl Sent {
    /// `None` when the Gateway went away.
    pub async fn finish(mut self) -> Option<Exchange> {
        (&mut self.exchange).await.ok()
    }
}

impl Drop for Sent {
    fn drop(&mut self) {
        if locked(&self.sending).remove(&self.id).is_some() {
            let (commands, id) = (self.commands.clone(), self.id);
            tokio::spawn(async move {
                let _ = send_message(&commands, &GatewayCommand::Cancel { id }).await;
            });
        }
    }
}
