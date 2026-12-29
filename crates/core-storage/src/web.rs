//! Web traffic: the list, and what is sealed of each message.

use std::collections::HashSet;

use chrono::{DateTime, Utc};
use core_domain::{HttpPage, HttpRow, Kept, TrafficSource};
use rusqlite::types::Value;
use rusqlite::{params, params_from_iter, OptionalExtension};

use crate::{Storage, StorageError};

/// A message as it is written. `row.answer_kept` is never `SameAs` here: which message had a body
/// first is looked up when reading, because that one can be cleared.
pub struct NewHttpMessage {
    pub row: HttpRow,
    pub details: Vec<u8>,
    /// Names of bodies, for those that have one.
    pub request_body: Option<String>,
    pub answer_body: Option<String>,
}

pub struct NewHttpBody {
    pub name: String,
    pub content: StoredBody,
    /// Space it takes.
    pub bytes: u64,
}

pub enum StoredBody {
    Here(Vec<u8>),
    /// In a file with the name of the body.
    InFile,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct HttpTotals {
    /// The highest number ever given out.
    pub last_id: i64,
    pub messages: u64,
    pub bytes: u64,
}

/// What the user typed to narrow the list. All words have to match.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct HttpFilter(Vec<Word>);

#[derive(Debug, Clone, PartialEq, Eq)]
enum Word {
    Host(String),
    Path(String),
    /// First and last code.
    Status(u16, u16),
    Method(String),
    Run(String),
    From(TrafficSource),
    HostOrPath(String),
}

impl HttpFilter {
    pub fn parse(typed: &str) -> Self {
        Self(typed.split_whitespace().filter_map(Word::parse).collect())
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// The same as the database does, for messages that aren't in it.
    pub fn matches(&self, row: &HttpRow) -> bool {
        self.0.iter().all(|word| match word {
            Word::Host(text) => has(&row.host, text),
            Word::Path(text) => has(&row.path, text),
            Word::Status(first, last) => {
                row.status.is_some_and(|status| (*first..=*last).contains(&status))
            }
            Word::Method(method) => {
                row.method.as_ref().is_some_and(|known| known.eq_ignore_ascii_case(method))
            }
            Word::Run(id) => row.run_id.as_ref() == Some(id),
            Word::From(source) => row.source == *source,
            Word::HostOrPath(text) => has(&row.host, text) || has(&row.path, text),
        })
    }

    /// Adds a condition for each word to `sql`, and what belongs to its question marks to `values`.
    fn add_to(&self, sql: &mut String, values: &mut Vec<Value>) -> Result<(), StorageError> {
        for word in &self.0 {
            sql.push_str(" AND ");
            match word {
                Word::Host(text) => {
                    sql.push_str(r"m.host LIKE ? ESCAPE '\'");
                    values.push(pattern(text));
                }
                Word::Path(text) => {
                    sql.push_str(r"m.path LIKE ? ESCAPE '\'");
                    values.push(pattern(text));
                }
                Word::Status(first, last) => {
                    sql.push_str("m.status BETWEEN ? AND ?");
                    values.push(i64::from(*first).into());
                    values.push(i64::from(*last).into());
                }
                Word::Method(method) => {
                    sql.push_str("m.method = ? COLLATE NOCASE");
                    values.push(method.clone().into());
                }
                Word::Run(id) => {
                    sql.push_str("m.run_id = ?");
                    values.push(id.clone().into());
                }
                Word::From(source) => {
                    sql.push_str("m.source = ?");
                    values.push(serde_json::to_string(source)?.into());
                }
                Word::HostOrPath(text) => {
                    sql.push_str(r"(m.host LIKE ? ESCAPE '\' OR m.path LIKE ? ESCAPE '\')");
                    values.push(pattern(text));
                    values.push(pattern(text));
                }
            }
        }
        Ok(())
    }
}

impl Word {
    /// `None` while there is nothing after the colon yet.
    fn parse(word: &str) -> Option<Self> {
        let known = word.split_once(':').and_then(|(key, value)| {
            let text = value.to_string();
            let key = key.to_ascii_lowercase();
            match key.as_str() {
                "host" | "path" | "status" | "method" | "run" | "from" if value.is_empty() => {
                    Some(None)
                }
                "host" => Some(Some(Self::Host(text))),
                "path" => Some(Some(Self::Path(text))),
                "status" => status(value).map(|(first, last)| Some(Self::Status(first, last))),
                "method" => Some(Some(Self::Method(text))),
                "run" => Some(Some(Self::Run(text))),
                "from" => source(value).map(|source| Some(Self::From(source))),
                _ => None,
            }
        });
        known.unwrap_or_else(|| Some(Self::HostOrPath(word.to_string())))
    }
}

/// `200`, or `4xx` for all that start with 4.
fn status(value: &str) -> Option<(u16, u16)> {
    let group = value.to_ascii_lowercase();
    if let Some(first) = group.strip_suffix("xx") {
        let first: u16 = first.parse().ok().filter(|first| (1..=9).contains(first))?;
        return Some((first * 100, first * 100 + 99));
    }
    value.parse().ok().map(|status| (status, status))
}

fn source(value: &str) -> Option<TrafficSource> {
    match value.to_ascii_lowercase().as_str() {
        "you" => Some(TrafficSource::You),
        "agent" => Some(TrafficSource::Agent),
        "shell" => Some(TrafficSource::Shell),
        "editor" => Some(TrafficSource::Editor),
        "rift" => Some(TrafficSource::Rift),
        _ => None,
    }
}

/// Like `LIKE`, which ignores case for ASCII letters only.
fn has(text: &str, part: &str) -> bool {
    text.to_ascii_lowercase().contains(&part.to_ascii_lowercase())
}

fn pattern(text: &str) -> Value {
    let mut pattern = String::from("%");
    for c in text.chars() {
        if matches!(c, '%' | '_' | '\\') {
            pattern.push('\\');
        }
        pattern.push(c);
    }
    pattern.push('%');
    pattern.into()
}

/// The last one is the first message with the same answer.
const ROW: &str = "m.id, m.at, m.source, m.run_id, m.parent_id, m.login_label, m.encrypted, m.host,
    m.port, m.method, m.path, m.has_query, m.outcome, m.status, m.note, m.content_type, m.size,
    m.took_ms, m.kept, m.kept_id,
    CASE WHEN m.answer_body IS NOT NULL THEN
        (SELECT e.id FROM http_messages e
         WHERE e.engagement_id = m.engagement_id AND e.answer_body = m.answer_body
         ORDER BY e.id LIMIT 1)
    END";

impl Storage {
    /// Writes messages and the bodies that are new, all or nothing.
    pub fn add_http_messages(
        &self,
        engagement_id: &str,
        messages: &[NewHttpMessage],
        bodies: &[NewHttpBody],
    ) -> Result<(), StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        let mut bytes = 0;
        {
            let mut add = tx.prepare_cached(
                "INSERT INTO http_bodies (engagement_id, name, sealed, bytes)
                 VALUES (?1, ?2, ?3, ?4)",
            )?;
            for body in bodies {
                let sealed = match &body.content {
                    StoredBody::Here(sealed) => Some(sealed),
                    StoredBody::InFile => None,
                };
                add.execute(params![engagement_id, body.name, sealed, body.bytes as i64])?;
                bytes += body.bytes;
            }
            let mut add = tx.prepare_cached(
                "INSERT INTO http_messages (
                    engagement_id, id, at, source, run_id, parent_id, login_label, encrypted, host,
                    port, method, path, has_query, outcome, status, note, content_type, size,
                    took_ms, kept, kept_id, request_body, answer_body
                 ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16,
                    ?17, ?18, ?19, ?20, ?21, ?22, ?23)",
            )?;
            let mut add_details = tx.prepare_cached(
                "INSERT INTO http_details (engagement_id, id, sealed) VALUES (?1, ?2, ?3)",
            )?;
            for message in messages {
                let row = &message.row;
                let (kept, kept_id) = match row.answer_kept {
                    Kept::Whole | Kept::SameAs { .. } => ("whole", None),
                    Kept::Shortened => ("shortened", None),
                    Kept::Like { id } => ("like", Some(id)),
                    Kept::LeftOut => ("left_out", None),
                };
                add.execute(params![
                    engagement_id,
                    row.id,
                    row.at.to_rfc3339(),
                    serde_json::to_string(&row.source)?,
                    row.run_id,
                    row.parent_id,
                    row.login_label,
                    row.encrypted,
                    row.host,
                    row.port,
                    row.method,
                    row.path,
                    row.has_query,
                    serde_json::to_string(&row.outcome)?,
                    row.status,
                    row.note,
                    row.content_type,
                    row.size as i64,
                    row.took_ms as i64,
                    kept,
                    kept_id,
                    message.request_body,
                    message.answer_body,
                ])?;
                add_details.execute(params![engagement_id, row.id, message.details])?;
                bytes += message.details.len() as u64;
            }
        }
        let last_id = messages.iter().map(|message| message.row.id).max().unwrap_or(0);
        tx.execute(
            "INSERT INTO http_totals (engagement_id, last_id, messages, bytes)
             VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(engagement_id) DO UPDATE SET
                last_id = MAX(last_id, excluded.last_id),
                messages = messages + excluded.messages,
                bytes = bytes + excluded.bytes",
            params![engagement_id, last_id, messages.len() as i64, bytes as i64],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Remembers that numbers up to `last_id` were given out, for messages that aren't saved.
    pub fn use_http_ids(&self, engagement_id: &str, last_id: i64) -> Result<(), StorageError> {
        self.lock_conn()?.execute(
            "INSERT INTO http_totals (engagement_id, last_id, messages, bytes)
             VALUES (?1, ?2, 0, 0)
             ON CONFLICT(engagement_id) DO UPDATE SET last_id = MAX(last_id, excluded.last_id)",
            params![engagement_id, last_id],
        )?;
        Ok(())
    }

    pub fn http_totals(&self, engagement_id: &str) -> Result<HttpTotals, StorageError> {
        let conn = self.lock_conn()?;
        let totals = conn
            .query_row(
                "SELECT last_id, messages, bytes FROM http_totals WHERE engagement_id = ?1",
                params![engagement_id],
                |r| {
                    Ok(HttpTotals {
                        last_id: r.get(0)?,
                        messages: r.get::<_, i64>(1)? as u64,
                        bytes: r.get::<_, i64>(2)? as u64,
                    })
                },
            )
            .optional()?;
        Ok(totals.unwrap_or_default())
    }

    /// Up to `limit` rows before `before_id`, newest first. With `below`, everything from that
    /// number on is left out, also from the counts.
    pub fn http_page(
        &self,
        engagement_id: &str,
        filter: &HttpFilter,
        below: Option<i64>,
        before_id: Option<i64>,
        limit: usize,
    ) -> Result<HttpPage, StorageError> {
        let conn = self.lock_conn()?;
        let below = below.unwrap_or(i64::MAX);
        let total: i64 = conn.query_row(
            "SELECT COUNT(*) FROM http_messages WHERE engagement_id = ?1 AND id < ?2",
            params![engagement_id, below],
            |r| r.get(0),
        )?;

        let mut conditions = String::from("m.engagement_id = ? AND m.id < ?");
        let mut words = Vec::new();
        filter.add_to(&mut conditions, &mut words)?;
        let values = |before: i64| -> Vec<Value> {
            [Value::from(engagement_id.to_string()), before.into()]
                .into_iter()
                .chain(words.iter().cloned())
                .collect()
        };
        let matching: i64 = if filter.is_empty() {
            total
        } else {
            conn.query_row(
                &format!("SELECT COUNT(*) FROM http_messages m WHERE {conditions}"),
                params_from_iter(values(below)),
                |r| r.get(0),
            )?
        };

        let mut stmt = conn.prepare(&format!(
            "SELECT {ROW} FROM http_messages m WHERE {conditions} ORDER BY m.id DESC LIMIT ?"
        ))?;
        let mut values = values(before_id.unwrap_or(i64::MAX).min(below));
        values.push(i64::try_from(limit).unwrap_or(i64::MAX).into());
        let rows = stmt.query_map(params_from_iter(values), map_row)?;
        let rows = rows
            .map(|row| -> Result<HttpRow, StorageError> { row? })
            .collect::<Result<Vec<_>, _>>()?;
        Ok(HttpPage {
            rows,
            matching: matching as u64,
            total: total as u64,
        })
    }

    pub fn http_row(&self, engagement_id: &str, id: i64) -> Result<Option<HttpRow>, StorageError> {
        let conn = self.lock_conn()?;
        conn.query_row(
            &format!("SELECT {ROW} FROM http_messages m WHERE m.engagement_id = ?1 AND m.id = ?2"),
            params![engagement_id, id],
            map_row,
        )
        .optional()?
        .transpose()
    }

    pub fn http_details(
        &self,
        engagement_id: &str,
        id: i64,
    ) -> Result<Option<Vec<u8>>, StorageError> {
        let conn = self.lock_conn()?;
        Ok(conn
            .query_row(
                "SELECT sealed FROM http_details WHERE engagement_id = ?1 AND id = ?2",
                params![engagement_id, id],
                |r| r.get(0),
            )
            .optional()?)
    }

    pub fn has_http_body(&self, engagement_id: &str, name: &str) -> Result<bool, StorageError> {
        let conn = self.lock_conn()?;
        Ok(conn
            .query_row(
                "SELECT 1 FROM http_bodies WHERE engagement_id = ?1 AND name = ?2",
                params![engagement_id, name],
                |_| Ok(()),
            )
            .optional()?
            .is_some())
    }

    pub fn http_body(
        &self,
        engagement_id: &str,
        name: &str,
    ) -> Result<Option<StoredBody>, StorageError> {
        let conn = self.lock_conn()?;
        let found: Option<Option<Vec<u8>>> = conn
            .query_row(
                "SELECT sealed FROM http_bodies WHERE engagement_id = ?1 AND name = ?2",
                params![engagement_id, name],
                |r| r.get(0),
            )
            .optional()?;
        Ok(found.map(|sealed| sealed.map_or(StoredBody::InFile, StoredBody::Here)))
    }

    /// The names of all bodies that are in files.
    pub fn http_files(&self, engagement_id: &str) -> Result<HashSet<String>, StorageError> {
        let conn = self.lock_conn()?;
        let mut stmt = conn.prepare(
            "SELECT name FROM http_bodies WHERE engagement_id = ?1 AND sealed IS NULL",
        )?;
        let names = stmt.query_map(params![engagement_id], |r| r.get::<_, String>(0))?;
        Ok(names.collect::<Result<HashSet<_>, _>>()?)
    }

    /// Removes everything, or what belongs to one run. Bodies that other messages still use stay.
    /// Returns the names of those whose files can go now.
    pub fn clear_http_messages(
        &self,
        engagement_id: &str,
        run_id: Option<&str>,
    ) -> Result<Vec<String>, StorageError> {
        let mut conn = self.lock_conn()?;
        let tx = conn.transaction()?;
        match run_id {
            Some(run_id) => tx.execute(
                "DELETE FROM http_messages WHERE engagement_id = ?1 AND run_id = ?2",
                params![engagement_id, run_id],
            )?,
            None => tx.execute(
                "DELETE FROM http_messages WHERE engagement_id = ?1",
                params![engagement_id],
            )?,
        };
        let mut files = Vec::new();
        {
            let mut stmt = tx.prepare(
                "DELETE FROM http_bodies WHERE engagement_id = ?1
                 AND NOT EXISTS (SELECT 1 FROM http_messages m
                    WHERE m.engagement_id = ?1 AND m.request_body = http_bodies.name)
                 AND NOT EXISTS (SELECT 1 FROM http_messages m
                    WHERE m.engagement_id = ?1 AND m.answer_body = http_bodies.name)
                 RETURNING name, sealed IS NULL",
            )?;
            let gone = stmt.query_map(params![engagement_id], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, bool>(1)?))
            })?;
            for body in gone {
                let (name, in_file) = body?;
                if in_file {
                    files.push(name);
                }
            }
        }
        tx.execute(
            "UPDATE http_totals SET
                messages = (SELECT COUNT(*) FROM http_messages WHERE engagement_id = ?1),
                bytes = (SELECT COALESCE(SUM(bytes), 0) FROM http_bodies WHERE engagement_id = ?1)
                    + (SELECT COALESCE(SUM(LENGTH(sealed)), 0) FROM http_details
                       WHERE engagement_id = ?1)
             WHERE engagement_id = ?1",
            params![engagement_id],
        )?;
        tx.commit()?;
        Ok(files)
    }
}

