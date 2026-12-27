use std::path::Path;
use std::sync::Mutex;

use chrono::{DateTime, Utc};
use core_domain::{
    AppSettings, AskedBy, Asset, AssetCounts, AssetKind, AuditEntry, AuditOutcome, AutonomyMode,
    CapabilityTier, ContainerIsolationMode, Engagement, EngagementPreset, EvidenceArtifact,
    GrantScope, PermissionGrant, PlanCheck, PlanCheckStatus, PracticeLabKind, PracticeLabRecord,
    PracticeLabStatus, ScopePolicy, SecretKind, TerminalBlockOrigin, TerminalCommandBlock,
    TerminalSessionRecord, VaultSecretMeta,
};
use rusqlite::{params, Connection, OptionalExtension};
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::migrations::apply_migrations;

#[derive(Debug, Error)]
pub enum StorageError {
    #[error("database error: {0}")]
    Sqlite(#[from] rusqlite::Error),
    #[error("serialization error: {0}")]
    Serde(#[from] serde_json::Error),
    #[error("invalid timestamp in database: {0}")]
    Timestamp(#[from] chrono::ParseError),
    #[error("record not found: {0}")]
    NotFound(String),
    #[error("storage lock poisoned")]
    LockPoisoned,
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex::encode(hasher.finalize())
}

/// Returns a safe content-addressed relative path inside an engagement workspace
/// (never containing `..` or absolute roots).
pub fn content_addressed_artifact_path(sha256: &str, ext: &str) -> String {
    let clean_ext: String = ext
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .take(12)
        .collect();
    let suffix = if clean_ext.is_empty() {
        "bin".to_string()
    } else {
        clean_ext
    };
    let prefix = sha256.get(..2).unwrap_or("00");
    format!("artifacts/{prefix}/{sha256}.{suffix}")
}

pub struct Storage {
    conn: Mutex<Connection>,
}

impl Storage {
    pub fn open(path: &Path) -> Result<Self, StorageError> {
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let mut conn = Connection::open(path)?;
        apply_migrations(&mut conn)?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn open_in_memory() -> Result<Self, StorageError> {
        let mut conn = Connection::open_in_memory()?;
        apply_migrations(&mut conn)?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub(crate) fn lock_conn(&self) -> Result<std::sync::MutexGuard<'_, Connection>, StorageError> {
        self.conn.lock().map_err(|_| StorageError::LockPoisoned)
    }

    // --- Settings ---

    pub fn get_settings(&self) -> Result<AppSettings, StorageError> {
        let conn = self.lock_conn()?;
        let row: Option<String> = conn
            .query_row(
                "SELECT settings_json FROM app_settings WHERE id = 1",
                [],
                |r| r.get(0),
            )
            .optional()?;
        match row {
            Some(json) => Ok(serde_json::from_str(&json)?),
            None => Ok(AppSettings::default()),
        }
    }

    pub fn save_settings(&self, settings: &AppSettings) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let json = serde_json::to_string(settings)?;
        tx.execute(
            "INSERT INTO app_settings (id, settings_json, updated_at)
             VALUES (1, ?1, ?2)
             ON CONFLICT(id) DO UPDATE SET settings_json = excluded.settings_json, updated_at = excluded.updated_at",
            params![json, Utc::now().to_rfc3339()],
        )?;
        tx.commit()?;
        Ok(())
    }

    // --- Engagements ---

    pub fn create_engagement(&self, engagement: &Engagement) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO engagements (
                id, slug, name, preset, focus_goals, container_mode, autonomy_mode, scope_json, created_at, updated_at
            ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
            params![
                engagement.id,
                engagement.slug,
                engagement.name,
                serde_json::to_string(&engagement.preset)?,
                engagement.focus_goals,
                serde_json::to_string(&engagement.container_mode)?,
                serde_json::to_string(&engagement.autonomy_mode)?,
                serde_json::to_string(&engagement.scope)?,
                engagement.created_at.to_rfc3339(),
                engagement.updated_at.to_rfc3339(),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_engagements(&self) -> Result<Vec<Engagement>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, slug, name, preset, focus_goals, container_mode, autonomy_mode, scope_json, created_at, updated_at
             FROM engagements
             ORDER BY updated_at DESC",
        )?;
        let rows = stmt.query_map([], map_engagement_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn get_engagement(&self, engagement_id: &str) -> Result<Engagement, StorageError> {
        let conn = self.lock_conn()?;
        let row = conn
            .query_row(
                "SELECT id, slug, name, preset, focus_goals, container_mode, autonomy_mode, scope_json, created_at, updated_at
                 FROM engagements WHERE id = ?1",
                params![engagement_id],
                map_engagement_row,
            )
            .optional()?;
        match row {
            Some(Ok(eng)) => Ok(eng),
            Some(Err(e)) => Err(e),
            None => Err(StorageError::NotFound(format!("engagement {engagement_id}"))),
        }
    }

    pub fn update_engagement_scope(
        &self,
        engagement_id: &str,
        scope: &ScopePolicy,
        container_mode: ContainerIsolationMode,
    ) -> Result<Engagement, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let now = Utc::now().to_rfc3339();
        let updated = tx.execute(
            "UPDATE engagements SET scope_json = ?1, container_mode = ?2, updated_at = ?3 WHERE id = ?4",
            params![
                serde_json::to_string(scope)?,
                serde_json::to_string(&container_mode)?,
                now,
                engagement_id
            ],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("engagement {engagement_id}")));
        }
        tx.commit()?;
        drop(conn);
        self.get_engagement(engagement_id)
    }

    /// Atomically removes an engagement and all cascaded grants, audit rows, vault metadata,
    /// assets, and FTS index rows.
    pub fn delete_engagement(&self, engagement_id: &str) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "DELETE FROM assets_fts WHERE engagement_id = ?1",
            params![engagement_id],
        )?;
        let deleted = tx.execute(
            "DELETE FROM engagements WHERE id = ?1",
            params![engagement_id],
        )?;
        if deleted == 0 {
            return Err(StorageError::NotFound(format!("engagement {engagement_id}")));
        }
        tx.commit()?;
        Ok(())
    }

