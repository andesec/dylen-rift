//! Runs one command in its own terminal, without a shell around it that could mix it up with what
//! the user types. Everything it started ends with it, and it ends when Rift goes away.

use core_domain::{
    RunControl, RunEvent, RunJob, MAX_RESULT_BYTES, PTY_TAG_EVENT, PTY_TAG_RAW, RESULT_FILE_VAR,
    RUN_TAG_RESULT,
};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use portable_pty::{native_pty_system, CommandBuilder, PtySize};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::{mpsc, oneshot};
use tokio::time::Instant;

use crate::gateway::{environment, group_of};
use crate::workspace::{ensure_engagement_workspace, validate_slug};

/// How long a program gets to react to each stronger way of asking it to end.
const GRACE: Duration = Duration::from_secs(5);
const FRAME: Duration = Duration::from_millis(16);
/// Output can still arrive after the program ended. It is waited for this long.
const DRAIN: Duration = Duration::from_millis(500);
const RESULT_CHUNK: usize = 1024 * 1024;

pub async fn run_command() -> std::io::Result<()> {
    let (messages, mut incoming) = mpsc::channel::<Vec<u8>>(64);
    tokio::spawn(read_frames(messages));
    let Some(first) = incoming.recv().await else {
        return Ok(());
    };
    let job: RunJob = serde_json::from_slice(&first).map_err(std::io::Error::other)?;
    let mut out = tokio::io::stdout();
    if let Err(err) = run(job, &mut incoming, &mut out).await {
        let event = RunEvent::Error {
            message: err.to_string(),
        };
        write_event(&mut out, &event).await?;
    }
    Ok(())
}

async fn run(
    job: RunJob,
    incoming: &mut mpsc::Receiver<Vec<u8>>,
    out: &mut tokio::io::Stdout,
) -> std::io::Result<()> {
    validate_slug(&job.engagement_slug).map_err(std::io::Error::other)?;
    let workspace = ensure_engagement_workspace(&job.engagement_slug)
        .map_err(|e| std::io::Error::other(e.to_string()))?;
    let result = ResultFile(PathBuf::from(format!(
        "{}/.tmp/result-{}",
        workspace.workspace_dir,
        std::process::id()
    )));

    let pair = native_pty_system()
        .openpty(size(job.cols, job.rows))
        .map_err(std::io::Error::other)?;
    let mut command = CommandBuilder::new("/usr/bin/setpriv");
    command.args([
        &format!("--reuid={}", workspace.uid),
        &format!("--regid={}", group_of(job.slot, workspace.uid)),
        "--clear-groups",
        "--no-new-privs",
        "--",
        "/bin/bash",
        "-c",
        &job.command,
    ]);
    command.cwd(&workspace.workspace_dir);
    command.env("HOME", &workspace.workspace_dir);
    command.env("USER", &workspace.username);
    command.env("TMPDIR", format!("{}/.tmp", workspace.workspace_dir));
    command.env("TERM", "xterm-256color");
    command.env(
        "PATH",
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    );
    command.env(RESULT_FILE_VAR, &result.0);
    for (name, value) in environment(&job.engagement_slug, job.slot) {
        command.env(name, value);
    }
    for (name, value) in &job.env {
        command.env(name, value);
    }

    let mut child = pair
        .slave
        .spawn_command(command)
        .map_err(std::io::Error::other)?;
    drop(pair.slave);
    // The terminal makes its program the leader of a new group, so the group has its number.
    let group = Group {
        leader: child.process_id().unwrap_or(0),
        uid: workspace.uid,
    };

    let mut reader = pair.master.try_clone_reader().map_err(std::io::Error::other)?;
    let mut writer = pair.master.take_writer().map_err(std::io::Error::other)?;
    let (output_tx, mut output) = mpsc::channel::<Vec<u8>>(256);
    std::thread::spawn(move || {
        let mut buf = [0u8; 16384];
        loop {
            match reader.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    if output_tx.blocking_send(buf[..n].to_vec()).is_err() {
                        break;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => break,
            }
        }
    });
    let (ended_tx, mut ended) = oneshot::channel();
    std::thread::spawn(move || {
        let _ = ended_tx.send(child.wait().ok());
    });

    let mut held_back: Vec<u8> = Vec::new();
    let mut tick = tokio::time::interval(FRAME);
    let mut stronger = STOP_SIGNALS.iter();
    let mut next_signal: Option<Instant> = None;
    let status = loop {
        tokio::select! {
            Some(bytes) = output.recv() => {
                held_back.extend_from_slice(&bytes);
                if held_back.len() >= 64 * 1024 {
                    write_frame(out, PTY_TAG_RAW, &held_back).await?;
                    held_back.clear();
                }
            }
            _ = tick.tick() => {
                if !held_back.is_empty() {
                    write_frame(out, PTY_TAG_RAW, &held_back).await?;
                    held_back.clear();
                }
            }
            message = incoming.recv() => {
                // The connection to Rift is gone, so nobody can see or stop this anymore.
                let Some(message) = message else {
                    group.signal("KILL");
                    return Ok(());
                };
                match serde_json::from_slice(&message) {
                    Ok(RunControl::Input { data_b64 }) => {
                        if let Ok(bytes) = B64.decode(data_b64) {
                            let _ = writer.write_all(&bytes).and_then(|()| writer.flush());
                        }
                    }
                    Ok(RunControl::Resize { cols, rows }) => {
                        let _ = pair.master.resize(size(cols, rows));
                    }
                    Ok(RunControl::Stop) => {
                        if next_signal.is_none() {
                            next_signal = Some(Instant::now());
                        }
                    }
                    Ok(RunControl::Hold) => group.signal("STOP"),
                    Ok(RunControl::Continue) => group.signal("CONT"),
                    Err(err) => tracing::warn!("unreadable run message: {err}"),
                }
            }
            _ = at(next_signal), if next_signal.is_some() => {
                if let Some(signal) = stronger.next() {
                    group.signal(signal);
                    // A frozen program only reacts once it runs again.
                    group.signal("CONT");
                }
                next_signal = Some(Instant::now() + GRACE);
            }
            status = &mut ended => break status.ok().flatten(),
        }
    };

    // Whatever it left running in the background goes too.
    group.signal("KILL");
    while let Ok(Some(bytes)) = tokio::time::timeout(DRAIN, output.recv()).await {
        held_back.extend_from_slice(&bytes);
    }
    if !held_back.is_empty() {
        write_frame(out, PTY_TAG_RAW, &held_back).await?;
    }
    let result_complete = send_result(&result.0, out).await?;
    let event = RunEvent::Finished {
        exit_code: status
            .filter(|status| status.signal().is_none())
            .map(|status| status.exit_code() as i32),
        result_complete,
    };
    write_event(out, &event).await
}

