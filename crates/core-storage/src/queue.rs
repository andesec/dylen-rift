//! What waits, runs and ran in each engagement.

use core_domain::{QueueItem, QueueState, QueueSwitches};
use rusqlite::{params, Connection, OptionalExtension};

use crate::{Storage, StorageError};

impl Storage {
    /// Adds an item at the end. An agent's call that is already there is returned as it is now, so
    /// asking twice never runs it twice.
    pub fn add_queue_item(&self, item: &QueueItem) -> Result<QueueItem, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let known: Option<String> = tx
            .query_row(
                "SELECT item_json FROM queue_items WHERE turn_id = ?1 AND call_id = ?2",
                params![item.turn_id, item.call_id],
                |r| r.get(0),
            )
            .optional()?;
        if let Some(known) = known {
            return Ok(serde_json::from_str(&known)?);
        }
        let position: i64 = tx.query_row(
            "SELECT COALESCE(MAX(position), 0) + 1 FROM queue_items WHERE engagement_id = ?1",
            params![item.engagement_id],
            |r| r.get(0),
        )?;
        let item = QueueItem {
            position,
            ..item.clone()
        };
        tx.execute(
            "INSERT INTO queue_items (id, engagement_id, position, state, turn_id, call_id, item_json)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                item.id,
                item.engagement_id,
                item.position,
                serde_json::to_string(&item.state)?,
                item.turn_id,
                item.call_id,
                serde_json::to_string(&item)?,
            ],
        )?;
        tx.commit()?;
        Ok(item)
    }

    pub fn get_queue_item(&self, id: &str) -> Result<QueueItem, StorageError> {
        let conn = self.lock_conn()?;
        read(&conn, id)?.ok_or_else(|| StorageError::NotFound(format!("queue item {id}")))
    }

    /// Changes an item, but only if it is still in one of the `from` states. Returns it as it is
    /// afterwards, or `None` when something else was quicker.
    pub fn change_queue_item(
        &self,
        id: &str,
        from: &[QueueState],
        change: impl FnOnce(&mut QueueItem),
    ) -> Result<Option<QueueItem>, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let Some(mut item) = read(&tx, id)?.filter(|item| from.contains(&item.state)) else {
            return Ok(None);
        };
        change(&mut item);
        tx.execute(
            "UPDATE queue_items SET position = ?2, state = ?3, item_json = ?4 WHERE id = ?1",
            params![
                id,
                item.position,
                serde_json::to_string(&item.state)?,
                serde_json::to_string(&item)?
            ],
        )?;
        tx.commit()?;
        Ok(Some(item))
    }

    /// Everything that isn't over, in order.
    pub fn open_queue_items(&self, engagement_id: &str) -> Result<Vec<QueueItem>, StorageError> {
        self.queue_items(engagement_id, "IN", "position ASC", usize::MAX)
    }

    /// The latest that are over, newest first.
    pub fn past_queue_items(
        &self,
        engagement_id: &str,
        limit: usize,
    ) -> Result<Vec<QueueItem>, StorageError> {
        self.queue_items(
            engagement_id,
            "NOT IN",
            "json_extract(item_json, '$.finishedAt') DESC",
            limit,
        )
    }

    /// What the calls of one turn became.
    pub fn queue_items_of_turn(&self, turn_id: &str) -> Result<Vec<QueueItem>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare("SELECT item_json FROM queue_items WHERE turn_id = ?1")?;
        let rows = stmt.query_map(params![turn_id], |r| r.get::<_, String>(0))?;
        rows.map(|row| Ok(serde_json::from_str(&row?)?)).collect()
    }

    fn queue_items(
        &self,
        engagement_id: &str,
        among_open: &str,
        order: &str,
        limit: usize,
    ) -> Result<Vec<QueueItem>, StorageError> {
        let open = [
            QueueState::NeedsApproval,
            QueueState::Waiting,
            QueueState::Running,
            QueueState::HeldByHours,
            QueueState::HeldByTarget,
        ]
        .iter()
        .map(|state| Ok(format!("'{}'", serde_json::to_string(state)?)))
        .collect::<Result<Vec<_>, StorageError>>()?
        .join(", ");
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(&format!(
            "SELECT item_json FROM queue_items
             WHERE engagement_id = ?1 AND state {among_open} ({open}) ORDER BY {order} LIMIT ?2"
        ))?;
        let limit = i64::try_from(limit).unwrap_or(i64::MAX);
        let rows = stmt.query_map(params![engagement_id, limit], |r| r.get::<_, String>(0))?;
        rows.map(|row| Ok(serde_json::from_str(&row?)?)).collect()
    }

    pub fn queue_switches(&self, engagement_id: &str) -> Result<QueueSwitches, StorageError> {
        let conn = self.lock_conn()?;
        let json: Option<String> = conn
            .query_row(
                "SELECT switches_json FROM queue_switches WHERE engagement_id = ?1",
                params![engagement_id],
                |r| r.get(0),
            )
            .optional()?;
        Ok(match json {
            Some(json) => serde_json::from_str(&json)?,
            None => QueueSwitches::default(),
        })
    }

    pub fn save_queue_switches(
        &self,
        engagement_id: &str,
        switches: &QueueSwitches,
    ) -> Result<(), StorageError> {
        let conn = self.lock_conn()?;
        conn.execute(
            "INSERT INTO queue_switches (engagement_id, switches_json) VALUES (?1, ?2)
             ON CONFLICT(engagement_id) DO UPDATE SET switches_json = excluded.switches_json",
            params![engagement_id, serde_json::to_string(switches)?],
        )?;
        Ok(())
    }
}

fn read(conn: &Connection, id: &str) -> Result<Option<QueueItem>, StorageError> {
    let json: Option<String> = conn
        .query_row(
            "SELECT item_json FROM queue_items WHERE id = ?1",
            params![id],
            |r| r.get(0),
        )
        .optional()?;
    Ok(json.map(|json| serde_json::from_str(&json)).transpose()?)
}
