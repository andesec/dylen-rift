//! Keeps the web traffic of every engagement, sealed with a key of its own, and hands it out for
//! **HTTP**.
//!
//! One thread writes everything, in batches. Whatever can't be saved, because the key store said
//! no or the disk is full, stays in memory and is listed and read from there in the same way.

mod reading;

use std::collections::{HashMap, HashSet, VecDeque};
use std::fmt::Display;
use std::io::{Read, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};
use std::{fs, io, mem};

use core_domain::{
    BlockedBy, Captured, ExchangeOutcome, HttpComparison, HttpEvent, HttpKeeping, HttpMessage, HttpOutcome,
    HttpPage, HttpRow, KeepingState, Kept, Traffic, TrafficSource,
};
use core_security::{BaseSecretScrubber, EncryptedVault, SealingKey, VaultError};
use core_storage::{HttpFilter, NewHttpBody, NewHttpMessage, Storage, StoredBody};
use flate2::read::ZlibDecoder;
use flate2::write::ZlibEncoder;
use flate2::Compression;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use thiserror::Error;
use tokio::sync::oneshot;
use uuid::Uuid;
use zeroize::Zeroizing;

/// A batch is written when it has this many messages, or when the first one has waited this long.
const BATCH: usize = 200;
const BATCH_WAIT: Duration = Duration::from_millis(250);
/// The window hears about an engagement at most this often.
const EVENT_GAP: Duration = Duration::from_millis(250);

/// What may wait to be written. Beyond the first, new messages come without their bodies, beyond
/// the second not at all.
const WAITING_WITH_BODIES: usize = 64 * 1024 * 1024;
const WAITING: usize = 128 * 1024 * 1024;
/// What is kept in memory for each engagement while it can't be saved. The oldest go first.
const REMEMBERED: usize = 1_000;
const REMEMBERED_BYTES: usize = 64 * 1024 * 1024;
/// Counted for every message on top of what is in it.
const MESSAGE_BYTES: usize = 512;

/// Sealed bodies up to this size are in the database, larger ones in files.
const IN_DATABASE: usize = 64 * 1024;

/// So many error pages of a run that look alike are kept. Later ones lose their body.
const LOOK_ALIKES: u32 = 20;
/// Runs whose error pages are counted at the same time.
const COUNTED_RUNS: usize = 16;

#[derive(Debug, Error)]
pub enum WebError {
    #[error("This traffic is locked. Choose Unlock, and allow it in your computer's key store.")]
    Locked,
    #[error("This request isn't there anymore.")]
    Gone,
    #[error("{0}")]
    Failed(&'static str),
}

const CANT_LOAD: WebError = WebError::Failed("Could not load the traffic.");
const CANT_OPEN: WebError = WebError::Failed("Could not open this request.");
const CANT_CLEAR: WebError = WebError::Failed("Could not clear the traffic.");
const CANT_KEEP: WebError = WebError::Failed("Could not save the traffic.");

/// Puts the reason into the log and `problem` in its place.
fn because<E: Display>(problem: WebError) -> impl FnOnce(E) -> WebError {
    move |err| {
        tracing::error!("web traffic: {problem} {err}");
        problem
    }
}

pub struct WebTraffic(Arc<Shared>);

type Listener = Arc<dyn Fn(HttpEvent) + Send + Sync>;

struct Shared {
    storage: Arc<Storage>,
    vault: Arc<EncryptedVault>,
    folder: PathBuf,
    queue: Mutex<Queue>,
    wake: Condvar,
    engagements: Mutex<HashMap<String, Arc<Entry>>>,
    /// Held while asking for a key, so that two threads never make two. Knows whether the key store
    /// refused to take a first one.
    keys: Mutex<bool>,
    listener: Mutex<Option<Listener>>,
}

/// What waits for the writing thread.
#[derive(Default)]
struct Queue {
    waiting: VecDeque<Waiting>,
    bytes: usize,
    /// How many of them someone is waiting for.
    awaited: usize,
    /// Messages that found no room at all.
    missed: u64,
    news: HashMap<String, News>,
    closing: bool,
}

struct Waiting {
    traffic: Traffic,
    since: Instant,
    bytes: usize,
    reply: Option<oneshot::Sender<HttpRow>>,
}

/// When the window last heard about an engagement, and whether there is something new.
#[derive(Default)]
struct News {
    told: Option<Instant>,
    due: bool,
}

struct Entry {
    id: String,
    /// Held while something is written or removed, so these never mix. Always taken before `now`.
    writing: Mutex<()>,
    now: Mutex<Now>,
}

/// Only locked for a moment, never while waiting for the disk or the key store.
#[derive(Default)]
struct Now {
    key: Option<Arc<SealingKey>>,
    locked: bool,
    failing: bool,
    /// Deleted. Nothing is kept from then on.
    forgotten: bool,
    /// The last number given out, once it was read from the database.
    last_id: Option<i64>,
    /// Not saved, oldest first. Their numbers are higher than all that are saved.
    remembered: VecDeque<Arc<Message>>,
    look_alikes: LookAlikes,
}

struct Message {
    row: HttpRow,
    /// Path and query, and the reason, before known secrets were hidden. Hidden again when saving,
    /// because while the vault is locked nobody knows the secrets.
    target: String,
    reason: Option<String>,
    /// Of the answer's body, to find equal ones.
    fingerprint: Option<[u8; 32]>,
    content: Arc<Content>,
}

/// What is only ever saved sealed.
struct Content {
    url: String,
    remark: Option<String>,
    request_head: Vec<u8>,
    request_body: Captured,
    answer_head: Vec<u8>,
    answer_body: Captured,
}

/// `Content` as it is sealed. Bodies are apart, so that equal ones are stored once.
#[derive(Serialize, Deserialize)]
struct Details {
    url: String,
    remark: Option<String>,
    request_head: Captured,
    request_body: BodyNote,
    answer_head: Captured,
    answer_body: BodyNote,
}

#[derive(Serialize, Deserialize)]
struct BodyNote {
    /// `None` when there is none, or it wasn't kept.
    name: Option<String>,
    size: u64,
}

impl WebTraffic {
    pub fn new(storage: Arc<Storage>, vault: Arc<EncryptedVault>, data_dir: PathBuf) -> Arc<Self> {
        let shared = Arc::new(Shared {
            storage,
            vault,
            folder: data_dir.join("http"),
            queue: Mutex::default(),
            wake: Condvar::new(),
            engagements: Mutex::default(),
            keys: Mutex::new(false),
            listener: Mutex::default(),
        });
        let writer = shared.clone();
        std::thread::Builder::new()
            .name("http-traffic".into())
            .spawn(move || writer.work())
            .expect("a thread for writing traffic");
        Arc::new(Self(shared))
    }