    // --- Permission Grants ---

    pub fn insert_grant(&self, grant: &PermissionGrant) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO permission_grants (id, engagement_id, tool_id, tier, scope, created_at, revoked_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                grant.id,
                grant.engagement_id,
                grant.tool_id,
                serde_json::to_string(&grant.tier)?,
                serde_json::to_string(&grant.scope)?,
                grant.created_at.to_rfc3339(),
                grant.revoked_at.map(|t| t.to_rfc3339()),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_grants_for_engagement(
        &self,
        engagement_id: &str,
    ) -> Result<Vec<PermissionGrant>, StorageError> {
        let conn = self.lock_conn()?;
        let global_scope = serde_json::to_string(&GrantScope::GlobalInScope)?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, tool_id, tier, scope, created_at, revoked_at
             FROM permission_grants
             WHERE (engagement_id = ?1 OR scope = ?2)
             ORDER BY created_at DESC",
        )?;
        let rows = stmt.query_map(params![engagement_id, global_scope], map_grant_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn revoke_grant(&self, grant_id: &str) -> Result<bool, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let count = tx.execute(
            "UPDATE permission_grants SET revoked_at = ?1 WHERE id = ?2 AND revoked_at IS NULL",
            params![Utc::now().to_rfc3339(), grant_id],
        )?;
        tx.commit()?;
        Ok(count > 0)
    }

    pub fn revoke_all_engagement_grants(&self, engagement_id: &str) -> Result<usize, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let count = tx.execute(
            "UPDATE permission_grants SET revoked_at = ?1 WHERE engagement_id = ?2 AND revoked_at IS NULL",
            params![Utc::now().to_rfc3339(), engagement_id],
        )?;
        tx.commit()?;
        Ok(count)
    }

    // --- Audit Entries ---

