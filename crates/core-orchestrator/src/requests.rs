//! Puts a single request of the agent together, and tells what it does.
//!
//! The agent names a saved request and what should differ. Everything else comes from the original,
//! so what is hidden from the agent stays as it is without the agent knowing it.

use core_domain::{
    AgentRequest, BodyKind, CapabilityTier, HttpMessage, HttpPage, RequestChanges, RequestEffect,
    SecretKind, VaultSecretMeta,
};
use core_security::outbound::holds_a_token;
use futures_util::future::BoxFuture;
use serde_json::Value;
use zeroize::Zeroizing;

/// The saved web traffic. The errors are written for the user and the model.
pub trait SavedTraffic: Send + Sync {
    /// Newest first, older than `before`.
    fn list<'a>(
        &'a self,
        engagement_id: &'a str,
        filter: &'a str,
        before: Option<i64>,
        limit: usize,
    ) -> BoxFuture<'a, Result<HttpPage, String>>;
    fn read<'a>(
        &'a self,
        engagement_id: &'a str,
        id: i64,
    ) -> BoxFuture<'a, Result<HttpMessage, String>>;
}

/// The header a saved login becomes.
pub struct LoginHeader {
    pub name: &'static str,
    /// What stands before the secret.
    pub lead: &'static str,
    pub label: String,
    pub secret: Zeroizing<String>,
}

impl LoginHeader {
    /// The error is written for the user.
    pub fn new(login: &VaultSecretMeta, secret: &str) -> Result<Self, String> {
        let (name, lead) = match login.kind {
            SecretKind::SessionCookie => ("Cookie", ""),
            SecretKind::ApiToken => ("Authorization", "Bearer "),
            _ => return Err("Only a token or a cookie can be sent with a request.".into()),
        };
        let secret = Zeroizing::new(secret.trim().to_string());
        if secret.is_empty() || secret.contains(['\r', '\n']) {
            return Err(
                "That login is empty or has several lines, which a request can't carry.".into()
            );
        }
        Ok(Self { name, lead, label: login.label.clone(), secret })
    }

    pub fn line(&self) -> Zeroizing<String> {
        Zeroizing::new(format!("{}: {}{}", self.name, self.lead, self.secret.as_str()))
    }
}

/// A request that is ready, apart from the login. Not `Debug`: it can hold a token.
#[derive(Clone)]
pub struct Composed {
    pub encrypted: bool,
    pub host: String,
    pub port: u16,
    /// First line, headers, an empty line and the body, as in the editor of HTTP.
    pub text: String,
    pub method: String,
    /// Path and query.
    pub target: String,
    pub effect: RequestEffect,
    /// The name of the saved login the original was sent with, when it goes along.
    pub keeps_login: Option<String>,
    /// It carries a cookie or token that isn't a saved login.
    pub carries_token: bool,
}

impl Composed {
    pub fn path(&self) -> &str {
        self.target.split('?').next().unwrap_or("/")
    }

    /// Where it goes, without the path.
    pub fn place(&self) -> String {
        let scheme = if self.encrypted { "https" } else { "http" };
        let host = if self.host.contains(':') {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        };
        format!("{scheme}://{host}:{}", self.port)
    }

    pub fn tier(&self) -> CapabilityTier {
        match self.effect {
            RequestEffect::LooksAround => CapabilityTier::Tier1Discovery,
            RequestEffect::Tests => CapabilityTier::Tier2ActiveScan,
            RequestEffect::Changes | RequestEffect::Deletes => CapabilityTier::Tier3HighImpact,
        }
    }
}

/// Headers that say who asks. They stay behind unless the agent wants to keep them.
const LOGIN_HEADERS: [&str; 6] = [
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-api-key",
    "x-auth-token",
    "x-access-token",
];
/// Headers some servers take the method from.
const METHOD_HEADERS: [&str; 3] = ["x-http-method-override", "x-http-method", "x-method-override"];
/// And the field others take it from.
const METHOD_FIELD: &str = "_method";

struct Parts {
    encrypted: bool,
    host: String,
    port: u16,
    method: String,
    target: String,
    /// Whole lines, as they were written.
    headers: Vec<String>,
    body: String,
}

