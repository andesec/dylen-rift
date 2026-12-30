pub mod alerts;
pub mod commands;
pub mod ipc_stream;
pub mod runs;
pub mod runtime;
pub mod web;

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use chrono::Utc;
use core_ai::{HttpClients, RetryPolicy};
use core_domain::{AuditEntry, AuditOutcome};
use core_orchestrator::{ChatEngine, Queue};
use core_security::{
    BaseSecretScrubber, EncryptedVault, MasterKeyProvider, OsKeychainProvider,
};
use core_skills::SkillRegistry;
use core_storage::Storage;
use tauri::{Emitter, Manager};
use uuid::Uuid;

use crate::commands::chat::{ChatRuns, ContainerFiles};
use crate::commands::send::Sending;
use crate::commands::web::SavedWeb;
use crate::commands::terminal::PtyManager;
use crate::alerts::Alerts;
use crate::runs::{ContainerRunner, RunScreens};
use crate::runtime::LocalContainerBackend;
use crate::web::WebTraffic;

pub struct AppState {
    pub data_dir: PathBuf,
    pub storage: Arc<Storage>,
    pub vault: Arc<EncryptedVault>,
    pub http: HttpClients,
    pub chat: Arc<ChatEngine>,
    pub chat_runs: Arc<ChatRuns>,
    pub queue: Arc<Queue>,
    pub run_screens: Arc<RunScreens>,
    pub alerts: Alerts,
    pub runtime: Arc<LocalContainerBackend>,
    pub skills: Arc<SkillRegistry>,
    pub pty_manager: Arc<PtyManager>,
    pub web: Arc<WebTraffic>,
    pub sending: Sending,
}

impl AppState {
    pub fn init() -> Result<Self, String> {
        let data_dir = app_data_dir();
        std::fs::create_dir_all(&data_dir)
            .map_err(|e| format!("could not initialize app data directory: {e}"))?;

        let db_path = data_dir.join("dylen-rift.sqlite3");
        let storage = Arc::new(
            Storage::open(&db_path).map_err(|e| format!("could not open local database: {e}"))?,
        );

        let vault_path = data_dir.join("vault.enc");
        let vault = Arc::new(
            EncryptedVault::open_with_fallbacks(vault_path, key_providers(&data_dir))
                .map_err(|e| format!("could not open the saved logins: {e}"))?,
        );

        let repo_root = resolve_repo_root();
        let runtime = Arc::new(LocalContainerBackend::new(repo_root.clone()));
        let skills = Arc::new(
            SkillRegistry::load_from_dir(&repo_root.join("skills")).unwrap_or_else(|err| {
                tracing::warn!("could not load skills registry: {err}");
                SkillRegistry::load_from_dir(std::path::Path::new("/nonexistent"))
                    .expect("empty registry")
            }),
        );

        // Nothing can be running yet, so whatever is still open was cut off when Rift last closed.
        if let Err(err) = storage
            .close_open_ai_calls()
            .and_then(|_| storage.close_open_chat_turns())
        {
            tracing::error!("could not close answers left open: {err}");
        }

        let web = WebTraffic::new(storage.clone(), vault.clone(), data_dir.clone());
        let recorder = web.clone();
        runtime.on_traffic(move |traffic| recorder.record(traffic));

        let http =
            HttpClients::new().map_err(|e| format!("could not prepare network access: {e}"))?;
        let run_screens = Arc::new(RunScreens::default());
        let runner = ContainerRunner {
            runtime: runtime.clone(),
            storage: storage.clone(),
            screens: run_screens.clone(),
            web: web.clone(),
        };
        let queue = Queue::new(
            storage.clone(),
            vault.clone(),
            skills.clone(),
            Arc::new(runner),
            Box::new(Utc::now),
            tauri::async_runtime::handle().inner().clone(),
        );
        if let Err(err) = queue.recover() {
            tracing::error!("could not close runs left open: {err}");
        }
        let chat = Arc::new(ChatEngine {
            storage: storage.clone(),
            vault: vault.clone(),
            clients: http.clone(),
            files: Arc::new(ContainerFiles {
                runtime: runtime.clone(),
                storage: storage.clone(),
            }),
            traffic: Arc::new(SavedWeb(web.clone())),
            policy: RetryPolicy::default(),
            queue: queue.clone(),
            offered: Mutex::default(),
        });

        Ok(Self {
            data_dir,
            storage,
            vault,
            http,
            chat,
            chat_runs: Arc::new(ChatRuns::default()),
            queue,
            run_screens,
            alerts: Alerts::default(),
            runtime,
            skills,
            pty_manager: Arc::new(PtyManager::new()),
            web,
            sending: Sending::default(),
        })
    }

