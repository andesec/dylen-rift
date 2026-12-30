use rusqlite::Connection;

use crate::StorageError;

const SCHEMA_V1: &str = r#"
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    settings_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS engagements (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    preset TEXT NOT NULL,
    focus_goals TEXT NOT NULL,
    container_mode TEXT NOT NULL,
    autonomy_mode TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS permission_grants (
    id TEXT PRIMARY KEY,
    engagement_id TEXT REFERENCES engagements(id) ON DELETE CASCADE,
    tool_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    scope TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_grants_engagement
    ON permission_grants(engagement_id, tool_id, revoked_at);

CREATE TABLE IF NOT EXISTS audit_entries (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    outcome TEXT NOT NULL,
    tool_id TEXT,
    target TEXT,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_engagement_time
    ON audit_entries(engagement_id, created_at DESC);

CREATE TABLE IF NOT EXISTS vault_secret_meta (
    id TEXT PRIMARY KEY,
    engagement_id TEXT REFERENCES engagements(id) ON DELETE CASCADE,
    handle TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    username TEXT NOT NULL,
    kind TEXT NOT NULL,
    notes TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vault_meta_engagement
    ON vault_secret_meta(engagement_id);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(engagement_id, kind, name)
);

CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(
    asset_id UNINDEXED,
    engagement_id UNINDEXED,
    name,
    metadata_json
);

CREATE TABLE IF NOT EXISTS plan_checks (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    phase_name TEXT NOT NULL,
    title TEXT NOT NULL,
    subtitle TEXT NOT NULL,
    tool_id TEXT,
    status TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    cwe TEXT,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_artifacts (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    finding_id TEXT REFERENCES findings(id) ON DELETE SET NULL,
    sha256 TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    byte_len INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(engagement_id, sha256)
);

CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    parent_thread_id TEXT REFERENCES threads(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"#;

const SCHEMA_V2: &str = r#"
ALTER TABLE plan_checks ADD COLUMN notes TEXT NOT NULL DEFAULT '';
ALTER TABLE plan_checks ADD COLUMN last_block_id TEXT;
ALTER TABLE plan_checks ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_plan_checks_engagement
    ON plan_checks(engagement_id, sort_order ASC);

CREATE TABLE IF NOT EXISTS terminal_sessions (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_terminal_sessions_engagement
    ON terminal_sessions(engagement_id, created_at ASC);

CREATE TABLE IF NOT EXISTS terminal_blocks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES terminal_sessions(id) ON DELETE CASCADE,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    origin TEXT NOT NULL,
    tool_id TEXT,
    command TEXT NOT NULL,
    cwd TEXT NOT NULL,
    output_scrubbed TEXT NOT NULL,
    exit_code INTEGER,
    duration_ms INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_terminal_blocks_session
    ON terminal_blocks(session_id, started_at ASC);

CREATE INDEX IF NOT EXISTS idx_terminal_blocks_engagement
    ON terminal_blocks(engagement_id, started_at DESC);

CREATE TABLE IF NOT EXISTS practice_labs (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL UNIQUE REFERENCES engagements(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    container_name TEXT NOT NULL,
    network_name TEXT NOT NULL,
    internal_target TEXT NOT NULL,
    internal_ip TEXT,
    host_port INTEGER,
    preview_url TEXT,
    status TEXT NOT NULL,
    last_message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"#;

const SCHEMA_V3: &str = r#"
CREATE TABLE IF NOT EXISTS ai_connections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    base_url TEXT NOT NULL,
    format TEXT,
    runs_on TEXT NOT NULL,
    has_key INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    models_loaded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_models (
    connection_id TEXT NOT NULL REFERENCES ai_connections(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    reported_json TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    chosen INTEGER NOT NULL DEFAULT 0,
    available INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (connection_id, model_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_models_default
    ON ai_models(is_default) WHERE is_default = 1;
"#;

const SCHEMA_V4: &str = r#"
ALTER TABLE ai_models ADD COLUMN own_json TEXT NOT NULL DEFAULT '{}';

-- Both were created early and never written to.
DROP TABLE IF EXISTS turns;
DROP TABLE IF EXISTS threads;

CREATE TABLE threads (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    parent_thread_id TEXT REFERENCES threads(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    connection_id TEXT,
    model_id TEXT,
    cache_key TEXT NOT NULL,
    context_text TEXT NOT NULL,
    told_scope TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_threads_engagement ON threads(engagement_id, updated_at DESC);

CREATE TABLE turns (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    content TEXT NOT NULL,
    parts_json TEXT NOT NULL,
    mentions_json TEXT NOT NULL,
    model TEXT,
    notice TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (thread_id, seq)
);

CREATE TABLE thread_checkpoints (
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    upto_seq INTEGER NOT NULL,
    made_at_seq INTEGER NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, upto_seq)
);

-- Fingerprints only: a secret can't be read back from one.
CREATE TABLE secret_numbers (
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    number INTEGER NOT NULL,
    PRIMARY KEY (engagement_id, fingerprint),
    UNIQUE (engagement_id, number)
);

CREATE TABLE ai_calls (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    thread_id TEXT REFERENCES threads(id) ON DELETE SET NULL,
    run_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    host TEXT,
    runs_on TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    input_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    output_tokens INTEGER,
    thinking_tokens INTEGER,
    reported_cost REAL,
    calculated_cost REAL,
    started_at TEXT NOT NULL,
    first_output_ms INTEGER,
    duration_ms INTEGER
);

CREATE INDEX idx_ai_calls_engagement ON ai_calls(engagement_id, started_at DESC);
"#;

const SCHEMA_V5: &str = r#"
ALTER TABLE threads ADD COLUMN level TEXT;
ALTER TABLE ai_calls ADD COLUMN level TEXT;
"#;

const SCHEMA_V6: &str = r#"
ALTER TABLE plan_checks ADD COLUMN settled_by_user INTEGER NOT NULL DEFAULT 0;

-- The columns beside item_json are the ones that are searched or must be unique.
CREATE TABLE queue_items (
    id TEXT PRIMARY KEY,
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    state TEXT NOT NULL,
    turn_id TEXT,
    call_id TEXT,
    item_json TEXT NOT NULL,
    UNIQUE (turn_id, call_id)
);

CREATE INDEX idx_queue_items_engagement ON queue_items(engagement_id, position);

CREATE TABLE queue_switches (
    engagement_id TEXT PRIMARY KEY REFERENCES engagements(id) ON DELETE CASCADE,
    switches_json TEXT NOT NULL
);
"#;

const SCHEMA_V7: &str = r#"
-- Holds only what the list shows. Everything else of a message is sealed, in the two tables below.
CREATE TABLE http_messages (
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    id INTEGER NOT NULL,
    at TEXT NOT NULL,
    source TEXT NOT NULL,
    run_id TEXT,
    parent_id INTEGER,
    login_label TEXT,
    encrypted INTEGER NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    method TEXT,
    path TEXT NOT NULL,
    has_query INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    status INTEGER,
    note TEXT,
    content_type TEXT,
    size INTEGER NOT NULL,
    took_ms INTEGER NOT NULL,
    kept TEXT NOT NULL,
    kept_id INTEGER,
    request_body TEXT,
    answer_body TEXT,
    PRIMARY KEY (engagement_id, id)
) WITHOUT ROWID;

CREATE INDEX idx_http_messages_run ON http_messages(engagement_id, run_id, id);
CREATE INDEX idx_http_messages_request_body ON http_messages(engagement_id, request_body)
    WHERE request_body IS NOT NULL;
CREATE INDEX idx_http_messages_answer_body ON http_messages(engagement_id, answer_body, id)
    WHERE answer_body IS NOT NULL;

-- Apart from the list, so that going through many rows doesn't have to read these.
CREATE TABLE http_details (
    engagement_id TEXT NOT NULL,
    id INTEGER NOT NULL,
    sealed BLOB NOT NULL,
    PRIMARY KEY (engagement_id, id),
    FOREIGN KEY (engagement_id, id) REFERENCES http_messages(engagement_id, id) ON DELETE CASCADE
);

-- One for each different content. The name is a keyed hash of it. Without `sealed` it is in a file
-- of that name.
CREATE TABLE http_bodies (
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    sealed BLOB,
    bytes INTEGER NOT NULL,
    PRIMARY KEY (engagement_id, name)
);

-- last_id stays when traffic is cleared, so that no number is given out twice.
CREATE TABLE http_totals (
    engagement_id TEXT PRIMARY KEY REFERENCES engagements(id) ON DELETE CASCADE,
    last_id INTEGER NOT NULL,
    messages INTEGER NOT NULL,
    bytes INTEGER NOT NULL
);
"#;

/// Stand-ins for personal data are numbered by kind, such as EMAIL. Until now all were secrets.
const SCHEMA_V8: &str = r#"
CREATE TABLE numbers_by_kind (
    engagement_id TEXT NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    number INTEGER NOT NULL,
    PRIMARY KEY (engagement_id, kind, fingerprint),
    UNIQUE (engagement_id, kind, number)
);
INSERT INTO numbers_by_kind (engagement_id, kind, fingerprint, number)
    SELECT engagement_id, 'TOKEN', fingerprint, number FROM secret_numbers;
DROP TABLE secret_numbers;
ALTER TABLE numbers_by_kind RENAME TO secret_numbers;
"#;

pub fn apply_migrations(conn: &mut Connection) -> Result<(), StorageError> {
    conn.execute_batch(
        "PRAGMA journal_mode = WAL;
         PRAGMA foreign_keys = ON;
         PRAGMA synchronous = NORMAL;
         PRAGMA busy_timeout = 5000;",
    )?;

    let tx = conn.transaction()?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS schema_migrations (
             version INTEGER PRIMARY KEY,
             applied_at TEXT NOT NULL
         );",
    )?;

    let current_version: i64 = tx.query_row(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations",
        [],
        |row| row.get(0),
    )?;

    if current_version < 1 {
        tx.execute_batch(SCHEMA_V1)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![1_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 2 {
        tx.execute_batch(SCHEMA_V2)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![2_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 3 {
        tx.execute_batch(SCHEMA_V3)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![3_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 4 {
        tx.execute_batch(SCHEMA_V4)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![4_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 5 {
        tx.execute_batch(SCHEMA_V5)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![5_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 6 {
        tx.execute_batch(SCHEMA_V6)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![6_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 7 {
        tx.execute_batch(SCHEMA_V7)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![7_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    if current_version < 8 {
        tx.execute_batch(SCHEMA_V8)?;
        tx.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            rusqlite::params![8_i64, chrono::Utc::now().to_rfc3339()],
        )?;
    }

    tx.commit()?;
    Ok(())
}