fn map_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Result<HttpRow, StorageError>> {
    let id: i64 = r.get(0)?;
    let at: String = r.get(1)?;
    let source: String = r.get(2)?;
    let outcome: String = r.get(12)?;
    let kept: String = r.get(18)?;
    let kept_id: Option<i64> = r.get(19)?;
    let first_with_it: Option<i64> = r.get(20)?;
    let answer_kept = match (kept.as_str(), kept_id, first_with_it) {
        ("whole", _, Some(first)) if first != id => Kept::SameAs { id: first },
        ("whole", _, _) => Kept::Whole,
        ("shortened", _, _) => Kept::Shortened,
        ("like", Some(id), _) => Kept::Like { id },
        _ => Kept::LeftOut,
    };
    let (run_id, parent_id, login_label) = (r.get(3)?, r.get(4)?, r.get(5)?);
    let (encrypted, host, port, method) = (r.get(6)?, r.get(7)?, r.get(8)?, r.get(9)?);
    let (path, has_query, status, note) = (r.get(10)?, r.get(11)?, r.get(13)?, r.get(14)?);
    let content_type = r.get(15)?;
    let size = r.get::<_, i64>(16)? as u64;
    let took_ms = r.get::<_, i64>(17)? as u64;
    let row = || -> Result<HttpRow, StorageError> {
        Ok(HttpRow {
            id,
            at: DateTime::parse_from_rfc3339(&at)?.with_timezone(&Utc),
            source: serde_json::from_str(&source)?,
            run_id,
            parent_id,
            login_label,
            encrypted,
            host,
            port,
            method,
            path,
            has_query,
            outcome: serde_json::from_str(&outcome)?,
            status,
            note,
            content_type,
            size,
            took_ms,
            answer_kept,
        })
    };
    Ok(row())
}

