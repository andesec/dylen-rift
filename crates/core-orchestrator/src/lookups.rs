//! What a model may read about the engagement. Nothing here changes anything or contacts a target.
//!
//! The engagement comes from the thread, never from the model, so a lookup can't reach another one.

use core_ai::ToolDefinition;
use core_domain::{
    Asset, AssetKind, BodyKind, Engagement, EngagementPreset, HttpMessage, HttpOutcome, HttpRow, HttpText,
    Kept, PlanCheckStatus, ScopePolicy, TerminalCommandBlock, TrafficSource,
};
use core_storage::{Storage, StorageError};
use futures_util::future::BoxFuture;
use serde::Deserialize;
use serde_json::Value;
use uuid::Uuid;

use crate::requests::SavedTraffic;

const DEFINITIONS: &str = include_str!("../../../prompts/lookups.json");

const ASSETS_PER_PAGE: usize = 100;
const COMMANDS_PER_PAGE: usize = 50;
const REQUESTS_PER_PAGE: usize = 50;
const LINES_PER_PAGE: usize = 200;
const CHARS_PER_PAGE: usize = 16_000;
const FACTS_CHARS: usize = 300;

/// Reads a file from the engagement's own workspace.
pub trait WorkspaceFiles: Send + Sync {
    /// The error is written for the user and the model.
    fn read<'a>(
        &'a self,
        engagement: &'a Engagement,
        relative_path: &'a str,
    ) -> BoxFuture<'a, Result<Vec<u8>, String>>;
}

pub struct Lookup {
    /// For the model.
    pub content: String,
    /// For the user: what was read.
    pub summary: String,
    pub is_error: bool,
}

/// Something the user attached to a message.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Mention {
    Plan,
    Command { id: String },
    Asset { name: String },
    File { name: String },
    Request { id: i64 },
}

pub fn definitions() -> Vec<ToolDefinition> {
    serde_json::from_str(DEFINITIONS).expect("the lookup definitions are valid")
}

#[derive(Default, Deserialize)]
struct ListArgs {
    kind: Option<AssetKind>,
    search: Option<String>,
    #[serde(default)]
    offset: usize,
}

#[derive(Deserialize)]
struct CommandArgs {
    id: String,
    start_line: Option<usize>,
}

#[derive(Deserialize)]
struct FileArgs {
    name: String,
    start_line: Option<usize>,
}

#[derive(Deserialize)]
struct RequestsArgs {
    filter: Option<String>,
    before: Option<i64>,
}

#[derive(Deserialize)]
struct RequestArgs {
    id: i64,
    #[serde(default)]
    part: Side,
    start_line: Option<usize>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Side {
    Request,
    #[default]
    Answer,
}

pub struct Lookups<'a> {
    pub storage: &'a Storage,
    pub files: &'a dyn WorkspaceFiles,
    pub traffic: &'a dyn SavedTraffic,
    pub engagement: &'a Engagement,
    /// Hides secrets, in what the user or the agent wrote themselves.
    pub hide_secrets: &'a (dyn Fn(&str) -> Result<String, String> + Send + Sync),
    /// Hides secrets and personal data. Applied before anything is cut to size: half a password
    /// isn't recognized as one anymore, and would be sent.
    pub hide: &'a (dyn Fn(&str) -> Result<String, String> + Send + Sync),
}

