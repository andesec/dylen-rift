//! Runs what the queue starts, and shows it in the Runs tabs. There is one for each run that goes on
//! at the same time, so that what they print isn't mixed.

use std::collections::{HashMap, VecDeque};
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard};

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use bollard::container::LogOutput;
use core_domain::{
    AgentRequest, AskedBy, Engagement, HttpRow, QueueItem, RunControl, RunEvent, RunJob, TrafficOrigin, TrafficSource,
    LOGIN_HEADER_VAR, MAX_RESULT_BYTES, PTY_TAG_EVENT, PTY_TAG_RAW, RUN_TAG_RESULT,
};
use core_orchestrator::{Hold, Job, LoginHeader, News, Ran, Runner, Signal};
use core_storage::Storage;
use futures_util::future::BoxFuture;
use futures_util::{FutureExt, StreamExt};
use serde::Serialize;
use tauri::ipc::{Channel, InvokeResponseBody};
use tokio::io::{AsyncWrite, AsyncWriteExt};
use tokio::sync::{mpsc, watch};
use zeroize::Zeroizing;

use crate::commands::send::send_for_agent;
use crate::ipc_stream::send_raw_bytes;
use crate::runtime::{LocalContainerBackend, RuntimeError};
use crate::web::WebTraffic;

/// How much of a Runs tab is kept, so it can be shown when the user opens it later.
const SCROLLBACK: usize = 1024 * 1024;
/// How much of one run is saved from each end. What a tool found is read from its result file.
const KEPT_OUTPUT: usize = 1024 * 1024;

pub type Pipe = Arc<tokio::sync::Mutex<Pin<Box<dyn AsyncWrite + Send>>>>;

/// Sends one length-prefixed message to a runner.
pub async fn send_message(pipe: &Pipe, message: &impl Serialize) -> Result<(), String> {
    let body = serde_json::to_vec(message).map_err(|e| format!("encode message: {e}"))?;
    let mut pipe = pipe.lock().await;
    let sent = async {
        pipe.write_all(&(body.len() as u32).to_be_bytes()).await?;
        pipe.write_all(&body).await?;
        pipe.flush().await
    };
    sent.await.map_err(|e| format!("the terminal isn't connected anymore: {e}"))
}

/// Splits a runner's output into its tagged frames.
#[derive(Default)]
pub struct Frames(Vec<u8>);

impl Frames {
    const LARGEST: usize = 16 * 1024 * 1024;

    pub fn add(&mut self, bytes: &[u8]) {
        self.0.extend_from_slice(bytes);
    }

    /// The next whole frame as its tag and content. An error means the stream makes no sense.
    pub fn next(&mut self) -> Result<Option<(u8, Vec<u8>)>, String> {
        let Some(len) = self.0.first_chunk::<4>() else {
            return Ok(None);
        };
        let len = u32::from_be_bytes(*len) as usize;
        if len == 0 || len > Self::LARGEST {
            return Err(format!("invalid frame size {len}"));
        }
        if self.0.len() < 4 + len {
            return Ok(None);
        }
        let frame: Vec<u8> = self.0.drain(..4 + len).skip(4).collect();
        Ok(Some((frame[0], frame[1..].to_vec())))
    }
}

/// One Runs tab.
struct Screen {
    shown: VecDeque<u8>,
    window: Option<(u32, Channel<InvokeResponseBody>)>,
    size: (u16, u16),
    /// The program running now.
    program: Option<Pipe>,
}

impl Default for Screen {
    fn default() -> Self {
        Self {
            shown: VecDeque::new(),
            window: None,
            size: (100, 30),
            program: None,
        }
    }
}

/// An engagement and which of its Runs tabs, counted from 0.
type Place = (String, u8);

fn place(engagement_id: &str, lane: u8) -> Place {
    (engagement_id.to_string(), lane)
}

#[derive(Default)]
pub struct RunScreens(Mutex<HashMap<Place, Screen>>);