    /// Calls `listener` when something about an engagement's traffic changed.
    pub fn on_change(&self, listener: impl Fn(HttpEvent) + Send + Sync + 'static) {
        *lock(&self.0.listener) = Some(Arc::new(listener));
    }

    /// Takes a message to be kept. Returns at once.
    pub fn record(&self, traffic: Traffic) {
        self.0.add(traffic, None);
    }

    /// Returns when the message is stored, or remembered if it can't be.
    pub async fn record_now(&self, traffic: Traffic) -> HttpRow {
        // Only needed should the writing thread break. It can't know the secrets to hide, so it
        // doesn't show the path.
        let fallback = row_of(&traffic, 0, "…".into(), None);
        let (reply, answer) = oneshot::channel();
        self.0.add(traffic, Some(reply));
        answer.await.unwrap_or(fallback)
    }

    /// For an engagement that is being deleted. Call it before its secrets are wiped from the
    /// vault: afterwards nothing makes a new key.
    pub fn forget(&self, engagement_id: &str) {
        let shared = &self.0;
        let entry = shared.entry(engagement_id);
        lock(&entry.now).forgotten = true;
        shared.drop_waiting(engagement_id, None);

        // Whatever is being written right now is over after this.
        let _writing = lock(&entry.writing);
        *lock(&entry.now) = Now { forgotten: true, ..Now::default() };
        if let Err(err) = shared.storage.clear_http_messages(engagement_id, None) {
            tracing::error!("could not remove the traffic of a deleted engagement: {err}");
        }
        let removed = shared.folder_of(engagement_id).and_then(fs::remove_dir_all);
        if let Err(err) = removed {
            if err.kind() != io::ErrorKind::NotFound {
                tracing::error!("could not remove the traffic files of an engagement: {err}");
            }
        }
    }

    /// Newest first.
    pub fn list(
        &self,
        engagement_id: &str,
        filter: &str,
        before_id: Option<i64>,
        limit: usize,
    ) -> Result<HttpPage, WebError> {
        let filter = HttpFilter::parse(filter);
        // Memory first: what is saved in the meantime is then left out below, not listed twice.
        let remembered = self.0.entry(engagement_id).remembered_rows();
        let first = remembered.first().map(|row| row.id);
        let total = remembered.len() as u64;
        let matching: Vec<HttpRow> =
            remembered.into_iter().rev().filter(|row| filter.matches(row)).collect();
        let count = matching.len() as u64;
        let mut rows: Vec<HttpRow> = matching
            .into_iter()
            .filter(|row| before_id.is_none_or(|before| row.id < before))
            .take(limit)
            .collect();
        let saved = self
            .0
            .storage
            .http_page(engagement_id, &filter, first, before_id, limit - rows.len())
            .map_err(because(CANT_LOAD))?;
        rows.extend(saved.rows);
        Ok(HttpPage {
            rows,
            matching: count + saved.matching,
            total: total + saved.total,
        })
    }

    pub fn read(&self, engagement_id: &str, id: i64) -> Result<HttpMessage, WebError> {
        let (row, content) = self.0.open(engagement_id, id)?;
        let answered = row.outcome == HttpOutcome::Answered
            || !content.answer_head.is_empty()
            || content.answer_body.size > 0;
        Ok(HttpMessage {
            row,
            url: content.url.clone(),
            remark: content.remark.clone(),
            request: reading::text_of(&content.request_head, &content.request_body),
            answer: answered
                .then(|| reading::text_of(&content.answer_head, &content.answer_body)),
        })
    }

    pub fn compare(
        &self,
        engagement_id: &str,
        left_id: i64,
        right_id: i64,
    ) -> Result<HttpComparison, WebError> {
        let (left, left_content) = self.0.open(engagement_id, left_id)?;
        let (right, right_content) = self.0.open(engagement_id, right_id)?;
        let compared = reading::compare(
            (&left_content.answer_head, &left_content.answer_body),
            (&right_content.answer_head, &right_content.answer_body),
        );
        Ok(HttpComparison {
            left,
            right,
            lines: compared.lines,
            same: compared.same,
            only_sizes: compared.only_sizes,
        })
    }

    /// Removes everything, or what belongs to one run.
    pub fn clear(&self, engagement_id: &str, run_id: Option<&str>) -> Result<(), WebError> {
        let shared = &self.0;
        let entry = shared.entry(engagement_id);
        shared.drop_waiting(engagement_id, run_id);
        let _writing = lock(&entry.writing);
        let files = shared
            .storage
            .clear_http_messages(engagement_id, run_id)
            .map_err(because(CANT_CLEAR))?;
        {
            let mut now = lock(&entry.now);
            now.remembered.retain(|message| !belongs_to(message.row.run_id.as_deref(), run_id));
            now.look_alikes.forget(run_id);
            now.failing &= !now.remembered.is_empty();
        }
        // The rows are gone, so a file that stays behind here is removed at the next start.
        if let Ok(folder) = shared.folder_of(engagement_id) {
            for file in files {
                if let Err(err) = fs::remove_file(folder.join(file)) {
                    tracing::warn!("could not remove a traffic file: {err}");
                }
            }
        }
        shared.changed(engagement_id);
        Ok(())
    }

    pub fn keeping(&self, engagement_id: &str) -> Result<HttpKeeping, WebError> {
        let entry = self.0.entry(engagement_id);
        let messages = self.0.count(&entry)?;
        let totals = self.0.storage.http_totals(engagement_id).map_err(because(CANT_LOAD))?;
        let now = lock(&entry.now);
        Ok(HttpKeeping {
            state: if now.failing {
                KeepingState::Failing
            } else if now.locked {
                KeepingState::Locked
            } else {
                KeepingState::On
            },
            bytes: totals.bytes,
            messages,
        })
    }

    /// Asks the key store again, because the user wants it, and saves what was only remembered.
    pub fn unlock(&self, engagement_id: &str) -> Result<HttpKeeping, WebError> {
        let shared = &self.0;
        let entry = shared.entry(engagement_id);
        shared.vault.ask_again();
        *lock(&shared.keys) = false;
        {
            let _writing = lock(&entry.writing);
            if !lock(&entry.now).forgotten {
                let key = shared.key(&entry, true);
                let scrubber = shared.scrubber(engagement_id);
                shared.settle(&entry, key, &scrubber);
            }
        }
        shared.changed(engagement_id);
        self.keeping(engagement_id)
    }
}

/// The thread writes what is still waiting, and ends.
impl Drop for WebTraffic {
    fn drop(&mut self) {
        lock(&self.0.queue).closing = true;
        self.0.wake.notify_all();
    }
}

impl Shared {
    fn entry(&self, engagement_id: &str) -> Arc<Entry> {
        lock(&self.engagements)
            .entry(engagement_id.to_string())
            .or_insert_with(|| {
                Arc::new(Entry {
                    id: engagement_id.to_string(),
                    writing: Mutex::default(),
                    now: Mutex::default(),
                })
            })
            .clone()
    }