impl Lookups<'_> {
    pub async fn run(&self, name: &str, arguments: &str) -> Lookup {
        let result = match name {
            "list_assets" => self.with(arguments, |args| self.list_assets(args)),
            "list_commands" => self.with(arguments, |args: ListArgs| self.list_commands(args.offset)),
            "read_command_output" => self.with(arguments, |args: CommandArgs| {
                self.command_output(&args.id, args.start_line.unwrap_or(1))
            }),
            "read_file" => match parse::<FileArgs>(arguments) {
                Ok(args) => self.file(&args.name, args.start_line.unwrap_or(1)).await,
                Err(err) => Err(err),
            },
            "list_requests" => match parse::<RequestsArgs>(arguments) {
                Ok(args) => self.requests(args).await,
                Err(err) => Err(err),
            },
            "read_request" => match parse::<RequestArgs>(arguments) {
                Ok(args) => self.request(args.id, args.part, args.start_line.unwrap_or(1)).await,
                Err(err) => Err(err),
            },
            "read_plan" => self.plan(),
            "read_scope" => Ok((
                wrap("scope", &describe_scope(&self.engagement.scope)),
                "Read the scope".to_string(),
            )),
            _ => {
                let known: Vec<String> = crate::actions::definitions()
                    .into_iter()
                    .map(|definition| definition.name)
                    .collect();
                Err(format!(
                    "There is nothing called {name}. Available: {}.",
                    known.join(", ")
                ))
            }
        };
        match result {
            Ok((content, summary)) => Lookup {
                content,
                summary,
                is_error: false,
            },
            Err(reason) => Lookup {
                summary: "Couldn't look that up".to_string(),
                content: reason,
                is_error: true,
            },
        }
    }

    /// Turns something the user attached into a labelled block, with the name to show for it.
    pub async fn mention(&self, mention: &Mention) -> Result<(String, String), String> {
        match mention {
            Mention::Plan => Ok((self.plan()?.0, "Plan".into())),
            Mention::Command { id } => {
                let command = self.command(id)?;
                let label = one_line(&(self.hide)(&command.command)?, 60);
                Ok((self.command_output(id, 1)?.0, label))
            }
            Mention::Asset { name } => {
                let assets = self.storage.list_assets(&self.engagement.id, None).map_err(failed)?;
                let found: Vec<String> = assets
                    .iter()
                    .filter(|a| &a.name == name && a.kind != AssetKind::UploadedFile)
                    .map(|asset| self.asset_line(asset))
                    .collect::<Result<_, _>>()?;
                if found.is_empty() {
                    return Err(format!("{name} is no longer saved in this engagement."));
                }
                Ok((wrap("discovered", &found.join("\n")), name.clone()))
            }
            Mention::File { name } => Ok((self.file(name, 1).await?.0, name.clone())),
            Mention::Request { id } => {
                let message = self.traffic.read(&self.engagement.id, *id).await?;
                let request = self.side(&message, Side::Request, 1)?;
                let answer = self.side(&message, Side::Answer, 1)?;
                let row = &message.row;
                let method = row.method.as_deref().unwrap_or("Connection");
                let label = (self.hide)(&format!("{method} {} (#{id})", row.path))?;
                Ok((format!("{request}\n{answer}"), one_line(&label, 80)))
            }
        }
    }

    fn with<T: for<'de> Deserialize<'de>>(
        &self,
        arguments: &str,
        look: impl FnOnce(T) -> Result<(String, String), String>,
    ) -> Result<(String, String), String> {
        look(parse(arguments)?)
    }

    fn list_assets(&self, args: ListArgs) -> Result<(String, String), String> {
        let wanted = args.search.unwrap_or_default().to_lowercase();
        let mut found = self
            .storage
            .list_assets(&self.engagement.id, args.kind)
            .map_err(failed)?;
        found.retain(|asset| {
            asset.name.to_lowercase().contains(&wanted)
                || asset.metadata_json.to_lowercase().contains(&wanted)
        });
        found.sort_by(|a, b| (kind_name(a.kind), &a.name).cmp(&(kind_name(b.kind), &b.name)));
        if found.is_empty() {
            return Ok((
                "Nothing saved matches this. That says nothing about what exists on the target."
                    .into(),
                "Found nothing saved".into(),
            ));
        }
        let count = |kind| found.iter().filter(|a| a.kind == kind).count();
        let summary = [
            (count(AssetKind::Host), "host"),
            (count(AssetKind::Endpoint), "endpoint"),
            (count(AssetKind::Service), "service"),
            (count(AssetKind::UploadedFile), "file"),
        ]
        .iter()
        .filter(|(count, _)| *count > 0)
        .map(|(count, noun)| plural(*count, noun))
        .collect::<Vec<_>>();
        let page: Vec<String> = found
            .iter()
            .skip(args.offset)
            .take(ASSETS_PER_PAGE)
            .map(|asset| self.asset_line(asset))
            .collect::<Result<_, _>>()?;
        let shown = args.offset + page.len();
        let more = if shown < found.len() {
            format!("\n{} more. Continue with offset {shown}.", found.len() - shown)
        } else {
            String::new()
        };
        Ok((
            format!("{} saved.\n{}{more}", found.len(), wrap("discovered", &page.join("\n"))),
            format!("Read {}", joined(&summary)),
        ))
    }

    fn asset_line(&self, asset: &Asset) -> Result<String, String> {
        let name = one_line(&(self.hide)(&asset.name)?, 500);
        let line = format!("{} | {name}", kind_name(asset.kind));
        let facts = one_line(&(self.hide)(&asset_facts(asset))?, FACTS_CHARS);
        Ok(if facts.is_empty() {
            line
        } else {
            format!("{line} | {facts}")
        })
    }

    fn list_commands(&self, offset: usize) -> Result<(String, String), String> {
        let (commands, total) = self
            .storage
            .page_terminal_blocks(&self.engagement.id, COMMANDS_PER_PAGE, offset)
            .map_err(failed)?;
        if total == 0 {
            return Ok((
                "No commands have been run in this engagement yet.".into(),
                "Found no commands".into(),
            ));
        }
        let page: Vec<String> = commands
            .iter()
            .map(|c| {
                Ok(format!(
                    "id {} | {} | {} | {} | {}",
                    c.id,
                    c.started_at.format("%Y-%m-%d %H:%M UTC"),
                    result_of(c),
                    plural(c.output_scrubbed.lines().count(), "line"),
                    one_line(&(self.hide)(&c.command)?, 300)
                ))
            })
            .collect::<Result<_, String>>()?;
        let shown = offset + page.len();
        let more = if !page.is_empty() && shown < total {
            format!("\n{} older. Continue with offset {shown}.", total - shown)
        } else {
            String::new()
        };
        Ok((
            format!("{}{more}", wrap("commands", &page.join("\n"))),
            format!("Read the list of {}", plural(total, "command")),
        ))
    }

    fn command(&self, id: &str) -> Result<TerminalCommandBlock, String> {
        self.storage
            .get_terminal_block(&self.engagement.id, id)
            .map_err(|err| match err {
                StorageError::NotFound(_) => {
                    "This engagement has no command with that ID. list_commands shows the IDs."
                        .to_string()
                }
                other => failed(other),
            })
    }

    fn command_output(&self, id: &str, start_line: usize) -> Result<(String, String), String> {
        let command = self.command(id)?;
        let line = (self.hide)(&command.command)?;
        let head = format!("$ {line}\n({})", result_of(&command));
        let (page, note) = page_of(&(self.hide)(&command.output_scrubbed)?, start_line);
        let text = if page.is_empty() {
            format!("{head}\n(no output)")
        } else {
            format!("{head}\n{page}")
        };
        Ok((
            format!("{}{note}", wrap("terminal", &text)),
            format!("Read the output of {}", one_line(&line, 80)),
        ))
    }

    async fn file(&self, name: &str, start_line: usize) -> Result<(String, String), String> {
        let files = self
            .storage
            .list_assets(&self.engagement.id, Some(AssetKind::UploadedFile))
            .map_err(failed)?;
        let file = files
            .iter()
            .find(|f| f.name == name)
            .ok_or("This engagement has no uploaded file with that name. list_assets shows them.")?;
        let facts: Value = serde_json::from_str(&file.metadata_json).unwrap_or(Value::Null);
        let path = facts["relative_path"]
            .as_str()
            .ok_or("Rift doesn't know where that file is.")?;
        let bytes = self.files.read(self.engagement, path).await?;
        let text = String::from_utf8(bytes)
            .ok()
            .filter(|text| !text.contains('\0'))
            .ok_or("That file isn't text, so it can't be read here.")?;
        let (page, note) = page_of(&(self.hide)(&text)?, start_line);
        Ok((
            format!("{}{note}", wrap(&format!("file {name}"), &page)),
            format!("Read the file {name}"),
        ))
    }

    async fn requests(&self, args: RequestsArgs) -> Result<(String, String), String> {
        let filter = args.filter.unwrap_or_default();
        let page = self
            .traffic
            .list(&self.engagement.id, &filter, args.before, REQUESTS_PER_PAGE)
            .await?;
        if page.rows.is_empty() {
            let text = if page.total == 0 {
                "No web requests are saved in this engagement yet."
            } else {
                "No saved request matches this. Try fewer words in the filter."
            };
            return Ok((text.into(), "Found no requests".into()));
        }
        let lines: Vec<String> =
            page.rows.iter().map(|row| (self.hide)(&row_line(row))).collect::<Result<_, _>>()?;
        let more = match page.rows.last() {
            Some(last) if page.rows.len() == REQUESTS_PER_PAGE => {
                format!("\nThere may be older ones. Continue with before {}.", last.id)
            }
            _ => String::new(),
        };
        Ok((
            format!(
                "{} match, newest first.\n{}{more}",
                page.matching,
                wrap("requests", &lines.join("\n"))
            ),
            format!("Read the list of {}", plural(page.matching as usize, "request")),
        ))
    }

    /// One side of a saved request.
    pub async fn request(
        &self,
        id: i64,
        side: Side,
        start_line: usize,
    ) -> Result<(String, String), String> {
        let message = self.traffic.read(&self.engagement.id, id).await?;
        let summary = match side {
            Side::Request => format!("Read request #{id}"),
            Side::Answer => format!("Read the answer to #{id}"),
        };
        Ok((self.side(&message, side, start_line)?, summary))
    }

    fn side(&self, message: &HttpMessage, side: Side, start_line: usize) -> Result<String, String> {
        let row = &message.row;
        let id = row.id;
        let (name, text) = match side {
            Side::Request => (format!("request #{id}"), Some(&message.request)),
            Side::Answer => (format!("answer #{id}"), message.answer.as_ref()),
        };
        let facts = (self.hide)(&match side {
            Side::Request => format!("#{id}: {}", message.url),
            Side::Answer => ending_of(row),
        })?;
        let Some(text) = text else {
            return Ok(wrap(&name, &format!("{facts}\nThere is nothing more of it.")));
        };
        let whole = (self.hide)(&format!("{}\n\n{}", text.head, text.readable))?;
        let (page, left) = page_of(whole.trim_end(), start_line);
        let notes = body_note(row, text, side).map_or(String::new(), |note| format!("\n{note}"));
        Ok(format!("{}{notes}{left}", wrap(&name, &format!("{facts}\n{page}"))))
    }

    fn plan(&self) -> Result<(String, String), String> {
        let steps = self
            .storage
            .list_plan_checks(&self.engagement.id)
            .map_err(failed)?;
        if steps.is_empty() {
            return Ok(("The plan has no steps.".into(), "Read the plan".into()));
        }
        let mut text = String::new();
        let mut phase = "";
        for step in &steps {
            if step.phase_name != phase {
                phase = &step.phase_name;
                text.push_str(&format!("## {phase}\n"));
            }
            text.push_str(&format!(
                "- [{}] {} (id {})",
                status_name(step.status),
                step.title,
                step.id
            ));
            if step.settled_by_user {
                text.push_str(", settled by the person");
            }
            if !step.subtitle.is_empty() {
                text.push_str(&format!(" ({})", one_line(&(self.hide_secrets)(&step.subtitle)?, FACTS_CHARS)));
            }
            if let Some(tool) = &step.tool_id {
                text.push_str(&format!(", tool {tool}"));
            }
            if let Some(command) = &step.last_block_id {
                text.push_str(&format!(", last command id {command}"));
            }
            if !step.notes.is_empty() {
                text.push_str(&format!(", note: {}", one_line(&(self.hide_secrets)(&step.notes)?, 1_000)));
            }
            text.push('\n');
        }
        let done = steps
            .iter()
            .filter(|s| !matches!(s.status, PlanCheckStatus::Queued | PlanCheckStatus::Running | PlanCheckStatus::NeedsApproval))
            .count();
        Ok((
            wrap("plan", text.trim_end()),
            format!("Read the plan ({done} of {} settled)", steps.len()),
        ))
    }
}

