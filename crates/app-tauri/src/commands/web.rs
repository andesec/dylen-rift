use std::sync::Arc;

use core_domain::{HttpComparison, HttpKeeping, HttpMessage, HttpPage};
use core_orchestrator::SavedTraffic;
use futures_util::future::BoxFuture;
use futures_util::FutureExt;
use tauri::State;

use crate::web::{WebError, WebTraffic};
use crate::AppState;

/// Unpacking, comparing and the key store's own prompt can all take a while.
async fn aside<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, WebError> + Send + 'static,
) -> Result<T, String> {
    match tauri::async_runtime::spawn_blocking(work).await {
        Ok(done) => done.map_err(|err| err.to_string()),
        Err(_) => {
            // Without the reason: it can quote what was being read.
            tracing::error!("work on web traffic broke off");
            Err("Something went wrong with this traffic. Try again.".into())
        }
    }
}

/// The saved traffic for the agent.
#[derive(Clone)]
pub struct SavedWeb(pub Arc<WebTraffic>);

impl SavedTraffic for SavedWeb {
    fn list<'a>(
        &'a self,
        engagement_id: &'a str,
        filter: &'a str,
        before: Option<i64>,
        limit: usize,
    ) -> BoxFuture<'a, Result<HttpPage, String>> {
        let (web, id, filter) = (self.0.clone(), engagement_id.to_string(), filter.to_string());
        aside(move || web.list(&id, &filter, before, limit)).boxed()
    }

    fn read<'a>(
        &'a self,
        engagement_id: &'a str,
        id: i64,
    ) -> BoxFuture<'a, Result<HttpMessage, String>> {
        let (web, engagement_id) = (self.0.clone(), engagement_id.to_string());
        aside(move || web.read(&engagement_id, id)).boxed()
    }
}

#[tauri::command]
pub async fn list_http_messages(
    state: State<'_, AppState>,
    engagement_id: String,
    filter: String,
    before_id: Option<i64>,
    limit: u32,
) -> Result<HttpPage, String> {
    let web = state.web.clone();
    aside(move || web.list(&engagement_id, &filter, before_id, limit as usize)).await
}

#[tauri::command]
pub async fn read_http_message(
    state: State<'_, AppState>,
    engagement_id: String,
    id: i64,
) -> Result<HttpMessage, String> {
    let web = state.web.clone();
    aside(move || web.read(&engagement_id, id)).await
}

#[tauri::command]
pub async fn compare_http_messages(
    state: State<'_, AppState>,
    engagement_id: String,
    left_id: i64,
    right_id: i64,
) -> Result<HttpComparison, String> {
    let web = state.web.clone();
    aside(move || web.compare(&engagement_id, left_id, right_id)).await
}

#[tauri::command]
pub async fn clear_http_messages(
    state: State<'_, AppState>,
    engagement_id: String,
    run_id: Option<String>,
) -> Result<(), String> {
    let web = state.web.clone();
    aside(move || web.clear(&engagement_id, run_id.as_deref())).await
}

#[tauri::command]
pub async fn get_http_keeping(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<HttpKeeping, String> {
    let web = state.web.clone();
    aside(move || web.keeping(&engagement_id)).await
}

/// Asks the computer's key store again, after the user turned it down.
#[tauri::command]
pub async fn unlock_http_messages(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<HttpKeeping, String> {
    let web = state.web.clone();
    aside(move || web.unlock(&engagement_id)).await
}