fn name_of(line: &str) -> String {
    line.split(':').next().unwrap_or_default().trim().to_ascii_lowercase()
}

/// Puts a request together. The error tells the agent what to do about it.
pub fn compose(
    request: &AgentRequest,
    original: Option<&HttpMessage>,
) -> Result<Composed, String> {
    let changes = &request.changes;
    let mut parts = match original {
        Some(original) => parts_of(original, changes)?,
        None => Parts {
            encrypted: false,
            host: String::new(),
            port: 0,
            method: "GET".into(),
            target: String::new(),
            headers: vec!["User-Agent: Mozilla/5.0".into(), "Accept: */*".into()],
            body: String::new(),
        },
    };
    let before = (parts.host.clone(), parts.port, parts.encrypted, parts.target.clone());

    // Where it goes.
    match request.address.as_deref().map(str::trim).filter(|address| !address.is_empty()) {
        Some(path) if path.starts_with('/') => {
            if original.is_none() {
                return Err("Give the whole address, such as http://app.example:8080/login, or \
                            the number of a saved request in `from`."
                    .into());
            }
            parts.target = without_fragment(path);
        }
        Some(address) => {
            let (encrypted, host, port, target) = split_address(address)?;
            let is_elsewhere =
                (&host, port, encrypted) != (&parts.host, parts.port, parts.encrypted);
            if original.is_some() && is_elsewhere && changes.keep_login {
                return Err("The login of a saved request only goes to the place it was used at. \
                            Name a saved login in `login` instead."
                    .into());
            }
            (parts.encrypted, parts.host, parts.port, parts.target) =
                (encrypted, host, port, target);
        }
        None if original.is_none() => {
            return Err("Say where it goes: an address in `address`, or the number of a saved \
                        request in `from`."
                .into());
        }
        None => {}
    }
    for (name, value) in &changes.query {
        parts.target = with_parameter(&parts.target, name, plain(name, value)?.as_deref());
    }
    if parts.target.contains(|c: char| c.is_whitespace() || c.is_control()) {
        return Err("An address can't contain spaces. Write them as %20, or set single parameters \
                    with `query`, which takes plain text."
            .into());
    }

    if let Some(method) = &changes.method {
        let method = method.trim().to_ascii_uppercase();
        if method.is_empty() || !method.bytes().all(|b| b.is_ascii_uppercase()) {
            return Err("The method has to be a word such as GET or POST.".into());
        }
        parts.method = method;
    }

    // Who asks, and the headers that change.
    if !changes.keep_login {
        parts.headers.retain(|line| !LOGIN_HEADERS.contains(&name_of(line).as_str()));
    }
    if (&before.0, before.1, before.2) != (&parts.host, parts.port, parts.encrypted) {
        parts.headers.retain(|line| name_of(line) != "host");
        let host = if parts.host.contains(':') {
            format!("[{}]", parts.host)
        } else {
            parts.host.clone()
        };
        let usual = if parts.encrypted { 443 } else { 80 };
        let port = if parts.port == usual { String::new() } else { format!(":{}", parts.port) };
        parts.headers.insert(0, format!("Host: {host}{port}"));
    }
    for (name, value) in &changes.headers {
        let is_name = |b: u8| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b);
        if name.is_empty() || !name.bytes().all(is_name) {
            return Err(format!("{name:?} can't be the name of a header."));
        }
        let at = parts.headers.iter().position(|line| name_of(line).eq_ignore_ascii_case(name));
        parts.headers.retain(|line| !name_of(line).eq_ignore_ascii_case(name));
        if let Some(value) = plain(name, value)? {
            if value.contains(|c: char| c.is_control() && c != '\t') {
                return Err(format!("The value of {name} has to be one line."));
            }
            let at = at.unwrap_or(parts.headers.len()).min(parts.headers.len());
            parts.headers.insert(at, format!("{name}: {value}"));
        }
    }

    if let Some(body) = &changes.body {
        parts.body = body.clone();
    }
    if !changes.body_fields.is_empty() {
        parts.body = with_fields(&parts, changes)?;
    }

    let is_same_place =
        original.is_some() && before == (parts.host.clone(), parts.port, parts.encrypted, parts.target.clone());
    let effect = effect_of(&parts, changes, is_same_place);
    let first = format!("{} {} HTTP/1.1", parts.method, parts.target);
    let head: Vec<&str> =
        std::iter::once(first.as_str()).chain(parts.headers.iter().map(String::as_str)).collect();
    let keeps_login = original
        .filter(|_| changes.keep_login)
        .and_then(|original| original.row.login_label.clone());
    let text = format!("{}\n\n{}", head.join("\n"), parts.body);
    // The name of a saved login stands where its value goes, and is as good as hidden.
    let visible = keeps_login
        .as_ref()
        .map_or_else(|| text.clone(), |label| text.replace(&format!("[{label}]"), "[TOKEN_0]"));
    Ok(Composed {
        encrypted: parts.encrypted,
        host: parts.host,
        port: parts.port,
        carries_token: holds_a_token(&visible),
        text,
        method: parts.method,
        target: parts.target,
        effect,
        keeps_login,
    })
}