const STOP_SIGNALS: [&str; 3] = ["INT", "TERM", "KILL"];

/// Everything one run started.
struct Group {
    leader: u32,
    uid: u32,
}

impl Group {
    /// The container has no right to signal other users' processes, so a helper does it as the
    /// engagement's own user.
    fn signal(&self, name: &str) {
        if self.leader <= 1 {
            return;
        }
        let status = std::process::Command::new("/usr/bin/setpriv")
            .args([
                &format!("--reuid={}", self.uid),
                &format!("--regid={}", self.uid),
                "--clear-groups",
                "--",
                "/bin/bash",
                "-c",
                &format!("kill -s {name} -- -{}", self.leader),
            ])
            .stderr(std::process::Stdio::null())
            .status();
        if let Err(err) = status {
            tracing::error!("could not signal a run: {err}");
        }
    }
}

/// Removed however the run ends.
struct ResultFile(PathBuf);

impl Drop for ResultFile {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

/// Sends what the tool wrote for Rift. Returns whether that was all of it.
async fn send_result(path: &Path, out: &mut tokio::io::Stdout) -> std::io::Result<bool> {
    // The program could have put a link to someone else's file here.
    let ours = std::fs::symlink_metadata(path).is_ok_and(|meta| meta.is_file());
    if !ours {
        return Ok(true);
    }
    let mut file = tokio::fs::File::open(path).await?;
    let mut buf = vec![0u8; RESULT_CHUNK];
    let mut sent = 0;
    loop {
        let n = file.read(&mut buf).await?;
        if n == 0 {
            return Ok(true);
        }
        if sent + n > MAX_RESULT_BYTES {
            return Ok(false);
        }
        write_frame(out, RUN_TAG_RESULT, &buf[..n]).await?;
        sent += n;
    }
}

fn size(cols: u16, rows: u16) -> PtySize {
    PtySize {
        cols: cols.max(20),
        rows: rows.max(5),
        pixel_width: 0,
        pixel_height: 0,
    }
}

async fn at(when: Option<Instant>) {
    if let Some(when) = when {
        tokio::time::sleep_until(when).await;
    }
}

/// Reads length-prefixed messages until the connection ends.
async fn read_frames(messages: mpsc::Sender<Vec<u8>>) {
    let mut stdin = tokio::io::stdin();
    loop {
        let mut len = [0u8; 4];
        if stdin.read_exact(&mut len).await.is_err() {
            return;
        }
        let len = u32::from_be_bytes(len) as usize;
        if len == 0 || len > core_domain::MAX_RPC_FRAME_BYTES {
            return;
        }
        let mut body = vec![0u8; len];
        if stdin.read_exact(&mut body).await.is_err() || messages.send(body).await.is_err() {
            return;
        }
    }
}

async fn write_event(out: &mut tokio::io::Stdout, event: &RunEvent) -> std::io::Result<()> {
    let json = serde_json::to_vec(event).map_err(std::io::Error::other)?;
    write_frame(out, PTY_TAG_EVENT, &json).await
}

pub(crate) async fn write_frame(
    out: &mut tokio::io::Stdout,
    tag: u8,
    payload: &[u8],
) -> std::io::Result<()> {
    out.write_all(&((1 + payload.len()) as u32).to_be_bytes()).await?;
    out.write_all(&[tag]).await?;
    out.write_all(payload).await?;
    out.flush().await
}
