//! Runs what the queue starts, and shows it in the Runs tab.

use std::collections::{HashMap, VecDeque};
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard};

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use bollard::container::LogOutput;
use core_domain::{
    Engagement, QueueItem, RunControl, RunEvent, RunJob, MAX_RESULT_BYTES, PTY_TAG_EVENT,
    PTY_TAG_RAW, RUN_TAG_RESULT,
};
use core_orchestrator::{Hold, Job, Ran, Runner, Signal};
use core_storage::Storage;
use futures_util::future::BoxFuture;
use futures_util::{FutureExt, StreamExt};
use serde::Serialize;
use tauri::ipc::{Channel, InvokeResponseBody};
use tokio::io::{AsyncWrite, AsyncWriteExt};
use tokio::sync::watch;

use crate::ipc_stream::send_raw_bytes;
use crate::runtime::{LocalContainerBackend, RuntimeError};

/// How much of the Runs tab is kept, so it can be shown when the user opens it later.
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

/// The Runs tab of one engagement.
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

#[derive(Default)]
pub struct RunScreens(Mutex<HashMap<String, Screen>>);

impl RunScreens {
    fn all(&self) -> MutexGuard<'_, HashMap<String, Screen>> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn show(&self, engagement_id: &str, bytes: Vec<u8>) {
        let mut all = self.all();
        let screen = all.entry(engagement_id.to_string()).or_default();
        screen.shown.extend(&bytes);
        let over = screen.shown.len().saturating_sub(SCROLLBACK);
        screen.shown.drain(..over);
        if let Some((_, window)) = &screen.window {
            let _ = send_raw_bytes(window, bytes);
        }
    }

    /// Shows this engagement's runs in the window, starting with what it missed.
    pub fn attach(&self, engagement_id: &str, view: u32, window: Channel<InvokeResponseBody>) {
        let mut all = self.all();
        let screen = all.entry(engagement_id.to_string()).or_default();
        let missed: Vec<u8> = screen.shown.iter().copied().collect();
        if !missed.is_empty() {
            let _ = send_raw_bytes(&window, missed);
        }
        screen.window = Some((view, window));
    }

    /// `view` keeps a window that closes late from detaching the one that replaced it.
    pub fn detach(&self, engagement_id: &str, view: u32) {
        if let Some(screen) = self.all().get_mut(engagement_id) {
            if screen.window.as_ref().is_some_and(|(shown, _)| *shown == view) {
                screen.window = None;
            }
        }
    }

    pub fn forget(&self, engagement_id: &str) {
        self.all().remove(engagement_id);
    }

    fn program(&self, engagement_id: &str) -> Option<Pipe> {
        self.all().get(engagement_id)?.program.clone()
    }

    fn set_program(&self, engagement_id: &str, program: Option<Pipe>) -> (u16, u16) {
        let mut all = self.all();
        let screen = all.entry(engagement_id.to_string()).or_default();
        screen.program = program;
        screen.size
    }

    /// Types into the program that runs now.
    pub async fn input(&self, engagement_id: &str, data: &str) -> Result<(), String> {
        let Some(program) = self.program(engagement_id) else {
            return Ok(());
        };
        let data_b64 = B64.encode(data.as_bytes());
        send_message(&program, &RunControl::Input { data_b64 }).await
    }

    pub async fn resize(&self, engagement_id: &str, cols: u16, rows: u16) -> Result<(), String> {
        self.all().entry(engagement_id.to_string()).or_default().size = (cols, rows);
        match self.program(engagement_id) {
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
}

impl ContainerRunner {
    fn socket(&self) -> Option<String> {
        self.storage
            .get_settings()
            .ok()
            .and_then(|settings| settings.container_socket_override)
    }

    async fn run_job(
        &self,
        engagement: &Engagement,
        job: Job,
        signal: watch::Receiver<Signal>,
    ) -> Ran {
        let mut ran = Ran::default();
        let mut printed = Printed::default();
        if let Err(reason) = self.follow(engagement, job, signal, &mut ran, &mut printed).await {
            tracing::warn!("a run broke off: {reason}");
            ran.broke_off = Some("The container stopped or lost its connection.".into());
        }
        self.screens.set_program(&engagement.id, None);
        ran.output = printed.whole();
        ran
    }

    async fn follow(
        &self,
        engagement: &Engagement,
        job: Job,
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
        let (cols, rows) = self.screens.set_program(&engagement.id, Some(program.clone()));
        let job = RunJob {
            engagement_slug: engagement.slug.clone(),
            command: job.command,
            env: job.env,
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
                    let message = match *signal.borrow_and_update() {
                        Signal::Run => RunControl::Continue,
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
                                self.screens.show(&engagement.id, content);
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
        _item: &'a QueueItem,
        job: Job,
        signal: watch::Receiver<Signal>,
    ) -> BoxFuture<'a, Ran> {
        async move {
            let command = job.command.replace('\n', "\r\n");
            self.screens
                .show(&engagement.id, format!("\x1b[1;36m$ {command}\x1b[0m\r\n").into_bytes());
            let ran = self.run_job(engagement, job, signal).await;
            let ending = match (&ran.broke_off, ran.exit_code) {
                (Some(reason), _) => reason.clone(),
                (None, Some(code)) => format!("exit code {code}"),
                (None, None) => "stopped".into(),
            };
            self.screens
                .show(&engagement.id, format!("\r\n\x1b[2m[{ending}]\x1b[0m\r\n\r\n").into_bytes());
            ran
        }
        .boxed()
    }
}