fn row_line(row: &HttpRow) -> String {
    let source = match row.source {
        TrafficSource::You => "a run of the person",
        TrafficSource::Agent => "yourself",
        TrafficSource::Shell => "the person's shell",
        TrafficSource::Editor => "the person",
        TrafficSource::Rift => "Rift itself",
    };
    let scheme = if row.encrypted { "https" } else { "http" };
    let host = if row.host.contains(':') { format!("[{}]", row.host) } else { row.host.clone() };
    let query = if row.has_query { "?…" } else { "" };
    let asked = match &row.method {
        Some(method) => {
            format!("{method} {scheme}://{host}:{}{}{query}", row.port, one_line(&row.path, 300))
        }
        None => format!("connection to {host}:{}, no web traffic", row.port),
    };
    let login = row.login_label.as_ref().map(|label| format!(" | as {label}")).unwrap_or_default();
    format!("#{} | {asked} | {} | from {source}{login}", row.id, ending_of(row))
}

fn ending_of(row: &HttpRow) -> String {
    let why = row.note.as_deref().unwrap_or("no reason is known");
    match row.outcome {
        HttpOutcome::Answered => {
            let status = row.status.map_or("answered".to_string(), |status| status.to_string());
            let kind = row.content_type.as_deref().unwrap_or("no type");
            format!("{status}, {kind}, {}, {} ms", plural(row.size as usize, "byte"), row.took_ms)
        }
        HttpOutcome::NoAnswer => format!("no answer: {why}"),
        HttpOutcome::Blocked => format!("blocked by scope, never sent: {why}"),
        HttpOutcome::OutsideHours | HttpOutcome::NotSent => format!("never sent: {why}"),
    }
}