    pub fn append_audit_entry(&self, entry: &AuditEntry) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO audit_entries (id, engagement_id, outcome, tool_id, target, detail, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                entry.id,
                entry.engagement_id,
                serde_json::to_string(&entry.outcome)?,
                entry.tool_id,
                entry.target,
                entry.detail,
                entry.created_at.to_rfc3339(),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_audit_entries(
        &self,
        engagement_id: &str,
        limit: usize,
    ) -> Result<Vec<AuditEntry>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, outcome, tool_id, target, detail, created_at
             FROM audit_entries
             WHERE engagement_id = ?1
             ORDER BY created_at DESC
             LIMIT ?2",
        )?;
        let rows = stmt.query_map(params![engagement_id, limit as i64], |r| {
            let outcome_raw: String = r.get(2)?;
            let created_raw: String = r.get(6)?;
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                outcome_raw,
                r.get::<_, Option<String>>(3)?,
                r.get::<_, Option<String>>(4)?,
                r.get::<_, String>(5)?,
                created_raw,
            ))
        })?;

        let mut out = Vec::new();
        for row in rows {
            let (id, eng_id, outcome_raw, tool_id, target, detail, created_raw) = row?;
            let outcome: AuditOutcome = serde_json::from_str(&outcome_raw)?;
            let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
            out.push(AuditEntry {
                id,
                engagement_id: eng_id,
                outcome,
                tool_id,
                target,
                detail,
                created_at,
            });
        }
        Ok(out)
    }

    // --- Vault Secret Metadata (never stores raw secret values) ---

    pub fn upsert_vault_meta(&self, meta: &VaultSecretMeta) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO vault_secret_meta (id, engagement_id, handle, label, username, kind, notes, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
             ON CONFLICT(id) DO UPDATE SET
               label = excluded.label,
               username = excluded.username,
               notes = excluded.notes",
            params![
                meta.id,
                meta.engagement_id,
                meta.handle,
                meta.label,
                meta.username,
                serde_json::to_string(&meta.kind)?,
                meta.notes,
                meta.created_at.to_rfc3339(),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_vault_meta(
        &self,
        engagement_id: &str,
    ) -> Result<Vec<VaultSecretMeta>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, handle, label, username, kind, notes, created_at
             FROM vault_secret_meta
             WHERE engagement_id = ?1
             ORDER BY created_at ASC",
        )?;
        let rows = stmt.query_map(params![engagement_id], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, Option<String>>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
                r.get::<_, String>(5)?,
                r.get::<_, String>(6)?,
                r.get::<_, String>(7)?,
            ))
        })?;
        let mut out = Vec::new();
        for row in rows {
            let (id, eng_id, handle, label, username, kind_raw, notes, created_raw) = row?;
            let kind: SecretKind = serde_json::from_str(&kind_raw)?;
            let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
            out.push(VaultSecretMeta {
                id,
                engagement_id: eng_id,
                handle,
                label,
                username,
                kind,
                notes,
                created_at,
            });
        }
        Ok(out)
    }

    pub fn delete_vault_meta(&self, secret_id: &str) -> Result<bool, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let count = tx.execute(
            "DELETE FROM vault_secret_meta WHERE id = ?1",
            params![secret_id],
        )?;
        tx.commit()?;
        Ok(count > 0)
    }

    // --- Assets & FTS5 Search ---

    pub fn upsert_asset(&self, asset: &Asset) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        upsert_asset_in_tx(&tx, asset)?;
        tx.commit()?;
        Ok(())
    }

    pub fn upsert_assets_batch(&self, assets: &[Asset]) -> Result<usize, StorageError> {
        if assets.is_empty() {
            return Ok(0);
        }
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        for asset in assets {
            upsert_asset_in_tx(&tx, asset)?;
        }
        tx.commit()?;
        Ok(assets.len())
    }

    pub fn list_assets(
        &self,
        engagement_id: &str,
        kind_filter: Option<AssetKind>,
    ) -> Result<Vec<Asset>, StorageError> {
        let conn = self.lock_conn()?;
        let mut out = Vec::new();
        if let Some(kind) = kind_filter {
            let kind_json = serde_json::to_string(&kind)?;
            let mut stmt = conn.prepare(
                "SELECT id, engagement_id, kind, name, metadata_json, created_at
                 FROM assets
                 WHERE engagement_id = ?1 AND kind = ?2
                 ORDER BY created_at DESC, name ASC",
            )?;
            let rows = stmt.query_map(params![engagement_id, kind_json], map_asset_row)?;
            for row in rows {
                out.push(row??);
            }
        } else {
            let mut stmt = conn.prepare(
                "SELECT id, engagement_id, kind, name, metadata_json, created_at
                 FROM assets
                 WHERE engagement_id = ?1
                 ORDER BY created_at DESC, name ASC",
            )?;
            let rows = stmt.query_map(params![engagement_id], map_asset_row)?;
            for row in rows {
                out.push(row??);
            }
        }
        Ok(out)
    }

    pub fn asset_counts(&self, engagement_id: &str) -> Result<AssetCounts, StorageError> {
        let conn = self.lock_conn()?;
        let count_kind = |kind: AssetKind| -> Result<usize, StorageError> {
            let kind_json = serde_json::to_string(&kind)?;
            let n: i64 = conn.query_row(
                "SELECT COUNT(*) FROM assets WHERE engagement_id = ?1 AND kind = ?2",
                params![engagement_id, kind_json],
                |r| r.get(0),
            )?;
            Ok(n.max(0) as usize)
        };
        let saved_logins: i64 = conn.query_row(
            "SELECT COUNT(*) FROM vault_secret_meta WHERE engagement_id = ?1",
            params![engagement_id],
            |r| r.get(0),
        )?;
        Ok(AssetCounts {
            hosts: count_kind(AssetKind::Host)?,
            endpoints: count_kind(AssetKind::Endpoint)?,
            services: count_kind(AssetKind::Service)?,
            uploaded_files: count_kind(AssetKind::UploadedFile)?,
            saved_logins: saved_logins.max(0) as usize,
        })
    }

    // --- Plan & Checklist ---

    pub fn seed_plan_checks(
        &self,
        engagement_id: &str,
        checks: &[PlanCheck],
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let existing: i64 = tx.query_row(
            "SELECT COUNT(*) FROM plan_checks WHERE engagement_id = ?1",
            params![engagement_id],
            |r| r.get(0),
        )?;
        if existing > 0 {
            tx.commit()?;
            return Ok(());
        }
        for check in checks {
            tx.execute(
                "INSERT INTO plan_checks (
                    id, engagement_id, phase_name, title, subtitle, tool_id, status, sort_order, notes, last_block_id, updated_at, settled_by_user
                 ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
                params![
                    check.id,
                    check.engagement_id,
                    check.phase_name,
                    check.title,
                    check.subtitle,
                    check.tool_id,
                    serde_json::to_string(&check.status)?,
                    check.sort_order,
                    check.notes,
                    check.last_block_id,
                    check.updated_at.to_rfc3339(),
                    check.settled_by_user,
                ],
            )?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn list_plan_checks(&self, engagement_id: &str) -> Result<Vec<PlanCheck>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, phase_name, title, subtitle, tool_id, status, sort_order, notes, last_block_id, updated_at, settled_by_user
             FROM plan_checks
             WHERE engagement_id = ?1
             ORDER BY sort_order ASC, id ASC",
        )?;
        let rows = stmt.query_map(params![engagement_id], map_plan_check_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn add_plan_check(&self, check: &PlanCheck) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT OR IGNORE INTO plan_checks (
                id, engagement_id, phase_name, title, subtitle, tool_id, status, sort_order, notes, last_block_id, updated_at, settled_by_user
             ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                check.id,
                check.engagement_id,
                check.phase_name,
                check.title,
                check.subtitle,
                check.tool_id,
                serde_json::to_string(&check.status)?,
                check.sort_order,
                check.notes,
                check.last_block_id,
                check.updated_at.to_rfc3339(),
                check.settled_by_user,
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Sets a step's state. The agent can't change one the user settled.
    pub fn update_plan_check_status(
        &self,
        engagement_id: &str,
        check_id: &str,
        status: PlanCheckStatus,
        by: AskedBy,
    ) -> Result<PlanCheck, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let updated = tx.execute(
            "UPDATE plan_checks SET status = ?1, updated_at = ?2, settled_by_user = ?5
             WHERE id = ?3 AND engagement_id = ?4 AND (?6 OR settled_by_user = 0)",
            params![
                serde_json::to_string(&status)?,
                Utc::now().to_rfc3339(),
                check_id,
                engagement_id,
                by == AskedBy::User && status != PlanCheckStatus::Queued,
                by == AskedBy::User,
            ],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("plan check {check_id}")));
        }
        tx.commit()?;
        drop(conn);
        self.get_plan_check(engagement_id, check_id)
    }

    pub fn update_plan_check_notes(
        &self,
        engagement_id: &str,
        check_id: &str,
        notes: &str,
    ) -> Result<PlanCheck, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let updated = tx.execute(
            "UPDATE plan_checks SET notes = ?1, updated_at = ?2 WHERE id = ?3 AND engagement_id = ?4",
            params![notes, Utc::now().to_rfc3339(), check_id, engagement_id],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("plan check {check_id}")));
        }
        tx.commit()?;
        drop(conn);
        self.get_plan_check(engagement_id, check_id)
    }

    /// Removes one step and its note. Saved terminal output it links to is kept.
    pub fn delete_plan_check(
        &self,
        engagement_id: &str,
        check_id: &str,
    ) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        let deleted = conn.execute(
            "DELETE FROM plan_checks WHERE id = ?1 AND engagement_id = ?2",
            params![check_id, engagement_id],
        )?;
        if deleted == 0 {
            return Err(StorageError::NotFound(format!("plan check {check_id}")));
        }
        Ok(())
    }

    /// Shows what a run means for its step.
    pub fn link_plan_check_block(
        &self,
        engagement_id: &str,
        check_id: &str,
        block_id: Option<&str>,
        status: PlanCheckStatus,
        by: AskedBy,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "UPDATE plan_checks SET last_block_id = COALESCE(?1, last_block_id), status = ?2,
                 updated_at = ?3, settled_by_user = 0
             WHERE id = ?4 AND engagement_id = ?5 AND (?6 OR settled_by_user = 0)",
            params![
                block_id,
                serde_json::to_string(&status)?,
                Utc::now().to_rfc3339(),
                check_id,
                engagement_id,
                by == AskedBy::User,
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn get_plan_check(
        &self,
        engagement_id: &str,
        check_id: &str,
    ) -> Result<PlanCheck, StorageError> {
        let conn = self.lock_conn()?;
        let row = conn
            .query_row(
                "SELECT id, engagement_id, phase_name, title, subtitle, tool_id, status, sort_order, notes, last_block_id, updated_at, settled_by_user
                 FROM plan_checks
                 WHERE engagement_id = ?1 AND id = ?2",
                params![engagement_id, check_id],
                map_plan_check_row,
            )
            .optional()?;
        match row {
            Some(Ok(c)) => Ok(c),
            Some(Err(e)) => Err(e),
            None => Err(StorageError::NotFound(format!("plan check {check_id}"))),
        }
    }

    // --- Shared Terminal Sessions & Secret-Scrubbed Command Blocks ---

    pub fn create_terminal_session(
        &self,
        session: &TerminalSessionRecord,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO terminal_sessions (id, engagement_id, title, created_at, closed_at)
             VALUES (?1, ?2, ?3, ?4, ?5)",
            params![
                session.id,
                session.engagement_id,
                session.title,
                session.created_at.to_rfc3339(),
                session.closed_at.map(|t| t.to_rfc3339()),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn close_terminal_session(&self, session_id: &str) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "UPDATE terminal_sessions SET closed_at = ?1 WHERE id = ?2 AND closed_at IS NULL",
            params![Utc::now().to_rfc3339(), session_id],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_terminal_sessions(
        &self,
        engagement_id: &str,
    ) -> Result<Vec<TerminalSessionRecord>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, title, created_at, closed_at
             FROM terminal_sessions
             WHERE engagement_id = ?1
             ORDER BY created_at DESC",
        )?;
        let rows = stmt.query_map(params![engagement_id], |r| {
            let created_raw: String = r.get(3)?;
            let closed_raw: Option<String> = r.get(4)?;
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                created_raw,
                closed_raw,
            ))
        })?;
        let mut out = Vec::new();
        for row in rows {
            let (id, eng_id, title, created_raw, closed_raw) = row?;
            let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
            let closed_at = match closed_raw {
                Some(s) => Some(DateTime::parse_from_rfc3339(&s)?.with_timezone(&Utc)),
                None => None,
            };
            out.push(TerminalSessionRecord {
                id,
                engagement_id: eng_id,
                title,
                created_at,
                closed_at,
            });
        }
        Ok(out)
    }

    pub fn upsert_terminal_block(&self, block: &TerminalCommandBlock) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO terminal_blocks (
                id, session_id, engagement_id, origin, tool_id, command, cwd, output_scrubbed, exit_code, duration_ms, started_at, finished_at
             ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)
             ON CONFLICT(id) DO UPDATE SET
               command = excluded.command,
               cwd = excluded.cwd,
               output_scrubbed = excluded.output_scrubbed,
               exit_code = excluded.exit_code,
               duration_ms = excluded.duration_ms,
               finished_at = excluded.finished_at",
            params![
                block.id,
                block.session_id,
                block.engagement_id,
                serde_json::to_string(&block.origin)?,
                block.tool_id,
                block.command,
                block.cwd,
                block.output_scrubbed,
                block.exit_code,
                block.duration_ms.map(|v| v as i64),
                block.started_at.to_rfc3339(),
                block.finished_at.map(|t| t.to_rfc3339()),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_terminal_blocks(
        &self,
        engagement_id: &str,
        session_id: Option<&str>,
        limit: usize,
    ) -> Result<Vec<TerminalCommandBlock>, StorageError> {
        let conn = self.lock_conn()?;
        let mut out = Vec::new();
        if let Some(sid) = session_id {
            let mut stmt = conn.prepare(
                "SELECT id, session_id, engagement_id, origin, tool_id, command, cwd, output_scrubbed, exit_code, duration_ms, started_at, finished_at
                 FROM terminal_blocks
                 WHERE engagement_id = ?1 AND session_id = ?2
                 ORDER BY started_at DESC
                 LIMIT ?3",
            )?;
            let rows = stmt.query_map(
                params![engagement_id, sid, limit as i64],
                map_terminal_block_row,
            )?;
            for row in rows {
                out.push(row??);
            }
        } else {
            let mut stmt = conn.prepare(
                "SELECT id, session_id, engagement_id, origin, tool_id, command, cwd, output_scrubbed, exit_code, duration_ms, started_at, finished_at
                 FROM terminal_blocks
                 WHERE engagement_id = ?1
                 ORDER BY started_at DESC
                 LIMIT ?2",
            )?;
            let rows =
                stmt.query_map(params![engagement_id, limit as i64], map_terminal_block_row)?;
            for row in rows {
                out.push(row??);
            }
        }
        Ok(out)
    }

    /// One page of the commands run in an engagement, newest first, and how many there are.
    pub fn page_terminal_blocks(
        &self,
        engagement_id: &str,
        limit: usize,
        offset: usize,
    ) -> Result<(Vec<TerminalCommandBlock>, usize), StorageError> {
        let conn = self.lock_conn()?;
        let total: i64 = conn.query_row(
            "SELECT COUNT(*) FROM terminal_blocks WHERE engagement_id = ?1",
            params![engagement_id],
            |r| r.get(0),
        )?;
        let mut stmt = conn.prepare(
            "SELECT id, session_id, engagement_id, origin, tool_id, command, cwd, output_scrubbed, exit_code, duration_ms, started_at, finished_at
             FROM terminal_blocks
             WHERE engagement_id = ?1
             ORDER BY started_at DESC, id
             LIMIT ?2 OFFSET ?3",
        )?;
        let rows = stmt.query_map(
            params![engagement_id, limit as i64, offset as i64],
            map_terminal_block_row,
        )?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok((out, total.max(0) as usize))
    }

    pub fn get_terminal_block(
        &self,
        engagement_id: &str,
        block_id: &str,
    ) -> Result<TerminalCommandBlock, StorageError> {
        let conn = self.lock_conn()?;
        let row = conn
            .query_row(
                "SELECT id, session_id, engagement_id, origin, tool_id, command, cwd, output_scrubbed, exit_code, duration_ms, started_at, finished_at
                 FROM terminal_blocks
                 WHERE engagement_id = ?1 AND id = ?2",
                params![engagement_id, block_id],
                map_terminal_block_row,
            )
            .optional()?;
        match row {
            Some(Ok(b)) => Ok(b),
            Some(Err(e)) => Err(e),
            None => Err(StorageError::NotFound(format!("terminal block {block_id}"))),
        }
    }

    // --- Practice Labs ---

    pub fn upsert_practice_lab(&self, lab: &PracticeLabRecord) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO practice_labs (
                id, engagement_id, kind, container_name, network_name, internal_target, internal_ip, host_port, preview_url, status, last_message, created_at, updated_at
             ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)
             ON CONFLICT(engagement_id) DO UPDATE SET
               container_name = excluded.container_name,
               network_name = excluded.network_name,
               internal_target = excluded.internal_target,
               internal_ip = excluded.internal_ip,
               host_port = excluded.host_port,
               preview_url = excluded.preview_url,
               status = excluded.status,
               last_message = excluded.last_message,
               updated_at = excluded.updated_at",
            params![
                lab.id,
                lab.engagement_id,
                serde_json::to_string(&lab.kind)?,
                lab.container_name,
                lab.network_name,
                lab.internal_target,
                lab.internal_ip,
                lab.host_port.map(|p| p as i64),
                lab.preview_url,
                serde_json::to_string(&lab.status)?,
                lab.last_message,
                lab.created_at.to_rfc3339(),
                lab.updated_at.to_rfc3339(),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn get_practice_lab_by_engagement(
        &self,
        engagement_id: &str,
    ) -> Result<Option<PracticeLabRecord>, StorageError> {
        let conn = self.lock_conn()?;
        let row = conn
            .query_row(
                "SELECT id, engagement_id, kind, container_name, network_name, internal_target, internal_ip, host_port, preview_url, status, last_message, created_at, updated_at
                 FROM practice_labs
                 WHERE engagement_id = ?1",
                params![engagement_id],
                map_practice_lab_row,
            )
            .optional()?;
        match row {
            Some(Ok(l)) => Ok(Some(l)),
            Some(Err(e)) => Err(e),
            None => Ok(None),
        }
    }

    pub fn list_practice_labs(&self) -> Result<Vec<PracticeLabRecord>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, kind, container_name, network_name, internal_target, internal_ip, host_port, preview_url, status, last_message, created_at, updated_at
             FROM practice_labs
             ORDER BY updated_at DESC",
        )?;
        let rows = stmt.query_map([], map_practice_lab_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn search_assets(
        &self,
        engagement_id: &str,
        fts_query: &str,
    ) -> Result<Vec<Asset>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT a.id, a.engagement_id, a.kind, a.name, a.metadata_json, a.created_at
             FROM assets a
             INNER JOIN assets_fts f ON f.asset_id = a.id
             WHERE a.engagement_id = ?1 AND assets_fts MATCH ?2",
        )?;
        let rows = stmt.query_map(params![engagement_id, fts_query], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
                r.get::<_, String>(5)?,
            ))
        })?;
        let mut out = Vec::new();
        for row in rows {
            let (id, eng_id, kind_raw, name, metadata_json, created_raw) = row?;
            let kind: AssetKind = serde_json::from_str(&kind_raw)?;
            let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
            out.push(Asset {
                id,
                engagement_id: eng_id,
                kind,
                name,
                metadata_json,
                created_at,
            });
        }
        Ok(out)
    }

    // --- Evidence Artifact Metadata (idempotent by engagement + sha256) ---

    pub fn record_evidence_artifact(&self, artifact: &EvidenceArtifact) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO evidence_artifacts (
                id, engagement_id, finding_id, sha256, relative_path, media_type, byte_len, created_at
            ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
            ON CONFLICT(engagement_id, sha256) DO NOTHING",
            params![
                artifact.id,
                artifact.engagement_id,
                artifact.finding_id,
                artifact.sha256,
                artifact.relative_path,
                artifact.media_type,
                artifact.byte_len as i64,
                artifact.created_at.to_rfc3339(),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }
}