#[cfg(test)]
mod tests {
    use super::*;
    use core_domain::{
        AutonomyMode, ContainerIsolationMode, Engagement, EngagementPreset, HttpOutcome,
        ScopePolicy,
    };

    fn storage() -> (Storage, String) {
        let storage = Storage::open_in_memory().unwrap();
        let (id, slug) = Engagement::generate_id_and_slug();
        let now = Utc::now();
        storage
            .create_engagement(&Engagement {
                id: id.clone(),
                slug,
                name: "Shop".into(),
                preset: EngagementPreset::WebAppApi,
                focus_goals: String::new(),
                container_mode: ContainerIsolationMode::Shared,
                autonomy_mode: AutonomyMode::CoPilot,
                scope: ScopePolicy::default(),
                created_at: now,
                updated_at: now,
            })
            .unwrap();
        (storage, id)
    }

    fn message(id: i64, path: &str, status: u16, run: Option<&str>) -> NewHttpMessage {
        NewHttpMessage {
            row: HttpRow {
                id,
                at: Utc::now(),
                source: if run.is_some() { TrafficSource::Agent } else { TrafficSource::Shell },
                run_id: run.map(str::to_string),
                parent_id: None,
                login_label: None,
                encrypted: true,
                host: "shop.example".into(),
                port: 443,
                method: Some("GET".into()),
                path: path.into(),
                has_query: false,
                outcome: HttpOutcome::Answered,
                status: Some(status),
                note: None,
                content_type: None,
                size: 3,
                took_ms: 5,
                answer_kept: Kept::Whole,
            },
            details: vec![1, 2, 3],
            request_body: None,
            answer_body: None,
        }
    }