impl RunScreens {
    fn all(&self) -> MutexGuard<'_, HashMap<Place, Screen>> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn show(&self, engagement_id: &str, lane: u8, bytes: Vec<u8>) {
        let mut all = self.all();
        let screen = all.entry(place(engagement_id, lane)).or_default();
        screen.shown.extend(&bytes);
        let over = screen.shown.len().saturating_sub(SCROLLBACK);
        screen.shown.drain(..over);
        if let Some((_, window)) = &screen.window {
            let _ = send_raw_bytes(window, bytes);
        }
    }

    /// Shows a Runs tab in the window, starting with what it missed.
    pub fn attach(
        &self,
        engagement_id: &str,
        lane: u8,
        view: u32,
        window: Channel<InvokeResponseBody>,
    ) {
        let mut all = self.all();
        let screen = all.entry(place(engagement_id, lane)).or_default();
        let missed: Vec<u8> = screen.shown.iter().copied().collect();
        if !missed.is_empty() {
            let _ = send_raw_bytes(&window, missed);
        }
        screen.window = Some((view, window));
    }

    /// `view` keeps a window that closes late from detaching the one that replaced it.
    pub fn detach(&self, engagement_id: &str, lane: u8, view: u32) {
        if let Some(screen) = self.all().get_mut(&place(engagement_id, lane)) {
            if screen.window.as_ref().is_some_and(|(shown, _)| *shown == view) {
                screen.window = None;
            }
        }
    }

    pub fn forget(&self, engagement_id: &str) {
        self.all().retain(|(of, _), _| of != engagement_id);
    }

    fn program(&self, engagement_id: &str, lane: u8) -> Option<Pipe> {
        self.all().get(&place(engagement_id, lane))?.program.clone()
    }

    fn set_program(&self, engagement_id: &str, lane: u8, program: Option<Pipe>) -> (u16, u16) {
        let mut all = self.all();
        let screen = all.entry(place(engagement_id, lane)).or_default();
        screen.program = program;
        screen.size
    }

    /// Types into the program that runs now.
    pub async fn input(&self, engagement_id: &str, lane: u8, data: &str) -> Result<(), String> {
        let Some(program) = self.program(engagement_id, lane) else {
            return Ok(());
        };
        let data_b64 = B64.encode(data.as_bytes());
        send_message(&program, &RunControl::Input { data_b64 }).await
    }

    pub async fn resize(
        &self,
        engagement_id: &str,
        lane: u8,
        cols: u16,
        rows: u16,
    ) -> Result<(), String> {
        self.all().entry(place(engagement_id, lane)).or_default().size = (cols, rows);
        match self.program(engagement_id, lane) {
            Some(program) => send_message(&program, &RunControl::Resize { cols, rows }).await,
            None => Ok(()),
        }
    }
}

/// The start and the end of what a run printed. The middle of a flood is left out.
#[derive(Default)]
struct Printed {
    start: Vec<u8>,
    end: VecDeque<u8>,
    left_out: bool,
}

impl Printed {
    fn add(&mut self, bytes: &[u8]) {
        let room = KEPT_OUTPUT.saturating_sub(self.start.len()).min(bytes.len());
        self.start.extend_from_slice(&bytes[..room]);
        self.end.extend(&bytes[room..]);
        let over = self.end.len().saturating_sub(KEPT_OUTPUT);
        self.end.drain(..over);
        self.left_out |= over > 0;
    }

    fn whole(self) -> Vec<u8> {
        let mut all = self.start;
        if self.left_out {
            all.extend_from_slice(b"\r\n[Rift left out the middle of a very long output.]\r\n");
        }
        all.extend(self.end);
        all
    }
}

pub struct ContainerRunner {
    pub runtime: Arc<LocalContainerBackend>,
    pub storage: Arc<Storage>,
    pub screens: Arc<RunScreens>,
    pub web: Arc<WebTraffic>,
}

impl ContainerRunner {
    pub fn socket(&self) -> Option<String> {
        self.storage
            .get_settings()
            .ok()
            .and_then(|settings| settings.container_socket_override)
    }

    async fn run_job(
        &self,
        engagement: &Engagement,
        item: &QueueItem,
        job: Job,
        signal: watch::Receiver<Signal>,
        news: mpsc::UnboundedSender<News>,
    ) -> Ran {
        let mut ran = Ran::default();
        let mut printed = Printed::default();
        let origin = TrafficOrigin {
            source: match item.asked_by {
                AskedBy::User => TrafficSource::You,
                AskedBy::Agent => TrafficSource::Agent,
            },
            run_id: Some(item.id.clone()),
            parent_id: None,
            login_label: item.login_label.clone(),
        };
        // `Authorization: Bearer …` or `Cookie: …`
        let secret = job.env.iter().find(|(name, _)| name == LOGIN_HEADER_VAR).map(|(_, header)| {
            let value = header.split_once(": ").map_or(header.as_str(), |(_, value)| value);
            Zeroizing::new(value.trim_start_matches("Bearer ").to_string())
        });
        let (socket, news_of_door) = (self.socket(), Some(news.clone()));
        let door = self
            .runtime
            .take_door(engagement, origin, secret, job.usage, news_of_door, socket.as_deref())
            .await;
        let ended = match door {
            Ok(door) => {
                let ended = self
                    .follow(engagement, item.lane, job, door.slot, signal, &mut ran, &mut printed)
                    .await;
                let (counts, was_there) = self.runtime.close_door(engagement, door).await;
                ran.answered = counts.answered;
                ran.unanswered = counts.unanswered;
                ran.unreadable = counts.unreadable;
                let _ = news.send(News::Requests(ran.answered + ran.unanswered));
                if ended.is_ok() && !was_there {
                    let reason = "The Gateway stopped while it ran, so its requests didn't get out.";
                    ran.broke_off = Some(reason.into());
                }
                ended
            }
            Err(err) => Err(err.to_string()),
        };
        if let Err(reason) = ended {
            tracing::warn!("a run broke off: {reason}");
            ran.broke_off = Some("The container stopped or lost its connection.".into());
        }
        self.screens.set_program(&engagement.id, item.lane, None);
        ran.output = printed.whole();
        ran
    }