fn parts_of(original: &HttpMessage, changes: &RequestChanges) -> Result<Parts, String> {
    let row = &original.row;
    let mut lines = original.request.head.lines();
    let first = lines.next().unwrap_or_default();
    let mut words = first.split(' ');
    let (Some(method), Some(target)) =
        (words.next().filter(|_| row.method.is_some()), words.next())
    else {
        return Err(format!("#{} isn't a web request, so it can't be sent again.", row.id));
    };
    // A request that was stopped was kept as it was meant for a proxy, with its whole address.
    let target = if target.starts_with('/') || target == "*" {
        target.to_string()
    } else {
        split_address(target)?.3
    };
    let body = &original.request;
    let needs_body = changes.body.is_none();
    let is_whole = body.kind != BodyKind::Binary && !body.shortened && !body.body.contains('\u{fffd}');
    if needs_body && !is_whole {
        return Err(format!(
            "The body of #{} isn't text or wasn't kept whole, so it can't be sent again. Give the \
             whole body in `changes`, or leave it out with an empty one.",
            row.id
        ));
    }
    Ok(Parts {
        encrypted: row.encrypted,
        host: row.host.clone(),
        port: row.port,
        method: method.to_string(),
        target,
        headers: lines.filter(|line| !line.is_empty()).map(str::to_string).collect(),
        body: if needs_body { body.body.clone() } else { String::new() },
    })
}

/// A plain value as text, or `None` for `null`.
fn plain(name: &str, value: &Value) -> Result<Option<String>, String> {
    match value {
        Value::Null => Ok(None),
        Value::String(text) => Ok(Some(text.clone())),
        Value::Number(_) | Value::Bool(_) => Ok(Some(value.to_string())),
        _ => Err(format!("The value of {name} has to be plain text.")),
    }
}

fn without_fragment(address: &str) -> String {
    address.split('#').next().unwrap_or_default().to_string()
}

/// Encrypted, host, port, and path with query.
fn split_address(address: &str) -> Result<(bool, String, u16, String), String> {
    let unclear = || {
        "The address has to look like http://app.example:8080/path, without a user name in it."
            .to_string()
    };
    let (scheme, rest) = address.split_once("://").ok_or_else(unclear)?;
    let encrypted = match scheme.to_ascii_lowercase().as_str() {
        "http" => false,
        "https" => true,
        _ => return Err(unclear()),
    };
    let rest = without_fragment(rest);
    let end = rest.find(['/', '?']).unwrap_or(rest.len());
    let (authority, path) = rest.split_at(end);
    let path = if path.starts_with('/') { path.to_string() } else { format!("/{path}") };
    let (host, port) = match authority.strip_prefix('[') {
        Some(inside) => {
            let (host, port) = inside.split_once(']').ok_or_else(unclear)?;
            (host, port.strip_prefix(':'))
        }
        None => match authority.split_once(':') {
            Some((host, port)) => (host, Some(port)),
            None => (authority, None),
        },
    };
    let port = match port {
        Some(port) => port.parse().map_err(|_| unclear())?,
        None if encrypted => 443,
        None => 80,
    };
    let fits = |c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_' | ':');
    if host.is_empty() || !host.chars().all(fits) {
        return Err(unclear());
    }
    Ok((encrypted, host.to_ascii_lowercase(), port, path))
}