fn upsert_asset_in_tx(tx: &rusqlite::Transaction<'_>, asset: &Asset) -> Result<(), StorageError> {
    let kind_json = serde_json::to_string(&asset.kind)?;
    tx.execute(
        "INSERT INTO assets (id, engagement_id, kind, name, metadata_json, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6)
         ON CONFLICT(engagement_id, kind, name) DO UPDATE SET metadata_json = excluded.metadata_json",
        params![
            asset.id,
            asset.engagement_id,
            kind_json,
            asset.name,
            asset.metadata_json,
            asset.created_at.to_rfc3339(),
        ],
    )?;
    // Look up the winning row id on conflict so FTS stays synced without orphan entries.
    let actual_id: String = tx.query_row(
        "SELECT id FROM assets WHERE engagement_id = ?1 AND kind = ?2 AND name = ?3",
        params![asset.engagement_id, kind_json, asset.name],
        |r| r.get(0),
    )?;
    tx.execute("DELETE FROM assets_fts WHERE asset_id = ?1", params![actual_id])?;
    tx.execute(
        "INSERT INTO assets_fts (asset_id, engagement_id, name, metadata_json) VALUES (?1, ?2, ?3, ?4)",
        params![actual_id, asset.engagement_id, asset.name, asset.metadata_json],
    )?;
    Ok(())
}