    #[test]
    fn the_database_and_the_filter_itself_agree() {
        let (storage, engagement) = storage();
        let messages = [
            message(1, "/api/orders", 200, Some("run-1")),
            message(2, "/API/100%_done", 404, Some("run-2")),
            message(3, "/apiX100Xdone", 418, None),
        ];
        storage.add_http_messages(&engagement, &messages, &[]).unwrap();
        for (typed, expected) in [
            ("", vec![3, 2, 1]),
            ("/api", vec![3, 2, 1]),
            ("path:100%_", vec![2]),
            ("status:4xx", vec![3, 2]),
            ("status:4xx run:run-2", vec![2]),
            ("method:get from:shell", vec![3]),
            ("HOST:Shop status:", vec![3, 2, 1]),
            ("status:abc", vec![]),
            ("' OR 1=1", vec![]),
        ] {
            let filter = HttpFilter::parse(typed);
            let page = storage.http_page(&engagement, &filter, None, None, 10).unwrap();
            let ids: Vec<i64> = page.rows.iter().map(|row| row.id).collect();
            assert_eq!(ids, expected, "{typed}");
            assert_eq!((page.matching, page.total), (expected.len() as u64, 3), "{typed}");
            let own: Vec<i64> = messages
                .iter()
                .rev()
                .filter(|message| filter.matches(&message.row))
                .map(|message| message.row.id)
                .collect();
            assert_eq!(own, expected, "{typed}");
        }
        let all = HttpFilter::default();
        let next = storage.http_page(&engagement, &all, None, Some(3), 1).unwrap();
        assert_eq!((next.rows[0].id, next.total), (2, 3));
    }