    /// Never waits for more than another caller doing the same.
    fn add(&self, mut traffic: Traffic, reply: Option<oneshot::Sender<HttpRow>>) {
        let exchange = &mut traffic.exchange;
        let heads = MESSAGE_BYTES
            + exchange.request_head.bytes.len()
            + exchange.answer_head.bytes.len()
            + exchange.target.as_ref().map_or(0, String::len);
        let mut bytes =
            heads + exchange.request_body.bytes.len() + exchange.answer_body.bytes.len();
        let mut queue = lock(&self.queue);
        if reply.is_none() {
            if queue.bytes + heads > WAITING {
                queue.missed += 1;
                return;
            }
            if queue.bytes + bytes > WAITING_WITH_BODIES {
                exchange.request_body.bytes = Vec::new();
                exchange.answer_body.bytes = Vec::new();
                bytes = heads;
            }
        }
        queue.bytes += bytes;
        queue.awaited += usize::from(reply.is_some());
        let now = queue.awaited > 0 || queue.waiting.is_empty() || queue.waiting.len() + 1 >= BATCH;
        queue.waiting.push_back(Waiting { traffic, since: Instant::now(), bytes, reply });
        drop(queue);
        if now {
            self.wake.notify_one();
        }
    }

    /// Takes back what would otherwise appear after everything was cleared. What someone waits for
    /// stays, because that was sent just now.
    fn drop_waiting(&self, engagement_id: &str, run_id: Option<&str>) {
        let mut queue = lock(&self.queue);
        queue.waiting.retain(|waiting| {
            waiting.reply.is_some()
                || waiting.traffic.engagement_id != engagement_id
                || !belongs_to(waiting.traffic.origin.run_id.as_deref(), run_id)
        });
        queue.bytes = queue.waiting.iter().map(|waiting| waiting.bytes).sum();
    }

    fn changed(&self, engagement_id: &str) {
        lock(&self.queue).news.entry(engagement_id.to_string()).or_default().due = true;
        self.wake.notify_one();
    }

    /// The writing thread. Also tells the window, so that the last change is never left out.
    fn work(&self) {
        self.remove_strays();
        let mut queue = lock(&self.queue);
        loop {
            let now = Instant::now();
            let news = queue.news_to_tell(now);
            if !news.is_empty() {
                drop(queue);
                for engagement_id in news {
                    self.tell(&engagement_id);
                }
                queue = lock(&self.queue);
                continue;
            }
            let batch_at = queue.batch_at();
            if batch_at.is_some_and(|at| at <= now) {
                let (batch, missed) = queue.take_batch();
                drop(queue);
                if missed > 0 {
                    tracing::warn!("{missed} requests came too fast to be listed");
                }
                // Without this thread nothing would be kept anymore, and nobody would get a reply.
                let kept = catch_unwind(AssertUnwindSafe(|| self.keep(batch)));
                if kept.is_err() {
                    tracing::error!("a batch of web traffic was lost");
                }
                queue = lock(&self.queue);
                continue;
            }
            if queue.closing {
                return;
            }
            let next = [batch_at, queue.news_at()].into_iter().flatten().min();
            queue = match next {
                Some(at) => {
                    let (queue, _) = self
                        .wake
                        .wait_timeout(queue, at.saturating_duration_since(now))
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    queue
                }
                None => {
                    self.wake.wait(queue).unwrap_or_else(|poisoned| poisoned.into_inner())
                }
            };
        }
    }

    fn tell(&self, engagement_id: &str) {
        let Some(listener) = lock(&self.listener).clone() else {
            return;
        };
        let entry = self.entry(engagement_id);
        if lock(&entry.now).forgotten {
            return;
        }
        let state = self.last_id(&entry).and_then(|newest_id| Ok((newest_id, self.count(&entry)?)));
        if let Ok((newest_id, total)) = state {
            listener(HttpEvent { engagement_id: engagement_id.to_string(), newest_id, total });
        }
    }

    /// Saved and remembered.
    fn count(&self, entry: &Entry) -> Result<u64, WebError> {
        let (first, remembered) = {
            let now = lock(&entry.now);
            (now.remembered.front().map(|message| message.row.id), now.remembered.len() as u64)
        };
        let saved = match first {
            None => self.storage.http_totals(&entry.id).map(|totals| totals.messages),
            // Some of them may have been saved since.
            Some(_) => self
                .storage
                .http_page(&entry.id, &HttpFilter::default(), first, None, 0)
                .map(|page| page.total),
        };
        Ok(remembered + saved.map_err(because(CANT_LOAD))?)
    }

    fn last_id(&self, entry: &Entry) -> Result<i64, WebError> {
        if let Some(last_id) = lock(&entry.now).last_id {
            return Ok(last_id);
        }
        let last_id = self.storage.http_totals(&entry.id).map_err(because(CANT_LOAD))?.last_id;
        Ok(*lock(&entry.now).last_id.get_or_insert(last_id))
    }

    fn keep(&self, batch: Vec<Waiting>) {
        let mut by_engagement: Vec<(String, Vec<Waiting>)> = Vec::new();
        for waiting in batch {
            let id = &waiting.traffic.engagement_id;
            match by_engagement.iter_mut().find(|(known, _)| known == id) {
                Some((_, own)) => own.push(waiting),
                None => by_engagement.push((id.clone(), vec![waiting])),
            }
        }
        for (engagement_id, batch) in by_engagement {
            self.keep_for(&self.entry(&engagement_id), batch);
        }
    }