fn map_asset_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<Asset, StorageError>> {
    let id: String = r.get(0)?;
    let engagement_id: String = r.get(1)?;
    let kind_raw: String = r.get(2)?;
    let name: String = r.get(3)?;
    let metadata_json: String = r.get(4)?;
    let created_raw: String = r.get(5)?;
    let parsed = (|| -> Result<Asset, StorageError> {
        let kind: AssetKind = serde_json::from_str(&kind_raw)?;
        let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
        Ok(Asset {
            id,
            engagement_id,
            kind,
            name,
            metadata_json,
            created_at,
        })
    })();
    Ok(parsed)
}

fn map_plan_check_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<PlanCheck, StorageError>> {
    let id: String = r.get(0)?;
    let engagement_id: String = r.get(1)?;
    let phase_name: String = r.get(2)?;
    let title: String = r.get(3)?;
    let subtitle: String = r.get(4)?;
    let tool_id: Option<String> = r.get(5)?;
    let status_raw: String = r.get(6)?;
    let sort_order: i32 = r.get(7)?;
    let notes: String = r.get(8)?;
    let last_block_id: Option<String> = r.get(9)?;
    let updated_raw: String = r.get(10)?;
    let settled_by_user: bool = r.get(11)?;
    let parsed = (|| -> Result<PlanCheck, StorageError> {
        let status: PlanCheckStatus = serde_json::from_str(&status_raw)?;
        let updated_at = if updated_raw.is_empty() {
            Utc::now()
        } else {
            DateTime::parse_from_rfc3339(&updated_raw)?.with_timezone(&Utc)
        };
        Ok(PlanCheck {
            id,
            engagement_id,
            phase_name,
            title,
            subtitle,
            tool_id,
            status,
            sort_order,
            notes,
            last_block_id,
            settled_by_user,
            updated_at,
        })
    })();
    Ok(parsed)
}

