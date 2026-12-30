use core_domain::{PermissionDecision, QueueState};
use core_orchestrator::QueueView;
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::State;

use crate::AppState;

#[tauri::command]
pub fn get_queue(state: State<'_, AppState>, engagement_id: String) -> Result<QueueView, String> {
    state.queue.view(&engagement_id).map_err(|err| {
        tracing::error!("get_queue error: {err}");
        "Could not load the queue.".to_string()
    })
}

/// Answers a request for approval. Nothing goes back to the window to be run: the queue runs it.
#[tauri::command]
pub fn answer_approval(
    state: State<'_, AppState>,
    item_id: String,
    decision: PermissionDecision,
    edited_command: Option<String>,
    message: Option<String>,
) -> Result<(), String> {
    state.queue.decide(&item_id, decision, edited_command, message)
}

#[tauri::command]
pub fn stop_queue_item(state: State<'_, AppState>, item_id: String) -> Result<(), String> {
    state.queue.stop(&item_id)
}

/// Starts something that waits beside what runs now.
#[tauri::command]
pub fn run_queue_item_alongside(state: State<'_, AppState>, item_id: String) -> Result<(), String> {
    state.queue.run_alongside(&item_id)
}

#[tauri::command]
pub fn move_queue_item_up(state: State<'_, AppState>, item_id: String) -> Result<(), String> {
    state.queue.move_up(&item_id)
}

#[tauri::command]
pub fn pause_queue(
    state: State<'_, AppState>,
    engagement_id: String,
    paused: bool,
) -> Result<(), String> {
    state.queue.pause_queue(&engagement_id, paused)
}

#[tauri::command]
pub fn pause_agent(
    state: State<'_, AppState>,
    engagement_id: String,
    paused: bool,
) -> Result<(), String> {
    state.queue.pause_agent(&engagement_id, paused)
}

/// Goes on with a run although its target didn't answer.
#[tauri::command]
pub fn resume_held_by_target(
    state: State<'_, AppState>,
    item_id: String,
    dont_hold_again: bool,
) -> Result<(), String> {
    state.queue.resume_held_by_target(&item_id, dont_hold_again)
}

#[tauri::command]
pub fn resume_held_run(state: State<'_, AppState>, engagement_id: String) {
    state.queue.resume_held(&engagement_id);
}

/// Shows one of the engagement's Runs tabs in the window, from the last runs on.
#[tauri::command]
pub fn attach_runs(
    state: State<'_, AppState>,
    engagement_id: String,
    lane: u8,
    view: u32,
    raw_channel: Channel<InvokeResponseBody>,
) {
    state.run_screens.attach(&engagement_id, lane, view, raw_channel);
}

#[tauri::command]
pub fn detach_runs(state: State<'_, AppState>, engagement_id: String, lane: u8, view: u32) {
    state.run_screens.detach(&engagement_id, lane, view);
}

#[tauri::command]
pub async fn send_run_input(
    state: State<'_, AppState>,
    engagement_id: String,
    lane: u8,
    data: String,
) -> Result<(), String> {
    state.run_screens.input(&engagement_id, lane, &data).await
}

#[tauri::command]
pub async fn resize_runs(
    state: State<'_, AppState>,
    engagement_id: String,
    lane: u8,
    cols: u16,
    rows: u16,
) -> Result<(), String> {
    state.run_screens.resize(&engagement_id, lane, cols, rows).await
}

/// Ctrl+C in a Runs tab: ends what runs there, and if the agent started it, pauses the agent too, so
/// it doesn't just go on with the next thing.
#[tauri::command]
pub fn interrupt_run(
    state: State<'_, AppState>,
    engagement_id: String,
    lane: u8,
) -> Result<(), String> {
    let view = state.queue.view(&engagement_id).map_err(|err| {
        tracing::error!("interrupt_run error: {err}");
        "Could not stop that run.".to_string()
    })?;
    let Some(item) = view
        .open
        .iter()
        .find(|item| {
            QueueState::ACTIVE.contains(&item.state) && item.request.is_none() && item.lane == lane
        })
    else {
        return Ok(());
    };
    if item.asked_by == core_domain::AskedBy::Agent {
        state.queue.pause_agent(&engagement_id, true)?;
    }
    state.queue.stop(&item.id)
}