/// What the reader has to know about a body that isn't there as it was.
fn body_note(row: &HttpRow, text: &HttpText, side: Side) -> Option<String> {
    if text.kind == BodyKind::Binary {
        return Some(format!("Its body isn't text ({}), so it isn't shown.", plural(text.size as usize, "byte")));
    }
    let kept = match (side, row.answer_kept) {
        (Side::Answer, Kept::Like { id }) => Some(format!("Its body wasn't kept, because it looked like the one of #{id}.")),
        (Side::Answer, Kept::LeftOut) => Some("Its body couldn't be kept.".into()),
        (Side::Answer, Kept::SameAs { id }) if id != row.id => Some(format!("Its body is exactly the same as the one of #{id}.")),
        _ => None,
    };
    kept.or_else(|| text.shortened.then(|| "Only the beginning of its body was kept.".into()))
}

/// The engagement as a thread's fixed introduction.
pub fn describe_engagement(engagement: &Engagement) -> String {
    let kind = match engagement.preset {
        EngagementPreset::WebAppApi => "web application and API",
        EngagementPreset::ApiOnly => "API",
        EngagementPreset::InternalAd => "internal network and Active Directory",
        EngagementPreset::PracticeLab => "practice lab, a target made for learning",
    };
    let mut text = format!("# This engagement\n\nName: {}\nKind: {kind}\n", engagement.name);
    if !engagement.focus_goals.trim().is_empty() {
        text.push_str(&format!("What the person wants from it: {}\n", engagement.focus_goals.trim()));
    }
    text.push_str("\n# Scope when this conversation started\n\n");
    text.push_str(&describe_scope(&engagement.scope));
    text
}