fn map_terminal_block_row(
    r: &rusqlite::Row<'_>,
) -> rusqlite::Result<Result<TerminalCommandBlock, StorageError>> {
    let id: String = r.get(0)?;
    let session_id: String = r.get(1)?;
    let engagement_id: String = r.get(2)?;
    let origin_raw: String = r.get(3)?;
    let tool_id: Option<String> = r.get(4)?;
    let command: String = r.get(5)?;
    let cwd: String = r.get(6)?;
    let output_scrubbed: String = r.get(7)?;
    let exit_code: Option<i32> = r.get(8)?;
    let duration_ms: Option<i64> = r.get(9)?;
    let started_raw: String = r.get(10)?;
    let finished_raw: Option<String> = r.get(11)?;
    let parsed = (|| -> Result<TerminalCommandBlock, StorageError> {
        let origin: TerminalBlockOrigin = serde_json::from_str(&origin_raw)?;
        let started_at = DateTime::parse_from_rfc3339(&started_raw)?.with_timezone(&Utc);
        let finished_at = match finished_raw {
            Some(s) => Some(DateTime::parse_from_rfc3339(&s)?.with_timezone(&Utc)),
            None => None,
        };
        Ok(TerminalCommandBlock {
            id,
            session_id,
            engagement_id,
            origin,
            tool_id,
            command,
            cwd,
            output_scrubbed,
            exit_code,
            duration_ms: duration_ms.map(|v| v.max(0) as u64),
            started_at,
            finished_at,
        })
    })();
    Ok(parsed)
}