/// Writes text so that it stands for itself in an address or a form.
fn encoded(text: &str) -> String {
    text.bytes()
        .map(|byte| match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                (byte as char).to_string()
            }
            _ => format!("%{byte:02X}"),
        })
        .collect()
}

fn decoded(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let hex = |index: usize| bytes.get(index).and_then(|b| (*b as char).to_digit(16));
        match (bytes[at], hex(at + 1), hex(at + 2)) {
            (b'%', Some(high), Some(low)) => {
                out.push((high * 16 + low) as u8);
                at += 3;
            }
            (byte, _, _) => {
                out.push(if byte == b'+' { b' ' } else { byte });
                at += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `a=1&b=2` with one of them changed, added or taken out. The others stay as they were written.
fn with_pair(pairs: &str, name: &str, value: Option<&str>) -> String {
    let new = value.map(|value| format!("{}={}", encoded(name), encoded(value)));
    let mut is_done = false;
    let mut all: Vec<String> = Vec::new();
    for pair in pairs.split('&').filter(|pair| !pair.is_empty()) {
        if decoded(pair.split('=').next().unwrap_or_default()) != name {
            all.push(pair.to_string());
        } else if !std::mem::replace(&mut is_done, true) {
            all.extend(new.clone());
        }
    }
    if !is_done {
        all.extend(new);
    }
    all.join("&")
}

fn with_parameter(target: &str, name: &str, value: Option<&str>) -> String {
    let (path, query) = target.split_once('?').unwrap_or((target, ""));
    match with_pair(query, name, value) {
        query if query.is_empty() => path.to_string(),
        query => format!("{path}?{query}"),
    }
}

fn with_fields(parts: &Parts, changes: &RequestChanges) -> Result<String, String> {
    if let Ok(mut json @ Value::Object(_)) = serde_json::from_str::<Value>(&parts.body) {
        for (name, value) in &changes.body_fields {
            let mut steps: Vec<&str> = name.split('.').collect();
            let last = steps.pop().unwrap_or_default();
            let mut at = &mut json;
            for step in steps {
                at = match at {
                    Value::Array(items) => {
                        step.parse::<usize>().ok().and_then(|index| items.get_mut(index))
                    }
                    other => other.get_mut(step),
                }
                .ok_or_else(|| format!("The body has no {name}: {step} isn't there."))?;
            }
            match at {
                Value::Object(fields) if value.is_null() => {
                    fields.remove(last);
                }
                Value::Object(fields) => {
                    fields.insert(last.to_string(), value.clone());
                }
                Value::Array(items) => {
                    let item = last.parse::<usize>().ok().and_then(|index| items.get_mut(index));
                    *item.ok_or_else(|| format!("The body has no {name}."))? = value.clone();
                }
                _ => return Err(format!("The body has no {name}.")),
            }
        }
        return Ok(json.to_string());
    }
    let is_form = parts
        .headers
        .iter()
        .any(|line| name_of(line) == "content-type" && line.contains("x-www-form-urlencoded"));
    if !is_form {
        return Err("Single fields can only be changed in a JSON or form body. Give the whole \
                    `body` instead."
            .into());
    }
    let mut body = parts.body.clone();
    for (name, value) in &changes.body_fields {
        body = with_pair(&body, name, plain(name, value)?.as_deref());
    }
    Ok(body)
}

/// Every method a server could take this for.
fn methods_of(parts: &Parts) -> Vec<String> {
    let mut methods = vec![parts.method.clone()];
    for line in &parts.headers {
        if METHOD_HEADERS.contains(&name_of(line).as_str()) {
            methods.extend(line.split_once(':').map(|(_, value)| value.to_string()));
        }
    }
    let query = parts.target.split_once('?').map_or("", |(_, query)| query);
    for pair in query.split('&').chain(parts.body.split('&')) {
        if let Some((_, value)) =
            pair.split_once('=').filter(|(name, _)| decoded(name).trim() == METHOD_FIELD)
        {
            methods.push(decoded(value));
        }
    }
    if let Ok(Value::Object(fields)) = serde_json::from_str::<Value>(&parts.body) {
        methods.extend(fields.get(METHOD_FIELD).and_then(Value::as_str).map(str::to_string));
    }
    methods.into_iter().map(|method| method.trim().to_ascii_uppercase()).collect()
}

/// `is_same_place`: exactly this address was asked for before.
fn effect_of(parts: &Parts, changes: &RequestChanges, is_same_place: bool) -> RequestEffect {
    let methods = methods_of(parts);
    if methods.iter().any(|method| method == "DELETE") {
        return RequestEffect::Deletes;
    }
    if methods.iter().any(|method| !matches!(method.as_str(), "GET" | "HEAD" | "OPTIONS")) {
        return RequestEffect::Changes;
    }
    let is_plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, '/' | '-' | '_' | '.' | '~');
    let is_known = is_same_place || (parts.target.chars().all(is_plain) && !parts.target.contains(".."));
    if is_known && changes.headers.is_empty() && parts.body.is_empty() {
        RequestEffect::LooksAround
    } else {
        RequestEffect::Tests
    }
}

/// Everything the agent wrote itself, to look for what doesn't belong there.
pub fn written_by_agent(request: &AgentRequest) -> Vec<String> {
    let changes = &request.changes;
    let maps = [&changes.headers, &changes.query, &changes.body_fields];
    let values = maps.into_iter().flatten().flat_map(|(name, value)| {
        [name.clone(), value.as_str().map_or_else(|| value.to_string(), str::to_string)]
    });
    request.address.iter().chain(&changes.method).chain(&changes.body).cloned().chain(values).collect()
}

#[cfg(test)]
mod tests {
    use chrono::Utc;
    use core_domain::{HttpOutcome, HttpRow, HttpText, Kept, TrafficSource};
    use serde_json::json;

    use super::*;

    fn saved(head: &str, body: &str, login: Option<&str>) -> HttpMessage {
        let method = head.split(' ').next().unwrap().to_string();
        HttpMessage {
            row: HttpRow {
                id: 7,
                at: Utc::now(),
                source: TrafficSource::You,
                run_id: None,
                parent_id: None,
                login_label: login.map(str::to_string),
                encrypted: false,
                host: "shop.test".into(),
                port: 3000,
                method: Some(method),
                path: "/".into(),
                has_query: false,
                outcome: HttpOutcome::Answered,
                status: Some(200),
                note: None,
                content_type: None,
                size: 0,
                took_ms: 1,
                answer_kept: Kept::Whole,
            },
            url: String::new(),
            remark: None,
            request: HttpText {
                head: head.into(),
                body: body.into(),
                readable: body.into(),
                kind: BodyKind::Text,
                size: body.len() as u64,
                shortened: false,
            },
            answer: None,
        }
    }

    fn ask(value: Value, original: Option<&HttpMessage>) -> Result<Composed, String> {
        let request = AgentRequest {
            from: original.map(|o| o.row.id),
            address: value["address"].as_str().map(str::to_string),
            changes: serde_json::from_value(value["changes"].clone()).unwrap_or_default(),
        };
        compose(&request, original)
    }

    #[test]
    fn what_a_request_does_decides_what_it_needs() {
        use RequestEffect::{Changes, Deletes, LooksAround, Tests};
        let get = saved("GET /search?q=a%20b&page=1 HTTP/1.1\nHost: shop.test:3000", "", None);
        let post = saved("POST /orders HTTP/1.1\nHost: shop.test:3000", "a=1", None);
        let at = |path: &str| json!({ "address": format!("http://shop.test:3000{path}") });
        for (wanted, original, asked) in [
            (LooksAround, None, at("/robots.txt")),
            (LooksAround, None, at("")),
            (LooksAround, Some(&get), json!({})),
            (LooksAround, Some(&get), json!({ "address": "/basket" })),
            (Tests, None, at("/search?q=1")),
            (Tests, None, at("/a%27b")),
            (Tests, None, at("/x/../admin")),
            (Tests, Some(&get), json!({ "changes": { "query": { "q": "' OR 1=1" } } })),
            (Tests, Some(&get), json!({ "changes": { "headers": { "X-Role": "admin" } } })),
            (Tests, Some(&get), json!({ "changes": { "body": "x" } })),
            (Changes, Some(&post), json!({})),
            (Changes, Some(&get), json!({ "changes": { "method": "put" } })),
            (Changes, Some(&get), json!({ "changes": { "method": "PROPFIND" } })),
            (Changes, Some(&get), json!({ "changes": { "headers": { "x-http-method-override": "POST" } } })),
            (Deletes, Some(&get), json!({ "changes": { "method": "delete" } })),
            (Deletes, Some(&get), json!({ "changes": { "headers": { "X-HTTP-Method": " delete" } } })),
            (Deletes, Some(&post), json!({ "changes": { "query": { "_method": "DELETE" } } })),
            (Deletes, Some(&post), json!({ "changes": { "body": "%5Fmethod=delete" } })),
            (Deletes, Some(&post), json!({ "changes": { "body": "{\"_method\":\"DELETE\"}" } })),
        ] {
            let composed = ask(asked.clone(), original).unwrap_or_else(|err| panic!("{asked}: {err}"));
            assert_eq!(composed.effect, wanted, "{asked}");
        }
    }

    #[test]
    fn everything_but_the_changes_stays_and_a_login_only_when_asked_for() {
        let original = saved(
            "POST /orders?mail=a%40b.example&page=1 HTTP/1.1\nHost: shop.test:3000\n\
             Cookie: sid=abc123\nAuthorization: Bearer [User A]\nX-Odd:  1 ",
            r#"{"item":{"id":4,"count":1},"mail":"a@b.example"}"#,
            Some("User A"),
        );
        let changes = json!({ "query": { "page": 2 }, "body_fields": { "item.count": -1 } });
        let composed = ask(json!({ "changes": changes }), Some(&original)).unwrap();
        let (head, body) = composed.text.split_once("\n\n").unwrap();
        assert_eq!(
            head,
            "POST /orders?mail=a%40b.example&page=2 HTTP/1.1\nHost: shop.test:3000\nX-Odd:  1 "
        );
        assert_eq!(
            serde_json::from_str::<Value>(body).unwrap(),
            json!({ "item": { "id": 4, "count": -1 }, "mail": "a@b.example" })
        );
        assert!(!composed.carries_token && composed.keeps_login.is_none());

        let kept = json!({ "changes": { "keep_login": true } });
        let composed = ask(kept, Some(&original)).unwrap();
        assert_eq!(composed.keeps_login.as_deref(), Some("User A"));
        assert!(composed.carries_token, "the other cookie isn't a saved login");

        let elsewhere =
            json!({ "address": "http://other.test/", "changes": { "keep_login": true } });
        assert!(ask(elsewhere, Some(&original)).is_err());
        let unencrypted =
            json!({ "address": "https://shop.test:3000/", "changes": { "keep_login": true } });
        assert!(ask(unencrypted, Some(&original)).is_err());
        let moved = ask(json!({ "address": "https://other.test/x" }), Some(&original)).unwrap();
        assert!(moved.text.contains("\nHost: other.test\n"), "{}", moved.text);
        assert_eq!((moved.port, moved.encrypted), (443, true));
    }

    #[test]
    fn what_could_smuggle_something_in_is_refused() {
        let original = saved("GET / HTTP/1.1\nHost: shop.test:3000", "", None);
        for asked in [
            json!({ "address": "/a b" }),
            json!({ "address": "/a\r\nX: 1" }),
            json!({ "address": "http://user@evil.example/" }),
            json!({ "address": "ftp://shop.test/" }),
            json!({ "changes": { "method": "GET /admin HTTP/1.1\r\nX:" } }),
            json!({ "changes": { "headers": { "X: 1\r\nY": "2" } } }),
            json!({ "changes": { "headers": { "X": "1\r\nHost: evil.example" } } }),
            json!({ "changes": { "body_fields": { "a": 1 } } }),
        ] {
            assert!(ask(asked.clone(), Some(&original)).is_err(), "{asked}");
        }
        assert!(ask(json!({}), None).is_err());
        assert!(ask(json!({ "address": "/only/a/path" }), None).is_err());
    }
}