    #[allow(clippy::too_many_arguments)]
    async fn follow(
        &self,
        engagement: &Engagement,
        lane: u8,
        job: Job,
        slot: u8,
        mut signal: watch::Receiver<Signal>,
        ran: &mut Ran,
        printed: &mut Printed,
    ) -> Result<(), String> {
        let (stdin, mut stdout) = self
            .runtime
            .open_run_exec_stream(engagement, self.socket().as_deref())
            .await
            .map_err(|err| err.to_string())?;
        let program: Pipe = Arc::new(tokio::sync::Mutex::new(stdin));
        let (cols, rows) = self.screens.set_program(&engagement.id, lane, Some(program.clone()));
        let job = RunJob {
            engagement_slug: engagement.slug.clone(),
            command: job.command,
            env: job.env,
            slot,
            cols,
            rows,
        };
        send_message(&program, &job).await?;

        let mut frames = Frames::default();
        let mut follows = true;
        loop {
            tokio::select! {
                changed = signal.changed(), if follows => {
                    if changed.is_err() {
                        follows = false;
                        continue;
                    }
                    let signal = *signal.borrow_and_update();
                    if matches!(signal, Signal::Run | Signal::RunAnyway) {
                        // First its requests, then the program that waits for them.
                        let anyway = signal == Signal::RunAnyway;
                        self.runtime.release_door(engagement, slot, anyway).await;
                    }
                    let message = match signal {
                        Signal::Run | Signal::RunAnyway => RunControl::Continue,
                        Signal::Hold => RunControl::Hold,
                        Signal::Stop => RunControl::Stop,
                    };
                    // It may be ending just now. If so, that is what comes next.
                    let _ = send_message(&program, &message).await;
                }
                chunk = stdout.next() => {
                    match chunk {
                        Some(Ok(LogOutput::StdOut { message })) => frames.add(&message),
                        Some(Ok(LogOutput::StdErr { message })) => {
                            tracing::debug!("runner: {}", String::from_utf8_lossy(&message).trim());
                        }
                        Some(Ok(_)) => {}
                        Some(Err(err)) => return Err(err.to_string()),
                        None => return Err("the runner went away".into()),
                    }
                    while let Some((tag, content)) = frames.next()? {
                        match tag {
                            PTY_TAG_RAW => {
                                printed.add(&content);
                                self.screens.show(&engagement.id, lane, content);
                            }
                            RUN_TAG_RESULT => {
                                if ran.results.len() + content.len() <= MAX_RESULT_BYTES {
                                    ran.results.extend(content);
                                }
                            }
                            PTY_TAG_EVENT => {
                                let event = serde_json::from_slice(&content)
                                    .map_err(|err| format!("unreadable run event: {err}"))?;
                                match event {
                                    RunEvent::Finished { exit_code, result_complete } => {
                                        ran.exit_code = exit_code;
                                        ran.results_complete = result_complete;
                                        return Ok(());
                                    }
                                    RunEvent::Error { message } => return Err(message),
                                }
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
    }
}

impl Runner for ContainerRunner {
    fn ready<'a>(&'a self, engagement: &'a Engagement) -> BoxFuture<'a, Result<(), Hold>> {
        async move {
            let socket = self.socket();
            match self.runtime.ensure_ready(engagement, socket.as_deref()).await {
                Ok(()) => Ok(()),
                Err(RuntimeError::NotRunning) => Err(Hold::ContainerOff),
                Err(RuntimeError::Unsafe(why)) => Err(Hold::Unsafe(why)),
                Err(err) => {
                    tracing::warn!("the container isn't ready: {err}");
                    Err(Hold::Unsafe("The container didn't answer.".into()))
                }
            }
        }
        .boxed()
    }

    fn run<'a>(
        &'a self,
        engagement: &'a Engagement,
        item: &'a QueueItem,
        job: Job,
        signal: watch::Receiver<Signal>,
        news: mpsc::UnboundedSender<News>,
    ) -> BoxFuture<'a, Ran> {
        async move {
            let command = job.command.replace('\n', "\r\n");
            let shown = format!("\x1b[1;36m$ {command}\x1b[0m\r\n");
            self.screens.show(&engagement.id, item.lane, shown.into_bytes());
            let ran = self.run_job(engagement, item, job, signal, news).await;
            let ending = match (&ran.broke_off, ran.exit_code) {
                (Some(reason), _) => reason.clone(),
                (None, Some(code)) => format!("exit code {code}"),
                (None, None) => "stopped".into(),
            };
            let shown = format!("\r\n\x1b[2m[{ending}]\x1b[0m\r\n\r\n");
            self.screens.show(&engagement.id, item.lane, shown.into_bytes());
            ran
        }
        .boxed()
    }

    fn send<'a>(
        &'a self,
        engagement: &'a Engagement,
        item: &'a QueueItem,
        request: &'a AgentRequest,
        login: Option<LoginHeader>,
    ) -> BoxFuture<'a, Result<HttpRow, String>> {
        send_for_agent(self, engagement, item, request, login).boxed()
    }
}