fn map_practice_lab_row(
    r: &rusqlite::Row<'_>,
) -> rusqlite::Result<Result<PracticeLabRecord, StorageError>> {
    let id: String = r.get(0)?;
    let engagement_id: String = r.get(1)?;
    let kind_raw: String = r.get(2)?;
    let container_name: String = r.get(3)?;
    let network_name: String = r.get(4)?;
    let internal_target: String = r.get(5)?;
    let internal_ip: Option<String> = r.get(6)?;
    let host_port: Option<i64> = r.get(7)?;
    let preview_url: Option<String> = r.get(8)?;
    let status_raw: String = r.get(9)?;
    let last_message: String = r.get(10)?;
    let created_raw: String = r.get(11)?;
    let updated_raw: String = r.get(12)?;
    let parsed = (|| -> Result<PracticeLabRecord, StorageError> {
        let kind: PracticeLabKind = serde_json::from_str(&kind_raw)?;
        let status: PracticeLabStatus = serde_json::from_str(&status_raw)?;
        let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
        let updated_at = DateTime::parse_from_rfc3339(&updated_raw)?.with_timezone(&Utc);
        Ok(PracticeLabRecord {
            id,
            engagement_id,
            kind,
            container_name,
            network_name,
            internal_target,
            internal_ip,
            host_port: host_port.and_then(|p| u16::try_from(p).ok()),
            preview_url,
            status,
            last_message,
            created_at,
            updated_at,
        })
    })();
    Ok(parsed)
}

fn map_engagement_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<Engagement, StorageError>> {
    let id: String = r.get(0)?;
    let slug: String = r.get(1)?;
    let name: String = r.get(2)?;
    let preset_raw: String = r.get(3)?;
    let focus_goals: String = r.get(4)?;
    let container_mode_raw: String = r.get(5)?;
    let autonomy_mode_raw: String = r.get(6)?;
    let scope_raw: String = r.get(7)?;
    let created_raw: String = r.get(8)?;
    let updated_raw: String = r.get(9)?;

    let parsed = (|| -> Result<Engagement, StorageError> {
        let preset: EngagementPreset = serde_json::from_str(&preset_raw)?;
        let container_mode: ContainerIsolationMode = serde_json::from_str(&container_mode_raw)?;
        let autonomy_mode: AutonomyMode = serde_json::from_str(&autonomy_mode_raw)?;
        let scope: ScopePolicy = serde_json::from_str(&scope_raw)?;
        let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
        let updated_at = DateTime::parse_from_rfc3339(&updated_raw)?.with_timezone(&Utc);
        Ok(Engagement {
            id,
            slug,
            name,
            preset,
            focus_goals,
            container_mode,
            autonomy_mode,
            scope,
            created_at,
            updated_at,
        })
    })();
    Ok(parsed)
}

