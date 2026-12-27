//! Chat threads, their turns, and the summaries that shorten long ones.

use chrono::{DateTime, Utc};
use core_domain::{ChatThread, ChatTurn, ThreadCheckpoint, TurnStatus};
use rusqlite::{params, OptionalExtension};

use crate::{Storage, StorageError};

const THREAD_COLUMNS: &str = "id, engagement_id, parent_thread_id, title, connection_id, model_id,
    cache_key, context_text, told_scope, created_at, updated_at, level";
const TURN_COLUMNS: &str = "id, thread_id, seq, role, status, content, parts_json, mentions_json,
    model, notice, created_at";

impl Storage {
    /// The most recently used thread first.
    pub fn list_chat_threads(&self, engagement_id: &str) -> Result<Vec<ChatThread>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(&format!(
            "SELECT {THREAD_COLUMNS} FROM threads WHERE engagement_id = ?1 ORDER BY updated_at DESC"
        ))?;
        let rows = stmt.query_map(params![engagement_id], map_thread_row)?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    pub fn get_chat_thread(&self, thread_id: &str) -> Result<ChatThread, StorageError> {
        let conn = self.lock_conn()?;
        conn.query_row(
            &format!("SELECT {THREAD_COLUMNS} FROM threads WHERE id = ?1"),
            params![thread_id],
            map_thread_row,
        )
        .optional()?
        .unwrap_or_else(|| Err(StorageError::NotFound(format!("thread {thread_id}"))))
    }

    /// Saves a thread. The parts that must not change after it started are only written once.
    pub fn save_chat_thread(&self, thread: &ChatThread) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        insert_thread(&conn, thread)
    }

    pub fn delete_chat_thread(&self, thread_id: &str) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute("DELETE FROM threads WHERE id = ?1", params![thread_id])?;
        Ok(())
    }

    /// Copies a thread up to and including `upto_seq`. A copy, so either can be deleted.
    pub fn fork_chat_thread(
        &self,
        source_id: &str,
        fork: &ChatThread,
        upto_seq: i64,
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        insert_thread(&tx, fork)?;
        tx.execute(
            "INSERT INTO turns (id, thread_id, seq, role, status, content, parts_json, mentions_json,
                 model, notice, created_at)
             SELECT lower(hex(randomblob(16))), ?2, seq, role, status, content, parts_json,
                 mentions_json, model, notice, created_at
             FROM turns WHERE thread_id = ?1 AND seq <= ?3 AND status <> ?4",
            params![
                source_id,
                fork.id,
                upto_seq,
                serde_json::to_string(&TurnStatus::Streaming)?
            ],
        )?;
        tx.execute(
            "INSERT INTO thread_checkpoints (thread_id, upto_seq, made_at_seq, summary, created_at)
             SELECT ?2, upto_seq, made_at_seq, summary, created_at
             FROM thread_checkpoints WHERE thread_id = ?1 AND upto_seq <= ?3",
            params![source_id, fork.id, upto_seq],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn list_chat_turns(&self, thread_id: &str) -> Result<Vec<ChatTurn>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(&format!(
            "SELECT {TURN_COLUMNS} FROM turns WHERE thread_id = ?1 ORDER BY seq ASC"
        ))?;
        let rows = stmt.query_map(params![thread_id], |r| {
            let role: String = r.get(3)?;
            let status: String = r.get(4)?;
            let mentions: String = r.get(7)?;
            let created_at: String = r.get(10)?;
            let id = r.get(0)?;
            let thread_id = r.get(1)?;
            let seq = r.get(2)?;
            let content = r.get(5)?;
            let parts_json = r.get(6)?;
            let model = r.get(8)?;
            let notice = r.get(9)?;
            Ok((|| -> Result<ChatTurn, StorageError> {
                Ok(ChatTurn {
                    id,
                    thread_id,
                    seq,
                    role: serde_json::from_str(&role)?,
                    status: serde_json::from_str(&status)?,
                    content,
                    parts_json,
                    mentions: serde_json::from_str(&mentions)?,
                    model,
                    notice,
                    created_at: DateTime::parse_from_rfc3339(&created_at)?.with_timezone(&Utc),
                })
            })())
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row??);
        }
        Ok(out)
    }

    /// Adds a turn at the end of its thread and returns it with its place.
    pub fn add_chat_turn(&self, turn: &ChatTurn) -> Result<ChatTurn, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let turn = insert_turn(&tx, turn)?;
        tx.commit()?;
        Ok(turn)
    }

    /// Saves a thread together with the user's next message in it.
    pub fn add_chat_message(
        &self,
        thread: &ChatThread,
        turn: &ChatTurn,
    ) -> Result<ChatTurn, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        insert_thread(&tx, thread)?;
        let turn = insert_turn(&tx, turn)?;
        tx.commit()?;
        Ok(turn)
    }

    /// Writes a turn's text, state and notice. Its place and author stay.
    pub fn update_chat_turns(&self, turns: &[ChatTurn]) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        for turn in turns {
            tx.execute(
                "UPDATE turns SET status = ?2, content = ?3, parts_json = ?4, notice = ?5
                 WHERE id = ?1",
                params![
                    turn.id,
                    serde_json::to_string(&turn.status)?,
                    turn.content,
                    turn.parts_json,
                    turn.notice,
                ],
            )?;
        }
        tx.commit()?;
        Ok(())
    }

    /// Marks answers a crash or quit left unfinished. Only for the start of the app.
    pub fn close_open_chat_turns(&self) -> Result<usize, StorageError> {
        let conn = self.lock_conn()?;
        Ok(conn.execute(
            "UPDATE turns SET status = ?1 WHERE status = ?2",
            params![
                serde_json::to_string(&TurnStatus::CutOff)?,
                serde_json::to_string(&TurnStatus::Streaming)?
            ],
        )?)
    }

    pub fn latest_checkpoint(
        &self,
        thread_id: &str,
    ) -> Result<Option<ThreadCheckpoint>, StorageError> {
        let conn = self.lock_conn()?;
        let row = conn
            .query_row(
                "SELECT upto_seq, made_at_seq, summary, created_at FROM thread_checkpoints
                 WHERE thread_id = ?1 ORDER BY upto_seq DESC LIMIT 1",
                params![thread_id],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                    ))
                },
            )
            .optional()?;
        let Some((upto_seq, made_at_seq, summary, created_at)) = row else {
            return Ok(None);
        };
        Ok(Some(ThreadCheckpoint {
            thread_id: thread_id.to_string(),
            upto_seq,
            made_at_seq,
            summary,
            created_at: DateTime::parse_from_rfc3339(&created_at)?.with_timezone(&Utc),
        }))
    }

    pub fn save_checkpoint(&self, checkpoint: &ThreadCheckpoint) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute(
            "INSERT INTO thread_checkpoints (thread_id, upto_seq, made_at_seq, summary, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(thread_id, upto_seq) DO UPDATE SET
               made_at_seq = excluded.made_at_seq,
               summary = excluded.summary",
            params![
                checkpoint.thread_id,
                checkpoint.upto_seq,
                checkpoint.made_at_seq,
                checkpoint.summary,
                checkpoint.created_at.to_rfc3339(),
            ],
        )?;
        Ok(())
    }
}