    fn keep_for(&self, entry: &Entry, batch: Vec<Waiting>) {
        let _writing = lock(&entry.writing);
        if lock(&entry.now).forgotten {
            // Whoever waits gets the fallback.
            return;
        }
        // The key first: the vault is open afterwards, and its secrets can be hidden.
        let key = self.key(entry, true);
        let scrubber = self.scrubber(&entry.id);
        let Ok(mut last_id) = self.last_id(entry) else {
            // Without the last number, new ones could be given out twice.
            lock(&entry.now).failing = true;
            return;
        };

        let mut look_alikes = mem::take(&mut lock(&entry.now).look_alikes);
        let mut messages = Vec::new();
        let mut replies = Vec::new();
        for waiting in batch {
            last_id += 1;
            let message = Message::new(waiting.traffic, last_id, &scrubber, &mut look_alikes);
            if let Some(reply) = waiting.reply {
                replies.push((reply, message.row.clone()));
            }
            messages.push(Arc::new(message));
        }
        {
            let mut now = lock(&entry.now);
            now.last_id = Some(last_id);
            now.look_alikes = look_alikes;
            now.remembered.extend(messages);
        }
        self.settle(entry, key, &scrubber);

        for (reply, row) in replies {
            // Whether an earlier answer was the same is known now.
            let row = self.row(entry, row.id).unwrap_or(row);
            let _ = reply.send(row);
        }
        self.changed(&entry.id);
    }

    /// Saves what is remembered. What can't be saved stays in memory, up to a limit.
    fn settle(
        &self,
        entry: &Entry,
        key: Result<Arc<SealingKey>, WebError>,
        scrubber: &BaseSecretScrubber,
    ) {
        let failed = match key {
            Ok(key) => !self.save_remembered(entry, &key, scrubber),
            Err(WebError::Locked) => false,
            Err(_) => true,
        };
        let mut now = lock(&entry.now);
        now.failing = failed;
        let Some(last_id) = now.last_id.filter(|_| !now.remembered.is_empty()) else {
            return;
        };
        let mut bytes: usize = now.remembered.iter().map(|message| message.bytes()).sum();
        while now.remembered.len() > REMEMBERED || bytes > REMEMBERED_BYTES {
            let Some(oldest) = now.remembered.pop_front() else {
                break;
            };
            bytes -= oldest.bytes();
        }
        drop(now);
        // Even if these are never saved, their numbers aren't used again.
        if let Err(err) = self.storage.use_http_ids(&entry.id, last_id) {
            tracing::debug!("could not note the last request number: {err}");
        }
    }

    /// Whether everything could be saved.
    fn save_remembered(
        &self,
        entry: &Entry,
        key: &SealingKey,
        scrubber: &BaseSecretScrubber,
    ) -> bool {
        loop {
            let batch: Vec<Arc<Message>> =
                lock(&entry.now).remembered.iter().take(BATCH).cloned().collect();
            if batch.is_empty() {
                return true;
            }
            if let Err(err) = self.save(entry, key, scrubber, &batch) {
                // Once, not with every batch that follows.
                if !lock(&entry.now).failing {
                    tracing::error!("web traffic can't be saved: {err}");
                }
                return false;
            }
            lock(&entry.now).remembered.drain(..batch.len());
        }
    }

    fn save(
        &self,
        entry: &Entry,
        key: &SealingKey,
        scrubber: &BaseSecretScrubber,
        batch: &[Arc<Message>],
    ) -> Result<(), SaveError> {
        let mut bodies = NewBodies {
            shared: self,
            engagement_id: &entry.id,
            key,
            folder: self.folder_of(&entry.id)?,
            new: Vec::new(),
        };
        let saved = bodies.save_with(scrubber, batch);
        if saved.is_err() {
            for body in &bodies.new {
                if matches!(body.content, StoredBody::InFile) {
                    let _ = fs::remove_file(bodies.folder.join(&body.name));
                }
            }
        }
        saved
    }

    /// The engagement's key. With `make`, a new one if there is none yet. After a refusal the user
    /// isn't asked again until they choose to.
    fn key(&self, entry: &Entry, make: bool) -> Result<Arc<SealingKey>, WebError> {
        let mut refused = lock(&self.keys);
        if let Some(key) = lock(&entry.now).key.clone() {
            return Ok(key);
        }
        let id = format!("http-traffic:{}", entry.id);
        let secret = match self.vault.get_secret(&id) {
            Err(VaultError::SecretNotFound(_)) if !make => return Err(CANT_OPEN),
            Err(VaultError::SecretNotFound(_)) => {
                // While nothing is saved in it, the vault has no key either, and making one asks
                // the key store. It doesn't remember a refusal of that itself.
                if *refused && self.vault.sealed_by().is_none() {
                    return Err(WebError::Locked);
                }
                let secret = Zeroizing::new(format!(
                    "{}{}",
                    Uuid::new_v4().simple(),
                    Uuid::new_v4().simple()
                ));
                let made = self.vault.set_secret(&id, Some(entry.id.clone()), secret.to_string());
                *refused = matches!(&made, Err(err) if !matches!(err, VaultError::Io(_)));
                made.map(|()| secret)
            }
            known => known,
        };
        let mut now = lock(&entry.now);
        match secret {
            Ok(_) if now.forgotten => Err(WebError::Gone),
            Ok(secret) => {
                let key = Arc::new(SealingKey::new(&secret));
                now.locked = false;
                now.key = Some(key.clone());
                Ok(key)
            }
            // The key store agreed, but the vault couldn't be written or read.
            Err(VaultError::Io(err)) => Err(because(CANT_KEEP)(err)),
            Err(err) => {
                if !now.locked {
                    tracing::warn!("web traffic stays in memory, its key is locked: {err}");
                }
                now.locked = true;
                Err(WebError::Locked)
            }
        }
    }

    fn scrubber(&self, engagement_id: &str) -> BaseSecretScrubber {
        let known =
            self.vault.list_secret_values_for_scrubber(Some(engagement_id)).unwrap_or_default();
        BaseSecretScrubber::new(&known)
    }

    fn row(&self, entry: &Entry, id: i64) -> Option<HttpRow> {
        let remembered = entry.remembered_rows().into_iter().find(|row| row.id == id);
        remembered.or_else(|| self.storage.http_row(&entry.id, id).ok().flatten())
    }