    #[test]
    fn clearing_a_run_keeps_shared_bodies_and_numbers() {
        let (storage, engagement) = storage();
        let body = |name: &str| NewHttpBody {
            name: name.into(),
            content: StoredBody::InFile,
            bytes: 10,
        };
        let mut messages = [
            message(1, "/a", 200, Some("run-1")),
            message(2, "/b", 200, Some("run-1")),
            message(3, "/c", 200, None),
        ];
        messages[0].answer_body = Some("shared".into());
        messages[1].answer_body = Some("alone".into());
        messages[2].answer_body = Some("shared".into());
        storage
            .add_http_messages(&engagement, &messages, &[body("shared"), body("alone")])
            .unwrap();
        let kept = |id| storage.http_row(&engagement, id).unwrap().unwrap().answer_kept;
        assert_eq!(kept(3), Kept::SameAs { id: 1 });

        assert_eq!(storage.clear_http_messages(&engagement, Some("run-1")).unwrap(), ["alone"]);
        assert!(storage.http_body(&engagement, "shared").unwrap().is_some());
        assert_eq!(kept(3), Kept::Whole);
        assert_eq!(storage.clear_http_messages(&engagement, None).unwrap(), ["shared"]);
        let totals = storage.http_totals(&engagement).unwrap();
        assert_eq!(totals, HttpTotals { last_id: 3, messages: 0, bytes: 0 });
    }
}