    pub fn scrub_text(&self, engagement_id: &str, text: &str) -> String {
        let known = self
            .vault
            .list_secret_values_for_scrubber(Some(engagement_id))
            .unwrap_or_default();
        BaseSecretScrubber::new(&known).scrub(text)
    }

    pub fn record_scrubbed_audit(
        &self,
        engagement_id: &str,
        outcome: AuditOutcome,
        tool_id: Option<String>,
        target: Option<String>,
        detail: &str,
    ) {
        let clean_detail = self.scrub_text(engagement_id, detail);
        let clean_target = target.map(|t| self.scrub_text(engagement_id, &t));
        let entry = AuditEntry {
            id: Uuid::new_v4().to_string(),
            engagement_id: engagement_id.to_string(),
            outcome,
            tool_id,
            target: clean_target,
            detail: clean_detail,
            created_at: Utc::now(),
        };
        if let Err(err) = self.storage.append_audit_entry(&entry) {
            tracing::error!("failed writing audit entry: {err}");
        }
    }

    pub fn sync_dmabuf_marker(&self, disabled: bool) {
        let marker = self.data_dir.join("disable_webkit_dmabuf");
        if disabled {
            let _ = std::fs::write(marker, b"1");
        } else {
            let _ = std::fs::remove_file(marker);
        }
    }
}

/// macOS and Windows always have a system key store, so a refusal there is an answer, not a
/// reason to use something weaker. Linux may have none, so it can fall back.
#[cfg(not(target_os = "linux"))]
fn key_providers(_data_dir: &std::path::Path) -> Vec<Box<dyn MasterKeyProvider>> {
    vec![Box::new(OsKeychainProvider)]
}

#[cfg(target_os = "linux")]
fn key_providers(data_dir: &std::path::Path) -> Vec<Box<dyn MasterKeyProvider>> {
    let mut providers: Vec<Box<dyn MasterKeyProvider>> = vec![Box::new(OsKeychainProvider)];
    if let Ok(pass) = std::env::var("DYLEN_RIFT_VAULT_PASSPHRASE") {
        if !pass.is_empty() {
            providers.push(Box::new(core_security::Argon2PassphraseProvider::new(pass)));
        }
    }
    providers.push(Box::new(core_security::FileFallbackKeyProvider::new(
        data_dir.join(".vault_fallback.key"),
    )));
    providers
}

pub fn app_data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("app.dylen.rift")
}