    fn open(&self, engagement_id: &str, id: i64) -> Result<(HttpRow, Arc<Content>), WebError> {
        let entry = self.entry(engagement_id);
        let remembered = lock(&entry.now)
            .remembered
            .iter()
            .find(|message| message.row.id == id)
            .map(|message| (message.row.clone(), message.content.clone()));
        if let Some((row, content)) = remembered {
            let row = entry.remembered_rows().into_iter().find(|row| row.id == id).unwrap_or(row);
            return Ok((row, content));
        }

        let row = self
            .storage
            .http_row(engagement_id, id)
            .map_err(because(CANT_OPEN))?
            .ok_or(WebError::Gone)?;
        let key = self.key(&entry, false)?;
        let sealed = self
            .storage
            .http_details(engagement_id, id)
            .map_err(because(CANT_OPEN))?
            .ok_or(WebError::Gone)?;
        let number = id.to_string();
        let details = key
            .open(&sealed, &[engagement_id, &number, "details"])
            .map_err(because(CANT_OPEN))?;
        let details = unpack(&details).map_err(because(CANT_OPEN))?;
        // Its own message could quote what it read.
        let details: Details = serde_json::from_slice(&details)
            .map_err(|_| because(CANT_OPEN)("what was sealed makes no sense"))?;
        let body = |note: BodyNote| self.open_body(engagement_id, &key, note);
        let content = Content {
            url: details.url,
            remark: details.remark,
            request_head: details.request_head.bytes,
            request_body: body(details.request_body)?,
            answer_head: details.answer_head.bytes,
            answer_body: body(details.answer_body)?,
        };
        Ok((row, Arc::new(content)))
    }

    fn open_body(
        &self,
        engagement_id: &str,
        key: &SealingKey,
        note: BodyNote,
    ) -> Result<Captured, WebError> {
        let Some(name) = note.name else {
            return Ok(Captured { bytes: Vec::new(), size: note.size });
        };
        let stored = self
            .storage
            .http_body(engagement_id, &name)
            .map_err(because(CANT_OPEN))?
            .ok_or(WebError::Gone)?;
        let sealed = match stored {
            StoredBody::Here(sealed) => sealed,
            StoredBody::InFile => self
                .folder_of(engagement_id)
                .and_then(|folder| fs::read(folder.join(&name)))
                .map_err(because(CANT_OPEN))?,
        };
        let packed =
            key.open(&sealed, &[engagement_id, &name, "body"]).map_err(because(CANT_OPEN))?;
        let bytes = unpack(&packed).map_err(because(CANT_OPEN))?;
        Ok(Captured { bytes, size: note.size })
    }

    /// Where the larger bodies of an engagement are. The id comes from the window, so it must not
    /// lead anywhere else.
    fn folder_of(&self, engagement_id: &str) -> io::Result<PathBuf> {
        let plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, '-' | '_');
        if engagement_id.is_empty() || !engagement_id.chars().all(plain) {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "not an engagement"));
        }
        Ok(self.folder.join(engagement_id))
    }

    /// Files are written before their rows. When Rift ended in between, the row never came.
    fn remove_strays(&self) {
        let Ok(folders) = fs::read_dir(&self.folder) else {
            return;
        };
        for folder in folders.flatten() {
            let Ok(files) = fs::read_dir(folder.path()) else {
                continue;
            };
            let used = match self.storage.http_files(&folder.file_name().to_string_lossy()) {
                Ok(used) => used,
                Err(err) => {
                    tracing::error!("could not look for leftover traffic files: {err}");
                    return;
                }
            };
            remove_unused(files, &used);
            if used.is_empty() {
                let _ = fs::remove_dir(folder.path());
            }
        }
    }
}

fn remove_unused(files: fs::ReadDir, used: &HashSet<String>) {
    for file in files.flatten() {
        if used.contains(&*file.file_name().to_string_lossy()) {
            continue;
        }
        if let Err(err) = fs::remove_file(file.path()) {
            tracing::warn!("could not remove a leftover traffic file: {err}");
        }
    }
}

impl Queue {
    /// When the next batch has to be written.
    fn batch_at(&self) -> Option<Instant> {
        let first = self.waiting.front()?.since;
        let at_once = self.closing || self.awaited > 0 || self.waiting.len() >= BATCH;
        Some(if at_once { first } else { first + BATCH_WAIT })
    }

    /// The next messages, and how many were missed since the last time.
    fn take_batch(&mut self) -> (Vec<Waiting>, u64) {
        let count = self.waiting.len().min(BATCH);
        let batch: Vec<Waiting> = self.waiting.drain(..count).collect();
        self.bytes -= batch.iter().map(|waiting| waiting.bytes).sum::<usize>();
        self.awaited -= batch.iter().filter(|waiting| waiting.reply.is_some()).count();
        (batch, mem::take(&mut self.missed))
    }

    fn news_to_tell(&mut self, now: Instant) -> Vec<String> {
        let mut tell = Vec::new();
        self.news.retain(|engagement_id, news| {
            let may = news.told.is_none_or(|told| told + EVENT_GAP <= now);
            if news.due && may {
                tell.push(engagement_id.clone());
                *news = News { told: Some(now), due: false };
                return true;
            }
            news.due || !may
        });
        tell
    }

    fn news_at(&self) -> Option<Instant> {
        let due = self.news.values().filter(|news| news.due);
        due.filter_map(|news| news.told).map(|told| told + EVENT_GAP).min()
    }
}

impl Entry {
    /// Oldest first.
    fn remembered_rows(&self) -> Vec<HttpRow> {
        let now = lock(&self.now);
        let mut first_with_it: HashMap<[u8; 32], i64> = HashMap::new();
        now.remembered
            .iter()
            .map(|message| {
                let mut row = message.row.clone();
                if let Some(fingerprint) = message.fingerprint {
                    let first = *first_with_it.entry(fingerprint).or_insert(row.id);
                    if first != row.id {
                        row.answer_kept = Kept::SameAs { id: first };
                    }
                }
                row
            })
            .collect()
    }
}

/// The error pages of a scan, counted by how they look.
#[derive(Default)]
struct LookAlikes(VecDeque<(String, HashMap<Look, (u32, i64)>)>);

#[derive(PartialEq, Eq, Hash)]
struct Look {
    status: u16,
    size: u64,
    length_and_words: (u64, u64),
}

impl LookAlikes {
    /// The first message that looks the same, if enough of them were kept already.
    fn seen(&mut self, run_id: &str, look: Look, id: i64) -> Option<i64> {
        if !self.0.iter().any(|(run, _)| run == run_id) {
            if self.0.len() == COUNTED_RUNS {
                self.0.pop_front();
            }
            self.0.push_back((run_id.to_string(), HashMap::new()));
        }
        let (_, looks) = self.0.iter_mut().find(|(run, _)| run == run_id)?;
        let (count, first) = looks.entry(look).or_insert((0, id));
        if *count >= LOOK_ALIKES {
            return Some(*first);
        }
        *count += 1;
        None
    }

    fn forget(&mut self, run_id: Option<&str>) {
        self.0.retain(|(run, _)| !belongs_to(Some(run.as_str()), run_id));
    }
}