fn insert_thread(conn: &rusqlite::Connection, thread: &ChatThread) -> Result<(), StorageError> {
    conn.execute(
        &format!(
            "INSERT INTO threads ({THREAD_COLUMNS})
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)
             ON CONFLICT(id) DO UPDATE SET
               title = excluded.title,
               connection_id = excluded.connection_id,
               model_id = excluded.model_id,
               level = excluded.level,
               told_scope = excluded.told_scope,
               updated_at = excluded.updated_at"
        ),
        params![
            thread.id,
            thread.engagement_id,
            thread.parent_thread_id,
            thread.title,
            thread.connection_id,
            thread.model_id,
            thread.cache_key,
            thread.context_text,
            thread.told_scope,
            thread.created_at.to_rfc3339(),
            thread.updated_at.to_rfc3339(),
            thread.level.map(|l| serde_json::to_string(&l)).transpose()?,
        ],
    )?;
    Ok(())
}

fn map_thread_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<ChatThread, StorageError>> {
    let id = r.get(0)?;
    let engagement_id = r.get(1)?;
    let parent_thread_id = r.get(2)?;
    let title = r.get(3)?;
    let connection_id = r.get(4)?;
    let model_id = r.get(5)?;
    let cache_key = r.get(6)?;
    let context_text = r.get(7)?;
    let told_scope = r.get(8)?;
    let created_at: String = r.get(9)?;
    let updated_at: String = r.get(10)?;
    let level: Option<String> = r.get(11)?;
    Ok((|| -> Result<ChatThread, StorageError> {
        Ok(ChatThread {
            id,
            engagement_id,
            parent_thread_id,
            title,
            connection_id,
            model_id,
            level: level.map(|l| serde_json::from_str(&l)).transpose()?,
            cache_key,
            context_text,
            told_scope,
            created_at: DateTime::parse_from_rfc3339(&created_at)?.with_timezone(&Utc),
            updated_at: DateTime::parse_from_rfc3339(&updated_at)?.with_timezone(&Utc),
        })
    })())
}

/// A turn that is already there is left as it is, so sending the same message twice adds it once.
fn insert_turn(tx: &rusqlite::Transaction<'_>, turn: &ChatTurn) -> Result<ChatTurn, StorageError> {
    let known: Option<i64> = tx
        .query_row("SELECT seq FROM turns WHERE id = ?1", params![turn.id], |r| r.get(0))
        .optional()?;
    if let Some(seq) = known {
        return Ok(ChatTurn { seq, ..turn.clone() });
    }
    let seq: i64 = tx.query_row(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE thread_id = ?1",
        params![turn.thread_id],
        |r| r.get(0),
    )?;
    tx.execute(
        &format!(
            "INSERT INTO turns ({TURN_COLUMNS})
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)"
        ),
        params![
            turn.id,
            turn.thread_id,
            seq,
            serde_json::to_string(&turn.role)?,
            serde_json::to_string(&turn.status)?,
            turn.content,
            turn.parts_json,
            serde_json::to_string(&turn.mentions)?,
            turn.model,
            turn.notice,
            turn.created_at.to_rfc3339(),
        ],
    )?;
    tx.execute(
        "UPDATE threads SET updated_at = ?2 WHERE id = ?1",
        params![turn.thread_id, Utc::now().to_rfc3339()],
    )?;
    Ok(ChatTurn { seq, ..turn.clone() })
}