fn resolve_repo_root() -> PathBuf {
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("containers/toolbox-base/Dockerfile").exists() {
            return cwd;
        }
        if let Some(parent) = cwd.parent().and_then(|p| p.parent()) {
            if parent.join("containers/toolbox-base/Dockerfile").exists() {
                return parent.to_path_buf();
            }
        }
    }
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest_dir
        .parent()
        .and_then(|p| p.parent())
        .map(PathBuf::from)
        .unwrap_or(manifest_dir)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .init();

    let state = AppState::init().expect("failed to initialize Dylen Rift core state");

    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .manage(state)
        .setup(|app| {
            let handle = app.handle().clone();
            let state = app.state::<AppState>();
            state.queue.on_change(move |engagement_id| {
                let state = handle.state::<AppState>();
                // The engagement may just have been deleted.
                let Ok(view) = state.queue.view(engagement_id) else {
                    return;
                };
                state.alerts.queue_changed(&handle, &view);
                if let Err(err) = handle.emit("queue-event", &view) {
                    tracing::warn!("could not send a queue event: {err}");
                }
            });
            state.queue.watch_the_clock();
            let handle = app.handle().clone();
            state.web.on_change(move |event| {
                if let Err(err) = handle.emit("http-event", &event) {
                    tracing::warn!("could not send an HTTP event: {err}");
                }
            });
            let handle = app.handle().clone();
            state.runtime.on_speed(move |engagement_id, per_second| {
                let speed = serde_json::json!({
                    "engagementId": engagement_id,
                    "perSecond": per_second,
                });
                if let Err(err) = handle.emit("speed-event", speed) {
                    tracing::warn!("could not send the speed: {err}");
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::settings::get_settings,
            commands::settings::save_settings,
            commands::settings::get_vault_status,
            commands::settings::discover_runtime,
            commands::ai::list_ai_connections,
            commands::ai::save_ai_connection,
            commands::ai::reload_ai_models,
            commands::ai::delete_ai_connection,
            commands::ai::set_ai_model_chosen,
            commands::ai::set_default_ai_model,
            commands::ai::set_own_model_facts,
            commands::ai::list_ai_calls,
            commands::ai::get_ai_totals,
            commands::chat::list_chat_threads,
            commands::chat::get_chat_turns,
            commands::chat::send_chat_message,
            commands::chat::retry_chat_answer,
            commands::chat::stop_chat_answer,
            commands::chat::offer_chat_messages,
            commands::chat::fork_chat_thread,
            commands::chat::delete_chat_thread,
            commands::chat::unlock_saved_logins,
            commands::chat::open_link,
            commands::queue::get_queue,
            commands::queue::answer_approval,
            commands::queue::stop_queue_item,
            commands::queue::move_queue_item_up,
            commands::queue::run_queue_item_alongside,
            commands::queue::pause_queue,
            commands::queue::pause_agent,
            commands::queue::resume_held_run,
            commands::queue::resume_held_by_target,
            commands::queue::attach_runs,
            commands::queue::detach_runs,
            commands::queue::send_run_input,
            commands::queue::resize_runs,
            commands::queue::interrupt_run,
            commands::web::list_http_messages,
            commands::web::read_http_message,
            commands::web::compare_http_messages,
            commands::web::clear_http_messages,
            commands::web::get_http_keeping,
            commands::web::unlock_http_messages,
            commands::send::send_http_request,
            commands::send::cancel_http_request,
            commands::send::preview_agent_request,
            commands::engagements::list_engagements,
            commands::engagements::create_engagement,
            commands::engagements::update_engagement_scope,
            commands::engagements::delete_engagement,
            commands::security::check_target_scope,
            commands::security::list_vault_secrets,
            commands::security::add_vault_secret,
            commands::security::reveal_vault_secret,
            commands::security::delete_vault_secret,
            commands::security::list_grants,
            commands::security::revoke_grant,
            commands::security::revoke_all_engagement_grants,
            commands::security::list_audit_entries,
            commands::runtime::provision_engagement_container,
            commands::runtime::get_container_status,
            commands::runtime::run_firewall_self_test,
            commands::terminal::open_terminal_session,
            commands::terminal::send_terminal_input,
            commands::terminal::resize_terminal,
            commands::terminal::close_terminal_session,
            commands::terminal::list_terminal_sessions,
            commands::terminal::list_terminal_blocks,
            commands::terminal::get_terminal_block,
            commands::labs::launch_practice_lab,
            commands::labs::reset_practice_lab,
            commands::labs::get_practice_lab,
            commands::labs::list_practice_labs,
            commands::labs::open_lab_in_browser,
            commands::tools::list_tools,
            commands::tools::get_tool_playbook,
            commands::tools::run_tool,
            commands::plan::list_plan_checks,
            commands::plan::add_plan_check,
            commands::plan::update_plan_check_status,
            commands::plan::update_plan_check_notes,
            commands::plan::delete_plan_check,
            commands::plan::run_plan_check,
            commands::assets::list_assets,
            commands::assets::get_asset_counts,
            commands::assets::upload_workspace_file,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Dylen Rift");
}