impl Message {
    fn new(
        traffic: Traffic,
        id: i64,
        scrubber: &BaseSecretScrubber,
        look_alikes: &mut LookAlikes,
    ) -> Self {
        let target = traffic.exchange.target.clone().unwrap_or_default();
        let reason = match &traffic.exchange.outcome {
            ExchangeOutcome::Answered { .. } => None,
            ExchangeOutcome::Blocked { reason, .. } | ExchangeOutcome::NoAnswer { reason } => {
                Some(reason.clone())
            }
        };
        let note = reason.as_deref().map(|reason| scrubber.scrub(reason));
        let mut row = row_of(&traffic, id, hidden_path(scrubber, &target), note);

        let exchange = traffic.exchange;
        let request_head = exchange.request_head.bytes;
        let request_body = reading::without_chunks(&request_head, exchange.request_body);
        let answer_head = exchange.answer_head.bytes;
        let mut answer_body = reading::without_chunks(&answer_head, exchange.answer_body);
        row.size = answer_body.size;
        row.answer_kept = if answer_body.bytes.len() as u64 >= answer_body.size {
            Kept::Whole
        } else if answer_body.bytes.is_empty() {
            Kept::LeftOut
        } else {
            Kept::Shortened
        };

        // Only error pages of a scan. Two answers of equal size can belong to two customers.
        let is_scan = matches!(row.source, TrafficSource::You | TrafficSource::Agent);
        if let (Some(run_id), Some(status @ (404 | 410)), true, false) =
            (&row.run_id, row.status, is_scan, answer_body.bytes.is_empty())
        {
            let look = Look {
                status,
                size: answer_body.size,
                length_and_words: reading::length_and_words(&answer_head, &answer_body.bytes),
            };
            if let Some(first) = look_alikes.seen(run_id, look, id) {
                row.answer_kept = Kept::Like { id: first };
                answer_body.bytes = Vec::new();
            }
        }
        let has_whole_body = row.answer_kept == Kept::Whole && !answer_body.bytes.is_empty();
        let fingerprint: Option<[u8; 32]> =
            has_whole_body.then(|| Sha256::digest(&answer_body.bytes).into());
        let url = url_of(&row, &target);
        Self {
            row,
            target,
            reason,
            fingerprint,
            content: Arc::new(Content {
                url,
                remark: exchange.remark,
                request_head,
                request_body,
                answer_head,
                answer_body,
            }),
        }
    }

    fn bytes(&self) -> usize {
        let content = &self.content;
        MESSAGE_BYTES
            + content.url.len()
            + content.request_head.len()
            + content.request_body.bytes.len()
            + content.answer_head.len()
            + content.answer_body.bytes.len()
    }
}

/// `size` and `answer_kept` are only right once the body was looked at.
fn row_of(traffic: &Traffic, id: i64, path: String, note: Option<String>) -> HttpRow {
    let Traffic { origin, exchange, .. } = traffic;
    let (outcome, status) = match &exchange.outcome {
        ExchangeOutcome::Answered { status } => (HttpOutcome::Answered, *status),
        ExchangeOutcome::Blocked { by, .. } => match by {
            BlockedBy::Scope => (HttpOutcome::Blocked, None),
            BlockedBy::TestingHours => (HttpOutcome::OutsideHours, None),
            BlockedBy::Unreadable => (HttpOutcome::NotSent, None),
        },
        ExchangeOutcome::NoAnswer { .. } => (HttpOutcome::NoAnswer, None),
    };
    HttpRow {
        id,
        at: exchange.started_at,
        source: origin.source,
        run_id: origin.run_id.clone(),
        parent_id: origin.parent_id,
        login_label: origin.login_label.clone(),
        encrypted: exchange.encrypted,
        host: exchange.host.clone(),
        port: exchange.port,
        method: exchange.method.clone(),
        path,
        has_query: exchange.target.as_ref().is_some_and(|target| target.contains('?')),
        outcome,
        status,
        note,
        content_type: reading::header(&exchange.answer_head.bytes, "content-type"),
        size: exchange.answer_body.size,
        took_ms: exchange.took_ms,
        answer_kept: Kept::LeftOut,
    }
}

fn url_of(row: &HttpRow, target: &str) -> String {
    let host = if row.host.contains(':') && !row.host.starts_with('[') {
        format!("[{}]", row.host)
    } else {
        row.host.clone()
    };
    if row.method.is_none() {
        return format!("{host}:{}", row.port);
    }
    let (scheme, usual) = if row.encrypted { ("https", 443) } else { ("http", 80) };
    if row.port == usual {
        format!("{scheme}://{host}{target}")
    } else {
        format!("{scheme}://{host}:{}{target}", row.port)
    }
}

/// The path without the query and without known secrets.
fn hidden_path(scrubber: &BaseSecretScrubber, target: &str) -> String {
    let hidden = scrubber.scrub(target);
    let path = hidden.split('?').next().unwrap_or_default();
    // The scrubber knows one way to write a secret with %-codes. There are many.
    let plain = without_percent(path);
    let hidden_plain = scrubber.scrub(&plain);
    if hidden_plain == plain {
        path.to_string()
    } else {
        hidden_plain
    }
}

fn without_percent(path: &str) -> String {
    let bytes = path.as_bytes();
    let digit = |at: usize| bytes.get(at).and_then(|byte| char::from(*byte).to_digit(16));
    let mut plain = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        match (bytes[at], digit(at + 1), digit(at + 2)) {
            (b'%', Some(high), Some(low)) => {
                plain.push((high * 16 + low) as u8);
                at += 3;
            }
            (byte, _, _) => {
                plain.push(byte);
                at += 1;
            }
        }
    }
    String::from_utf8_lossy(&plain).into_owned()
}

/// `None` as the run means all of them.
fn belongs_to(run_id: Option<&str>, cleared: Option<&str>) -> bool {
    cleared.is_none() || run_id == cleared
}

