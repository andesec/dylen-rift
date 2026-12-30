//! AI connections and their models. Keys are never stored here, only in the vault.

use chrono::{DateTime, Utc};
use core_domain::{
    AiCall, AiCallPurpose, AiCallStatus, AiConnection, AiModel, AiTotals, OwnModelFacts, ReportedModel, Usage,
};
use rusqlite::{params, OptionalExtension, Transaction};

use crate::{Storage, StorageError};

impl Storage {
    pub fn list_ai_connections(&self) -> Result<Vec<AiConnection>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, name, kind, base_url, format, runs_on, has_key, created_at, models_loaded_at
             FROM ai_connections ORDER BY created_at ASC",
        )?;
        let rows = stmt.query_map([], map_connection_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn get_ai_connection(&self, connection_id: &str) -> Result<AiConnection, StorageError> {
        let conn = self.lock_conn()?;
        conn.query_row(
            "SELECT id, name, kind, base_url, format, runs_on, has_key, created_at, models_loaded_at
             FROM ai_connections WHERE id = ?1",
            params![connection_id],
            map_connection_row,
        )
        .optional()?
        .unwrap_or_else(|| Err(StorageError::NotFound(format!("connection {connection_id}"))))
    }

    pub fn list_ai_models(&self) -> Result<Vec<AiModel>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT connection_id, reported_json, chosen, available, is_default, own_json
             FROM ai_models ORDER BY connection_id, sort_order ASC",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, bool>(2)?,
                r.get::<_, bool>(3)?,
                r.get::<_, bool>(4)?,
                r.get::<_, String>(5)?,
            ))
        })?;
        let mut out = Vec::new();
        for row in rows {
            let (connection_id, reported, chosen, available, is_default, own) = row?;
            out.push(AiModel {
                connection_id,
                reported: serde_json::from_str(&reported)?,
                chosen,
                available,
                is_default,
                own: serde_json::from_str(&own)?,
            });
        }
        Ok(out)
    }

    /// Saves a connection, and its model list when one was just loaded. Chosen models the server no
    /// longer lists are kept as unavailable, so the user can see what happened to them.
    pub fn save_ai_connection(
        &self,
        connection: &AiConnection,
        loaded: Option<&[ReportedModel]>,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO ai_connections (id, name, kind, base_url, format, runs_on, has_key, created_at, models_loaded_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
             ON CONFLICT(id) DO UPDATE SET
               name = excluded.name,
               kind = excluded.kind,
               base_url = excluded.base_url,
               format = excluded.format,
               runs_on = excluded.runs_on,
               has_key = excluded.has_key,
               models_loaded_at = excluded.models_loaded_at",
            params![
                connection.id,
                connection.name,
                serde_json::to_string(&connection.kind)?,
                connection.base_url,
                connection.format.map(|f| serde_json::to_string(&f)).transpose()?,
                serde_json::to_string(&connection.runs_on)?,
                connection.has_key,
                connection.created_at.to_rfc3339(),
                connection.models_loaded_at.to_rfc3339(),
            ],
        )?;
        if let Some(models) = loaded {
            replace_models(&tx, &connection.id, models)?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn delete_ai_connection(&self, connection_id: &str) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute(
            "DELETE FROM ai_connections WHERE id = ?1",
            params![connection_id],
        )?;
        Ok(())
    }

    /// Ticks or unticks a model. The first one ticked becomes the default for new chats.
    pub fn set_ai_model_chosen(
        &self,
        connection_id: &str,
        model_id: &str,
        chosen: bool,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let updated = tx.execute(
            "UPDATE ai_models SET chosen = ?3, is_default = is_default AND ?3
             WHERE connection_id = ?1 AND model_id = ?2",
            params![connection_id, model_id, chosen],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("model {model_id}")));
        }
        if chosen {
            tx.execute(
                "UPDATE ai_models SET is_default = 1
                 WHERE connection_id = ?1 AND model_id = ?2
                   AND NOT EXISTS (SELECT 1 FROM ai_models WHERE is_default = 1)",
                params![connection_id, model_id],
            )?;
        } else {
            // Nothing is left to show for a model that is both unticked and gone from the server.
            tx.execute(
                "DELETE FROM ai_models
                 WHERE connection_id = ?1 AND model_id = ?2 AND available = 0",
                params![connection_id, model_id],
            )?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn set_own_model_facts(
        &self,
        connection_id: &str,
        model_id: &str,
        own: &OwnModelFacts,
    ) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        let updated = conn.execute(
            "UPDATE ai_models SET own_json = ?3 WHERE connection_id = ?1 AND model_id = ?2",
            params![connection_id, model_id, serde_json::to_string(own)?],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("model {model_id}")));
        }
        Ok(())
    }

    /// Records a call before it is sent, so a crash leaves a visible open call.
    pub fn start_ai_call(&self, call: &AiCall) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute(
            "INSERT INTO ai_calls (id, engagement_id, thread_id, run_id, purpose, connection_name,
                 model_name, runs_on, status, started_at, level)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
            params![
                call.id,
                call.engagement_id,
                call.thread_id,
                call.run_id,
                serde_json::to_string(&call.purpose)?,
                call.connection_name,
                call.model_name,
                serde_json::to_string(&call.runs_on)?,
                serde_json::to_string(&call.status)?,
                call.started_at.to_rfc3339(),
                call.level.map(|l| serde_json::to_string(&l)).transpose()?,
            ],
        )?;
        Ok(())
    }

    /// Writes how a call ended. The first ending counts.
    pub fn finish_ai_call(&self, call: &AiCall) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute(
            "UPDATE ai_calls SET status = ?2, error = ?3, host = ?4, input_tokens = ?5,
                 cache_read_tokens = ?6, cache_write_tokens = ?7, output_tokens = ?8,
                 thinking_tokens = ?9, reported_cost = ?10, calculated_cost = ?11,
                 first_output_ms = ?12, duration_ms = ?13
             WHERE id = ?1 AND status = ?14",
            params![
                call.id,
                serde_json::to_string(&call.status)?,
                call.error,
                call.host,
                call.usage.input.map(|n| n as i64),
                call.usage.cache_read.map(|n| n as i64),
                call.usage.cache_write.map(|n| n as i64),
                call.usage.output.map(|n| n as i64),
                call.usage.thinking.map(|n| n as i64),
                call.usage.reported_cost,
                call.calculated_cost,
                call.first_output_ms.map(|n| n as i64),
                call.duration_ms.map(|n| n as i64),
                serde_json::to_string(&AiCallStatus::Pending)?,
            ],
        )?;
        Ok(())
    }

    /// Closes the calls a crash left open. Only for the start of the app, when none can be running.
    pub fn close_open_ai_calls(&self) -> Result<usize, StorageError> {
        let conn = self.lock_conn()?;
        Ok(conn.execute(
            "UPDATE ai_calls SET status = ?1 WHERE status = ?2",
            params![
                serde_json::to_string(&AiCallStatus::CutOff)?,
                serde_json::to_string(&AiCallStatus::Pending)?
            ],
        )?)
    }

    /// The newest calls first.
    pub fn list_ai_calls(
        &self,
        engagement_id: &str,
        limit: usize,
    ) -> Result<Vec<AiCall>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT id, engagement_id, thread_id, run_id, purpose, connection_name, model_name, host,
                 runs_on, status, error, input_tokens, cache_read_tokens, cache_write_tokens,
                 output_tokens, thinking_tokens, reported_cost, calculated_cost, started_at,
                 first_output_ms, duration_ms, level
             FROM ai_calls WHERE engagement_id = ?1
             ORDER BY started_at DESC, rowid DESC LIMIT ?2",
        )?;
        let rows = stmt.query_map(params![engagement_id, limit as i64], |r| {
            let purpose: String = r.get(4)?;
            let runs_on: String = r.get(8)?;
            let status: String = r.get(9)?;
            let started_at: String = r.get(18)?;
            let level: Option<String> = r.get(21)?;
            let count = |index: usize| -> rusqlite::Result<Option<u64>> {
                Ok(r.get::<_, Option<i64>>(index)?.map(|n| n.max(0) as u64))
            };
            let usage = Usage {
                input: count(11)?,
                cache_read: count(12)?,
                cache_write: count(13)?,
                output: count(14)?,
                thinking: count(15)?,
                reported_cost: r.get(16)?,
            };
            let first_output_ms = count(19)?;
            let duration_ms = count(20)?;
            let id = r.get(0)?;
            let engagement_id = r.get(1)?;
            let thread_id = r.get(2)?;
            let run_id = r.get(3)?;
            let connection_name = r.get(5)?;
            let model_name = r.get(6)?;
            let host = r.get(7)?;
            let error = r.get(10)?;
            let calculated_cost = r.get(17)?;
            Ok((|| -> Result<AiCall, StorageError> {
                Ok(AiCall {
                    id,
                    engagement_id,
                    thread_id,
                    run_id,
                    purpose: serde_json::from_str(&purpose)?,
                    connection_name,
                    model_name,
                    host,
                    runs_on: serde_json::from_str(&runs_on)?,
                    level: level.map(|l| serde_json::from_str(&l)).transpose()?,
                    status: serde_json::from_str(&status)?,
                    error,
                    usage,
                    calculated_cost,
                    started_at: DateTime::parse_from_rfc3339(&started_at)?.with_timezone(&Utc),
                    first_output_ms,
                    duration_ms,
                })
            })())
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    /// What the provider counted for a thread's last answer: everything read and written. `None`
    /// when nothing was counted since `since`.
    pub fn last_counted_tokens(
        &self,
        thread_id: &str,
        since: Option<DateTime<Utc>>,
    ) -> Result<Option<u64>, StorageError> {
        let conn = self.lock_conn()?;
        let counted: Option<i64> = conn
            .query_row(
                "SELECT input_tokens + output_tokens FROM ai_calls
                 WHERE thread_id = ?1 AND purpose = ?2 AND started_at > ?3
                   AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                 ORDER BY started_at DESC, rowid DESC LIMIT 1",
                params![
                    thread_id,
                    serde_json::to_string(&AiCallPurpose::Chat)?,
                    since.map(|at| at.to_rfc3339()).unwrap_or_default()
                ],
                |r| r.get(0),
            )
            .optional()?;
        Ok(counted.map(|n| n.max(0) as u64))
    }

    pub fn ai_totals(&self, engagement_id: &str) -> Result<AiTotals, StorageError> {
        let conn = self.lock_conn()?;
        let whole = |r: &rusqlite::Row<'_>, index: usize| -> rusqlite::Result<u64> {
            Ok(r.get::<_, i64>(index)?.max(0) as u64)
        };
        Ok(conn.query_row(
            "SELECT COUNT(*),
                 COUNT(CASE WHEN status IN (?2, ?3) THEN 1 END),
                 TOTAL(COALESCE(reported_cost, calculated_cost)),
                 COUNT(CASE WHEN status <> ?4 AND reported_cost IS NULL
                            AND calculated_cost IS NULL THEN 1 END),
                 COALESCE(SUM(CASE WHEN cache_read_tokens IS NOT NULL THEN input_tokens END), 0),
                 COALESCE(SUM(CASE WHEN input_tokens IS NOT NULL THEN cache_read_tokens END), 0)
             FROM ai_calls WHERE engagement_id = ?1",
            params![
                engagement_id,
                serde_json::to_string(&AiCallStatus::Failed)?,
                serde_json::to_string(&AiCallStatus::CutOff)?,
                serde_json::to_string(&AiCallStatus::Pending)?,
            ],
            |r| {
                Ok(AiTotals {
                    calls: whole(r, 0)?,
                    failed: whole(r, 1)?,
                    cost: r.get(2)?,
                    unknown_costs: whole(r, 3)?,
                    input: whole(r, 4)?,
                    cache_read: whole(r, 5)?,
                })
            },
        )?)
    }

    /// The number of a secret or something personal among those of its kind within an engagement,
    /// given out in order of first use.
    pub fn secret_number(
        &self,
        engagement_id: &str,
        kind: &str,
        fingerprint: &str,
    ) -> Result<u32, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute(
            "INSERT INTO secret_numbers (engagement_id, kind, fingerprint, number)
             SELECT ?1, ?2, ?3, COALESCE(MAX(number), 0) + 1 FROM secret_numbers
             WHERE engagement_id = ?1 AND kind = ?2
             ON CONFLICT(engagement_id, kind, fingerprint) DO NOTHING",
            params![engagement_id, kind, fingerprint],
        )?;
        let number = tx.query_row(
            "SELECT number FROM secret_numbers
             WHERE engagement_id = ?1 AND kind = ?2 AND fingerprint = ?3",
            params![engagement_id, kind, fingerprint],
            |r| r.get(0),
        )?;
        tx.commit()?;
        Ok(number)
    }

    /// What one run of a chat has cost so far, and whether any of it is unknown.
    pub fn run_cost(&self, run_id: &str) -> Result<(f64, bool), StorageError> {
        let conn = self.lock_conn()?;
        Ok(conn.query_row(
            "SELECT COALESCE(SUM(COALESCE(reported_cost, calculated_cost)), 0.0),
                    COUNT(*) > COUNT(COALESCE(reported_cost, calculated_cost))
             FROM ai_calls WHERE run_id = ?1",
            params![run_id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?)
    }

    pub fn set_default_ai_model(
        &self,
        connection_id: &str,
        model_id: &str,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        tx.execute("UPDATE ai_models SET is_default = 0 WHERE is_default = 1", [])?;
        let updated = tx.execute(
            "UPDATE ai_models SET is_default = 1
             WHERE connection_id = ?1 AND model_id = ?2 AND chosen = 1",
            params![connection_id, model_id],
        )?;
        if updated == 0 {
            return Err(StorageError::NotFound(format!("chosen model {model_id}")));
        }
        tx.commit()?;
        Ok(())
    }
}

fn replace_models(
    tx: &Transaction<'_>,
    connection_id: &str,
    models: &[ReportedModel],
) -> Result<(), StorageError> {
    tx.execute(
        "UPDATE ai_models SET available = 0 WHERE connection_id = ?1",
        params![connection_id],
    )?;
    let mut upsert = tx.prepare(
        "INSERT INTO ai_models (connection_id, model_id, reported_json, sort_order)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(connection_id, model_id) DO UPDATE SET
           reported_json = excluded.reported_json,
           sort_order = excluded.sort_order,
           available = 1",
    )?;
    for (index, model) in models.iter().enumerate() {
        upsert.execute(params![
            connection_id,
            model.id,
            serde_json::to_string(model)?,
            index as i64
        ])?;
    }
    tx.execute(
        "DELETE FROM ai_models WHERE connection_id = ?1 AND available = 0 AND chosen = 0",
        params![connection_id],
    )?;
    Ok(())
}

fn map_connection_row(
    r: &rusqlite::Row<'_>,
) -> rusqlite::Result<Result<AiConnection, StorageError>> {
    let id: String = r.get(0)?;
    let name: String = r.get(1)?;
    let kind: String = r.get(2)?;
    let base_url: String = r.get(3)?;
    let format: Option<String> = r.get(4)?;
    let runs_on: String = r.get(5)?;
    let has_key: bool = r.get(6)?;
    let created_at: String = r.get(7)?;
    let models_loaded_at: String = r.get(8)?;
    Ok((|| -> Result<AiConnection, StorageError> {
        Ok(AiConnection {
            id,
            name,
            kind: serde_json::from_str(&kind)?,
            base_url,
            format: format.map(|f| serde_json::from_str(&f)).transpose()?,
            runs_on: serde_json::from_str(&runs_on)?,
            has_key,
            created_at: DateTime::parse_from_rfc3339(&created_at)?.with_timezone(&Utc),
            models_loaded_at: DateTime::parse_from_rfc3339(&models_loaded_at)?.with_timezone(&Utc),
        })
    })())
}