pub fn describe_scope(scope: &ScopePolicy) -> String {
    let list = |targets: &[String]| {
        if targets.is_empty() {
            "nothing".to_string()
        } else {
            targets.join(", ")
        }
    };
    let hours = if scope.testing_hours.enabled {
        scope.testing_hours.describe()
    } else {
        "any time".to_string()
    };
    format!(
        "May be tested: {}\nOff limits: {}\nSpeed limit: {} requests per second\nTesting hours: {hours}",
        list(&scope.allowed_targets),
        list(&scope.excluded_targets),
        scope.max_requests_per_sec,
    )
}

/// Marks text as data. The tag's name is random, so nothing inside can close it early.
pub(crate) fn wrap(source: &str, text: &str) -> String {
    let id = Uuid::new_v4().simple().to_string();
    let tag = format!("data-{}", &id[..8]);
    format!("<{tag} source=\"{source}\">\n{text}\n</{tag}>")
}

pub(crate) fn parse<T: for<'de> Deserialize<'de>>(arguments: &str) -> Result<T, String> {
    let arguments = if arguments.trim().is_empty() {
        "{}"
    } else {
        arguments
    };
    serde_json::from_str(arguments).map_err(|err| format!("These arguments don't fit: {err}."))
}

fn failed(err: StorageError) -> String {
    tracing::error!("lookup failed: {err}");
    "Rift couldn't read its saved data.".to_string()
}