#[derive(Debug, Error)]
enum SaveError {
    #[error("{0}")]
    Io(#[from] io::Error),
    #[error("{0}")]
    Storage(#[from] core_storage::StorageError),
    #[error("{0}")]
    Seal(#[from] core_security::SealError),
    #[error("{0}")]
    Json(#[from] serde_json::Error),
}

/// One batch on its way to the disk, with the bodies nobody had before.
struct NewBodies<'a> {
    shared: &'a Shared,
    engagement_id: &'a str,
    key: &'a SealingKey,
    folder: PathBuf,
    new: Vec<NewHttpBody>,
}

impl NewBodies<'_> {
    fn save_with(
        &mut self,
        scrubber: &BaseSecretScrubber,
        batch: &[Arc<Message>],
    ) -> Result<(), SaveError> {
        let mut messages = Vec::with_capacity(batch.len());
        for message in batch {
            let content = &message.content;
            let request_body = self.add(&content.request_body)?;
            let answer_body = self.add(&content.answer_body)?;
            let details = serde_json::to_vec(&Details {
                url: content.url.clone(),
                remark: content.remark.clone(),
                request_head: Captured::whole(content.request_head.clone()),
                request_body: BodyNote {
                    name: request_body.clone(),
                    size: content.request_body.size,
                },
                answer_head: Captured::whole(content.answer_head.clone()),
                answer_body: BodyNote {
                    name: answer_body.clone(),
                    size: content.answer_body.size,
                },
            })?;
            let number = message.row.id.to_string();
            let place = [self.engagement_id, number.as_str(), "details"];
            messages.push(NewHttpMessage {
                row: HttpRow {
                    path: hidden_path(scrubber, &message.target),
                    note: message.reason.as_deref().map(|reason| scrubber.scrub(reason)),
                    ..message.row.clone()
                },
                details: self.key.seal(&pack(&details)?, &place)?,
                request_body,
                answer_body,
            });
        }
        if self.new.iter().any(|body| matches!(body.content, StoredBody::InFile)) {
            sync_folder(&self.folder)?;
        }
        self.shared.storage.add_http_messages(self.engagement_id, &messages, &self.new)?;
        Ok(())
    }

    /// The name of a body, after writing it if it is new.
    fn add(&mut self, body: &Captured) -> Result<Option<String>, SaveError> {
        if body.bytes.is_empty() {
            return Ok(None);
        }
        // With its real size, so a shortened body never counts as a whole one.
        let name = self.key.name(&[body.size.to_le_bytes().as_slice(), body.bytes.as_slice()]);
        if self.new.iter().any(|new| new.name == name)
            || self.shared.storage.has_http_body(self.engagement_id, &name)?
        {
            return Ok(Some(name));
        }
        let sealed = self.key.seal(&pack(&body.bytes)?, &[self.engagement_id, &name, "body"])?;
        let bytes = sealed.len() as u64;
        let content = if sealed.len() <= IN_DATABASE {
            StoredBody::Here(sealed)
        } else {
            write_file(&self.folder, &name, &sealed)?;
            StoredBody::InFile
        };
        self.new.push(NewHttpBody { name: name.clone(), content, bytes });
        Ok(Some(name))
    }
}

/// Under its name only when it is complete and on the disk.
fn write_file(folder: &Path, name: &str, sealed: &[u8]) -> io::Result<()> {
    fs::create_dir_all(folder)?;
    let unfinished = folder.join(format!("{name}.tmp"));
    let mut options = fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let written = options.open(&unfinished).and_then(|mut file| {
        file.write_all(sealed)?;
        file.sync_all()
    });
    let written = written.and_then(|()| fs::rename(&unfinished, folder.join(name)));
    if written.is_err() {
        let _ = fs::remove_file(&unfinished);
    }
    written
}

/// Makes sure that new names survive a power cut too. Windows does this by itself.
fn sync_folder(folder: &Path) -> io::Result<()> {
    if cfg!(unix) {
        fs::File::open(folder)?.sync_all()?;
    }
    Ok(())
}

fn pack(plain: &[u8]) -> io::Result<Vec<u8>> {
    let mut packed = ZlibEncoder::new(Vec::new(), Compression::fast());
    packed.write_all(plain)?;
    packed.finish()
}

/// Only for what `pack` made, which the seal vouches for.
fn unpack(packed: &[u8]) -> io::Result<Vec<u8>> {
    let mut plain = Vec::new();
    ZlibDecoder::new(packed).read_to_end(&mut plain)?;
    Ok(plain)
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Utc;
    use core_domain::{
        AutonomyMode, ContainerIsolationMode, Engagement, EngagementPreset, Exchange, ScopePolicy,
        TrafficOrigin,
    };
    use core_security::{InMemoryMasterKeyProvider, MasterKeyProvider};
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

    struct Place {
        dir: PathBuf,
        storage: Arc<Storage>,
        vault: Arc<EncryptedVault>,
        engagement: String,
    }

    impl Place {
        fn new(keys: Box<dyn MasterKeyProvider>) -> Self {
            let dir = std::env::temp_dir().join(format!("rift-web-{}", Uuid::new_v4()));
            fs::create_dir_all(&dir).unwrap();
            let storage = Arc::new(Storage::open(&dir.join("rift.sqlite3")).unwrap());
            let vault = Arc::new(EncryptedVault::open(dir.join("vault.enc"), keys).unwrap());
            let (engagement, slug) = Engagement::generate_id_and_slug();
            let now = Utc::now();
            storage
                .create_engagement(&Engagement {
                    id: engagement.clone(),
                    slug,
                    name: "Shop".into(),
                    preset: EngagementPreset::WebAppApi,
                    focus_goals: String::new(),
                    container_mode: ContainerIsolationMode::Shared,
                    autonomy_mode: AutonomyMode::CoPilot,
                    scope: ScopePolicy::default(),
                    created_at: now,
                    updated_at: now,
                })
                .unwrap();
            Self { dir, storage, vault, engagement }
        }

        fn web(&self) -> Arc<WebTraffic> {
            WebTraffic::new(self.storage.clone(), self.vault.clone(), self.dir.clone())
        }

        fn traffic(&self, target: &str, status: u16, body: &[u8]) -> Traffic {
            Traffic {
                engagement_id: self.engagement.clone(),
                origin: TrafficOrigin {
                    source: TrafficSource::Agent,
                    run_id: Some("run-1".into()),
                    parent_id: None,
                    login_label: None,
                },
                exchange: Exchange {
                    slot: 1,
                    encrypted: true,
                    host: "shop.example".into(),
                    port: 443,
                    method: Some("GET".into()),
                    target: Some(target.into()),
                    outcome: ExchangeOutcome::Answered { status: Some(status) },
                    sent_bytes: 0,
                    received_bytes: 0,
                    started_at: Utc::now(),
                    took_ms: 12,
                    request_head: Captured::whole(
                        format!("GET {target} HTTP/1.1\r\nCookie: sid=cookie-value\r\n\r\n").into(),
                    ),
                    request_body: Captured::default(),
                    answer_head: Captured::whole(b"HTTP/1.1 200 OK\r\n\r\n".to_vec()),
                    answer_body: Captured::whole(body.to_vec()),
                    remark: None,
                },
            }
        }

        fn files(&self) -> PathBuf {
            self.dir.join("http").join(&self.engagement)
        }
    }

    impl Drop for Place {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.dir);
        }
    }