fn map_grant_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<PermissionGrant, StorageError>> {
    let id: String = r.get(0)?;
    let engagement_id: Option<String> = r.get(1)?;
    let tool_id: String = r.get(2)?;
    let tier_raw: String = r.get(3)?;
    let scope_raw: String = r.get(4)?;
    let created_raw: String = r.get(5)?;
    let revoked_raw: Option<String> = r.get(6)?;

    let parsed = (|| -> Result<PermissionGrant, StorageError> {
        let tier: CapabilityTier = serde_json::from_str(&tier_raw)?;
        let scope: GrantScope = serde_json::from_str(&scope_raw)?;
        let created_at = DateTime::parse_from_rfc3339(&created_raw)?.with_timezone(&Utc);
        let revoked_at = match revoked_raw {
            Some(s) => Some(DateTime::parse_from_rfc3339(&s)?.with_timezone(&Utc)),
            None => None,
        };
        Ok(PermissionGrant {
            id,
            engagement_id,
            tool_id,
            tier,
            scope,
            created_at,
            revoked_at,
        })
    })();
    Ok(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use core_domain::{AutonomyMode, ContainerIsolationMode, EngagementPreset, ScopePolicy};

    fn sample_engagement(name: &str) -> Engagement {
        let (id, slug) = Engagement::generate_id_and_slug();
        let now = Utc::now();
        let mut scope = ScopePolicy::default();
        scope.allowed_targets.push("*.staging.acme.test".into());
        Engagement {
            id,
            slug,
            name: name.into(),
            preset: EngagementPreset::WebAppApi,
            focus_goals: "Test isolation".into(),
            container_mode: ContainerIsolationMode::Shared,
            autonomy_mode: AutonomyMode::CoPilot,
            scope,
            created_at: now,
            updated_at: now,
        }
    }

    #[test]
    fn engagement_crud_and_cascade_isolation() {
        let store = Storage::open_in_memory().expect("in-memory db");
        let eng_a = sample_engagement("Engagement A");
        let eng_b = sample_engagement("Engagement B");

        store.create_engagement(&eng_a).unwrap();
        store.create_engagement(&eng_b).unwrap();
        assert_eq!(store.list_engagements().unwrap().len(), 2);

        store
            .upsert_asset(&Asset {
                id: "asset-a".into(),
                engagement_id: eng_a.id.clone(),
                kind: AssetKind::Host,
                name: "api.staging.acme.test".into(),
                metadata_json: r#"{"port":443}"#.into(),
                created_at: Utc::now(),
            })
            .unwrap();

        // Engagement B cannot see Engagement A's FTS indexed assets.
        assert_eq!(store.search_assets(&eng_a.id, "staging").unwrap().len(), 1);
        assert_eq!(store.search_assets(&eng_b.id, "staging").unwrap().len(), 0);

        store
            .insert_grant(&PermissionGrant {
                id: "grant-a".into(),
                engagement_id: Some(eng_a.id.clone()),
                tool_id: "ffuf".into(),
                tier: CapabilityTier::Tier2ActiveScan,
                scope: GrantScope::Engagement,
                created_at: Utc::now(),
                revoked_at: None,
            })
            .unwrap();
        assert_eq!(store.revoke_all_engagement_grants(&eng_a.id).unwrap(), 1);
        assert!(store.list_grants_for_engagement(&eng_a.id).unwrap()[0]
            .revoked_at
            .is_some());

        store.delete_engagement(&eng_a.id).unwrap();
        assert_eq!(store.list_engagements().unwrap().len(), 1);
        assert_eq!(store.search_assets(&eng_a.id, "staging").unwrap().len(), 0);
    }

    #[test]
    fn content_addressed_artifact_path_is_deterministic_and_safe() {
        let hash = sha256_hex(b"proof-bytes");
        let rel = content_addressed_artifact_path(&hash, "../../txt");
        assert!(rel.starts_with(&format!("artifacts/{}/", &hash[..2])));
        assert!(rel.ends_with(".txt"));
        assert!(!rel.contains(".."));
    }

    #[test]
    fn batch_asset_upsert_is_idempotent_and_terminal_blocks_cascade() {
        let store = Storage::open_in_memory().expect("in-memory db");
        let eng = sample_engagement("Lab Engagement");
        store.create_engagement(&eng).unwrap();

        let first = Asset {
            id: "a1".into(),
            engagement_id: eng.id.clone(),
            kind: AssetKind::Endpoint,
            name: "GET /rest/products".into(),
            metadata_json: r#"{"source":"openapi"}"#.into(),
            created_at: Utc::now(),
        };
        let dup = Asset {
            id: "a2".into(),
            engagement_id: eng.id.clone(),
            kind: AssetKind::Endpoint,
            name: "GET /rest/products".into(),
            metadata_json: r#"{"source":"httpx"}"#.into(),
            created_at: Utc::now(),
        };
        store.upsert_assets_batch(&[first, dup]).unwrap();
        let counts = store.asset_counts(&eng.id).unwrap();
        assert_eq!(counts.endpoints, 1);
        assert_eq!(store.search_assets(&eng.id, "httpx").unwrap().len(), 1);

        let session = TerminalSessionRecord {
            id: "sess-1".into(),
            engagement_id: eng.id.clone(),
            title: "Shell 1".into(),
            created_at: Utc::now(),
            closed_at: None,
        };
        store.create_terminal_session(&session).unwrap();
        store
            .upsert_terminal_block(&TerminalCommandBlock {
                id: "blk-1".into(),
                session_id: session.id.clone(),
                engagement_id: eng.id.clone(),
                origin: TerminalBlockOrigin::Dispatch,
                tool_id: Some("httpx".into()),
                command: "httpx -json".into(),
                cwd: eng.workspace_dir(),
                output_scrubbed: "[REDACTED]".into(),
                exit_code: Some(0),
                duration_ms: Some(120),
                started_at: Utc::now(),
                finished_at: Some(Utc::now()),
            })
            .unwrap();
        assert_eq!(store.list_terminal_blocks(&eng.id, None, 10).unwrap().len(), 1);

        store.delete_engagement(&eng.id).unwrap();
        assert_eq!(store.list_terminal_blocks(&eng.id, None, 10).unwrap().len(), 0);
        assert_eq!(store.list_terminal_sessions(&eng.id).unwrap().len(), 0);
    }
}