/// One page of a text, and a note about what is left.
pub(crate) fn page_of(text: &str, start_line: usize) -> (String, String) {
    let total = text.lines().count();
    let first = start_line.max(1);
    let mut page = String::new();
    let mut last = first - 1;
    for line in text.lines().skip(first - 1).take(LINES_PER_PAGE) {
        if !page.is_empty() && page.len() + line.len() > CHARS_PER_PAGE {
            break;
        }
        if !page.is_empty() {
            page.push('\n');
        }
        if line.len() > CHARS_PER_PAGE {
            let cut: String = line.chars().take(CHARS_PER_PAGE / 2).collect();
            page.push_str(&cut);
            page.push_str(" [line shortened]");
        } else {
            page.push_str(line);
        }
        last += 1;
    }
    let note = if last < total {
        format!("\nLines {first} to {last} of {total}. Continue with start_line {}.", last + 1)
    } else if first > total && total > 0 {
        format!("\nThere are only {total} lines.")
    } else {
        String::new()
    };
    (page, note)
}

/// What was saved about an asset, as `key: value` pairs.
pub(crate) fn asset_facts(asset: &Asset) -> String {
    let facts: Value = serde_json::from_str(&asset.metadata_json).unwrap_or(Value::Null);
    let facts: Vec<String> = facts
        .as_object()
        .into_iter()
        .flatten()
        .filter(|(key, _)| !matches!(key.as_str(), "relative_path" | "sha256"))
        .filter_map(|(key, value)| match value {
            Value::Null => None,
            Value::String(text) if text.is_empty() => None,
            Value::String(text) => Some(format!("{key}: {text}")),
            other => Some(format!("{key}: {other}")),
        })
        .collect();
    facts.join(", ")
}

pub(crate) fn kind_name(kind: AssetKind) -> &'static str {
    match kind {
        AssetKind::Host => "host",
        AssetKind::Endpoint => "endpoint",
        AssetKind::Service => "service",
        AssetKind::UploadedFile => "uploaded_file",
    }
}

fn status_name(status: PlanCheckStatus) -> &'static str {
    match status {
        PlanCheckStatus::Queued => "open",
        PlanCheckStatus::Running => "running",
        PlanCheckStatus::NeedsApproval => "waiting for approval",
        PlanCheckStatus::Done => "done",
        PlanCheckStatus::Skipped => "skipped",
        PlanCheckStatus::DeadEnd => "dead end",
        PlanCheckStatus::ConfirmedFinding => "confirmed finding",
    }
}

fn result_of(command: &TerminalCommandBlock) -> String {
    match command.exit_code {
        Some(code) => format!("exit code {code}"),
        None => "no result code".to_string(),
    }
}

pub(crate) fn one_line(text: &str, max_chars: usize) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= max_chars {
        return flat;
    }
    let cut: String = flat.chars().take(max_chars).collect();
    format!("{cut}…")
}

pub(crate) fn plural(count: usize, noun: &str) -> String {
    format!("{count} {noun}{}", if count == 1 { "" } else { "s" })
}

fn joined(items: &[String]) -> String {
    match items {
        [] => String::new(),
        [only] => only.clone(),
        [first @ .., last] => format!("{} and {last}", first.join(", ")),
    }
}