    fn everything_in(dir: &Path, found: &mut Vec<u8>) {
        for entry in fs::read_dir(dir).unwrap().flatten() {
            if entry.path().is_dir() {
                everything_in(&entry.path(), found);
            } else {
                found.extend(fs::read(entry.path()).unwrap());
            }
        }
    }

    #[tokio::test]
    async fn nothing_is_readable_on_disk_and_nothing_stays_when_forgotten() {
        let place = Place::new(Box::new(InMemoryMasterKeyProvider::random()));
        place
            .vault
            .set_secret("login", Some(place.engagement.clone()), "s3cret/token".into())
            .unwrap();
        let web = place.web();
        // Random, so that it is too large for the database even when packed.
        let mut large = String::from("customer-record ");
        for _ in 0..10_000 {
            large.push_str(&Uuid::new_v4().to_string());
        }
        let target = "/reset/s3cret%2ftoken/x?order=query-value";
        let row = web.record_now(place.traffic(target, 200, large.as_bytes())).await;
        assert!(row.has_query && !row.path.contains("token"));

        let opened = web.read(&place.engagement, row.id).unwrap();
        assert_eq!(opened.answer.unwrap().body, large);
        assert_eq!(opened.url, format!("https://shop.example{target}"));
        assert_eq!(fs::read_dir(place.files()).unwrap().count(), 1);

        let mut disk = Vec::new();
        everything_in(&place.dir, &mut disk);
        for secret in ["cookie-value", "query-value", "customer-record", "s3cret", "token/x"] {
            let found = disk.windows(secret.len()).any(|part| part == secret.as_bytes());
            assert!(!found, "{secret} is readable");
        }

        web.forget(&place.engagement);
        let late = web.record_now(place.traffic("/late", 200, large.as_bytes())).await;
        assert_eq!(late.id, 0);
        assert!(!place.files().exists());
        assert_eq!(web.list(&place.engagement, "", None, 10).unwrap().total, 0);
    }

    #[tokio::test]
    async fn only_error_pages_that_look_alike_are_thinned_out() {
        let place = Place::new(Box::new(InMemoryMasterKeyProvider::random()));
        let web = place.web();
        for customer in ["Ann", "Bob"] {
            let order = format!("order of {customer}");
            web.record(place.traffic("/api/orders", 200, order.as_bytes()));
        }
        for number in 10..30 {
            web.record(place.traffic("/x", 404, format!("no page {number}").as_bytes()));
        }
        let thinned = web.record_now(place.traffic("/x", 404, b"no page 30")).await;
        assert_eq!(thinned.answer_kept, Kept::Like { id: 3 });

        let body = |id| web.read(&place.engagement, id).unwrap().answer.unwrap().body;
        assert_eq!((body(1).as_str(), body(2).as_str()), ("order of Ann", "order of Bob"));
        assert_eq!(body(22), "no page 29");
        assert_eq!(body(23), "");
        // Forty more orders of the same size: not one is left out.
        for number in 10..50 {
            let order = format!("order number {number}");
            let row = web.record_now(place.traffic("/api/orders", 200, order.as_bytes())).await;
            assert_eq!(row.answer_kept, Kept::Whole);
        }
        let again = web.record_now(place.traffic("/", 200, b"order of Ann")).await;
        assert_eq!(again.answer_kept, Kept::SameAs { id: 1 });

        web.clear(&place.engagement, Some("run-1")).unwrap();
        let next = web.record_now(place.traffic("/", 200, b"order of Ann")).await;
        assert_eq!((next.id, next.answer_kept), (again.id + 1, Kept::Whole));
    }

    /// Says no until it is told otherwise, and counts how often it is asked.
    struct Refusing(Arc<AtomicBool>, Arc<AtomicUsize>);

    impl MasterKeyProvider for Refusing {
        fn load_master_key(
            &self,
            _salt: &[u8; 16],
        ) -> Result<Option<Zeroizing<[u8; 32]>>, VaultError> {
            self.1.fetch_add(1, Ordering::SeqCst);
            if self.0.load(Ordering::SeqCst) {
                Ok(Some(Zeroizing::new([7; 32])))
            } else {
                Err(VaultError::KeychainUnavailable("refused".into()))
            }
        }
        fn new_master_key(&self, salt: &[u8; 16]) -> Result<Zeroizing<[u8; 32]>, VaultError> {
            self.load_master_key(salt)?.ok_or(VaultError::Crypto)
        }
        fn backend_label(&self) -> &'static str {
            "Refusing"
        }
    }

    #[tokio::test]
    async fn locked_traffic_stays_in_memory_until_the_user_unlocks() {
        let allowed = Arc::new(AtomicBool::new(false));
        let asked = Arc::new(AtomicUsize::new(0));
        let place = Place::new(Box::new(Refusing(allowed.clone(), asked.clone())));
        let web = place.web();
        for number in 1..4 {
            let target = format!("/page/{number}");
            let row = web.record_now(place.traffic(&target, 200, b"the same page")).await;
            assert_eq!(row.id, number);
        }
        assert_eq!(asked.load(Ordering::SeqCst), 1);
        assert_eq!(web.keeping(&place.engagement).unwrap().state, KeepingState::Locked);
        assert_eq!(place.storage.http_totals(&place.engagement).unwrap().messages, 0);

        let check = |web: &WebTraffic| {
            let page = web.list(&place.engagement, "path:/page", Some(3), 10).unwrap();
            let ids: Vec<i64> = page.rows.iter().map(|row| row.id).collect();
            assert_eq!((ids, page.matching, page.total), (vec![2, 1], 3, 3));
            assert_eq!(page.rows[0].answer_kept, Kept::SameAs { id: 1 });
            let body = web.read(&place.engagement, 2).unwrap().answer.unwrap().body;
            assert_eq!(body, "the same page");
            assert!(web.compare(&place.engagement, 1, 2).unwrap().same);
        };
        check(&web);

        assert_eq!(web.unlock(&place.engagement).unwrap().state, KeepingState::Locked);
        allowed.store(true, Ordering::SeqCst);
        assert_eq!(web.unlock(&place.engagement).unwrap().state, KeepingState::On);
        check(&web);
        check(&place.web());
    }

    #[tokio::test]
    async fn files_without_a_row_are_removed_at_the_next_start() {
        let place = Place::new(Box::new(InMemoryMasterKeyProvider::random()));
        fs::create_dir_all(place.files()).unwrap();
        fs::write(place.files().join("stray"), b"left over").unwrap();
        let web = place.web();
        web.record_now(place.traffic("/", 200, b"small")).await;
        assert!(!place.files().exists());
    }
}
