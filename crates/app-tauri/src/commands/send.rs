//! Sends single requests: what someone wrote in the editor of HTTP, and what the agent asks for.

use std::collections::HashMap;
use std::sync::Mutex;

use core_domain::{
    AgentRequest, AuditOutcome, Captured, Engagement, ExactRequest, HttpDraft, HttpRow, QueueItem,
    RequestEffect, Traffic, TrafficOrigin, TrafficSource, VaultSecretMeta,
};
use core_orchestrator::{compose, Composed, LoginHeader, SavedTraffic};
use serde::Serialize;
use tauri::State;
use tokio_util::sync::CancellationToken;

use crate::commands::web::SavedWeb;
use crate::runs::ContainerRunner;
use crate::runtime::gateway::hide_login;
use crate::runtime::RuntimeError;
use crate::AppState;

/// The Gateway takes messages of up to 16 MB, and a request grows by a third on the way there.
const LARGEST_REQUEST: usize = 8 * 1024 * 1024;

/// What is being sent, so that it can be cancelled.
#[derive(Default)]
pub struct Sending(Mutex<HashMap<String, CancellationToken>>);

impl Sending {
    fn all(&self) -> std::sync::MutexGuard<'_, HashMap<String, CancellationToken>> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

#[tauri::command]
pub async fn send_http_request(
    state: State<'_, AppState>,
    engagement_id: String,
    send_id: String,
    draft: HttpDraft,
) -> Result<HttpRow, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("send_http_request lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;
    let logins = state.storage.list_vault_meta(&engagement_id).map_err(|err| {
        tracing::error!("send_http_request login error: {err}");
        "Could not load the saved logins.".to_string()
    })?;
    let login = match &draft.login_id {
        Some(id) => Some(login_header(&state, &logins, id)?),
        None => None,
    };
    let labels: Vec<String> = logins.iter().map(|login| login.label.clone()).collect();
    let request = ExactRequest {
        encrypted: draft.encrypted,
        host: plain_host(&draft.host)?,
        port: draft.port,
        by_agent: false,
        bytes: written_out(&draft.text, login.as_ref(), &labels)?,
    };
    fits(&request)?;
    if let Some(login) = &login {
        state.record_scrubbed_audit(
            &engagement_id,
            AuditOutcome::SecretAccessed,
            None,
            Some(format!("{}:{}", request.host, request.port)),
            &format!("Request sent from HTTP as {}", login.label),
        );
    }

    let socket = state.storage.get_settings().ok().and_then(|s| s.container_socket_override);
    let cancel = CancellationToken::new();
    state.sending.all().insert(send_id.clone(), cancel.clone());
    let sent = tokio::select! {
        sent = state.runtime.send_exactly(&engagement, request, socket.as_deref()) => sent,
        () = cancel.cancelled() => Err(RuntimeError::Rpc("cancelled".into())),
    };
    state.sending.all().remove(&send_id);
    let mut exchange = sent.map_err(|err| match err {
        _ if cancel.is_cancelled() => "Cancelled. It may have reached the target.".to_string(),
        err => not_sent(err),
    })?;
    if let Some(login) = &login {
        let head = hide_login(&exchange.request_head.bytes, &login.secret, &login.label);
        exchange.request_head = Captured::whole(head);
    }
    let traffic = Traffic {
        engagement_id,
        origin: TrafficOrigin {
            source: TrafficSource::Editor,
            run_id: None,
            parent_id: draft.parent_id,
            login_label: login.map(|login| login.label),
        },
        exchange,
    };
    Ok(state.web.record_now(traffic).await)
}

#[tauri::command]
pub fn cancel_http_request(state: State<'_, AppState>, send_id: String) {
    if let Some(sending) = state.sending.all().get(&send_id) {
        sending.cancel();
    }
}

fn fits(request: &ExactRequest) -> Result<(), String> {
    if request.bytes.len() > LARGEST_REQUEST {
        return Err("This request is too large to send from here. The limit is 8 MB.".into());
    }
    Ok(())
}

fn not_sent(err: RuntimeError) -> String {
    match err {
        err @ (RuntimeError::NotRunning | RuntimeError::Unsafe(_)) => err.to_string(),
        err => {
            tracing::error!("sending a request failed: {err}");
            "The container didn't answer, so the request may not have been sent.".into()
        }
    }
}

/// Puts a request of the agent together from the saved one it names.
async fn put_together(
    web: &SavedWeb,
    engagement_id: &str,
    request: &AgentRequest,
) -> Result<Composed, String> {
    let original = match request.from {
        Some(id) => Some(web.read(engagement_id, id).await?),
        None => None,
    };
    compose(request, original.as_ref())
}

/// What the user decides about: the request as it would go out.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RequestPreview {
    place: String,
    text: String,
    effect: RequestEffect,
    /// It carries a cookie or token from the saved request that isn't one of the saved logins.
    carries_token: bool,
}

#[tauri::command]
pub async fn preview_agent_request(
    state: State<'_, AppState>,
    item_id: String,
) -> Result<RequestPreview, String> {
    let item = state.storage.get_queue_item(&item_id).map_err(|err| {
        tracing::error!("preview_agent_request error: {err}");
        "Could not load that request.".to_string()
    })?;
    let request = item.request.as_ref().ok_or("That isn't a request.")?;
    let composed =
        put_together(&SavedWeb(state.web.clone()), &item.engagement_id, request).await?;
    Ok(RequestPreview {
        place: composed.place(),
        effect: composed.effect,
        carries_token: composed.carries_token,
        text: composed.text,
    })
}

/// Sends a request of the agent and saves it with its answer.
pub async fn send_for_agent(
    runner: &ContainerRunner,
    engagement: &Engagement,
    item: &QueueItem,
    request: &AgentRequest,
    login: Option<LoginHeader>,
) -> Result<HttpRow, String> {
    let web = SavedWeb(runner.web.clone());
    let composed = put_together(&web, &engagement.id, request).await?;
    let logins = runner.storage.list_vault_meta(&engagement.id).map_err(|err| {
        tracing::error!("reading the logins for a request failed: {err}");
        "Rift couldn't load the saved logins.".to_string()
    })?;
    let labels: Vec<String> = logins.into_iter().map(|login| login.label).collect();
    let exact = ExactRequest {
        encrypted: composed.encrypted,
        host: composed.host.clone(),
        port: composed.port,
        by_agent: true,
        bytes: written_out(&composed.text, login.as_ref(), &labels)?,
    };
    fits(&exact)?;
    let socket = runner.socket();
    let mut exchange = runner
        .runtime
        .send_exactly(engagement, exact, socket.as_deref())
        .await
        .map_err(not_sent)?;
    if let Some(login) = &login {
        let head = hide_login(&exchange.request_head.bytes, &login.secret, &login.label);
        exchange.request_head = Captured::whole(head);
    }
    let traffic = Traffic {
        engagement_id: engagement.id.clone(),
        origin: TrafficOrigin {
            source: TrafficSource::Agent,
            run_id: Some(item.id.clone()),
            parent_id: request.from,
            login_label: login.map(|login| login.label),
        },
        exchange,
    };
    Ok(runner.web.record_now(traffic).await)
}

fn login_header(
    state: &AppState,
    logins: &[VaultSecretMeta],
    id: &str,
) -> Result<LoginHeader, String> {
    let login = logins
        .iter()
        .find(|login| login.id == id)
        .ok_or("That login isn't there anymore.")?;
    let secret = state.vault.get_secret(id).map_err(|err| {
        tracing::error!("reading a login for a request failed: {err}");
        "That login is locked. Your computer's key store has to allow it.".to_string()
    })?;
    LoginHeader::new(login, &secret)
}

fn plain_host(host: &str) -> Result<String, String> {
    let host = host.trim().trim_start_matches('[').trim_end_matches(']');
    if host.is_empty() || host.contains(['/', '@', ' ', '\t', '\r', '\n']) {
        return Err("Where it goes has to be a host name or an address, without a path.".into());
    }
    Ok(host.to_string())
}

/// Turns the text into the bytes that go out: line ends of the head as HTTP wants them, the login
/// filled in, and the length of the body as it is. Everything else stays as it was written.
/// `labels` are the names of all saved logins, to notice one that wasn't chosen.
fn written_out(
    text: &str,
    login: Option<&LoginHeader>,
    labels: &[String],
) -> Result<Vec<u8>, String> {
    let ends = [("\r\n\r\n", 4), ("\n\n", 2)];
    let end = ends.iter().filter_map(|(end, len)| Some((text.find(end)?, *len))).min();
    let (head, body) = match end {
        Some((at, len)) => (&text[..at], &text[at + len..]),
        None => (text.trim_end_matches(['\r', '\n']), ""),
    };
    let head = head.replace("\r\n", "\n");
    let mut lines = head.split('\n');
    let first = lines.next().unwrap_or_default();
    let mut out = format!("{first}\r\n");
    let named = |line: &str, name: &str| {
        line.split_once(':').is_some_and(|(known, _)| known.trim().eq_ignore_ascii_case(name))
    };

    let mut has_length = false;
    let mut signed_in = false;
    for line in lines {
        // A kept body is whole, without the marks between its chunks, so a copy of a chunked
        // request says its length instead.
        let chunked = named(line, "transfer-encoding")
            && line.split_once(':').is_some_and(|(_, v)| v.trim().eq_ignore_ascii_case("chunked"));
        if chunked || named(line, "content-length") {
            // Two of them are a mistake that is refused, not one that is hidden.
            if has_length {
                return Err("It gives the length of its body more than once.".into());
            }
            has_length = true;
            out.push_str(&format!("Content-Length: {}\r\n", body.len()));
            continue;
        }
        let signs_in = named(line, "authorization") || named(line, "cookie");
        let label = labels.iter().find(|label| signs_in && line.contains(&format!("[{label}]")));
        match (label, login) {
            (Some(label), None) => {
                return Err(format!(
                    "This request names the login {label}. Choose it under As, or take that line out."
                ));
            }
            // Left over from the login it was sent with before.
            (Some(_), Some(login)) if !named(line, login.name) => continue,
            _ => {}
        }
        if let Some(login) = login.filter(|login| named(line, login.name)) {
            if !signed_in {
                out.push_str(&login.line());
                out.push_str("\r\n");
            }
            signed_in = true;
            continue;
        }
        out.push_str(line);
        out.push_str("\r\n");
    }
    if let Some(login) = login.filter(|_| !signed_in) {
        out.push_str(&login.line());
        out.push_str("\r\n");
    }
    if !body.is_empty() && !has_length {
        out.push_str(&format!("Content-Length: {}\r\n", body.len()));
    }
    out.push_str("\r\n");
    out.push_str(body);
    Ok(out.into_bytes())
}

#[cfg(test)]
mod tests {
    use zeroize::Zeroizing;

    use super::*;

    #[test]
    fn a_request_goes_out_as_written_with_its_login_and_length() {
        let login = LoginHeader {
            name: "Authorization",
            lead: "Bearer ",
            label: "User A".into(),
            secret: Zeroizing::new("s3cret-token".into()),
        };
        let text = "POST /a?x=<b> HTTP/1.1\nhOST:  shop.test\nAuthorization: Bearer [User A]\n\
                    Content-Length: 1\n\n{\"n\": 1}\n";
        let labels = ["User A".to_string(), "User B".to_string()];
        let bytes = written_out(text, Some(&login), &labels).unwrap();
        let wanted = "POST /a?x=<b> HTTP/1.1\r\nhOST:  shop.test\r\n\
                      Authorization: Bearer s3cret-token\r\nContent-Length: 9\r\n\r\n{\"n\": 1}\n";
        assert_eq!(String::from_utf8(bytes.clone()).unwrap(), wanted);
        let kept = hide_login(&bytes, &login.secret, &login.label);
        let kept = String::from_utf8(kept).unwrap();
        assert!(kept.contains("Bearer [User A]") && !kept.contains("s3cret"), "{kept}");

        let plain = |text| written_out(text, None, &labels);
        assert_eq!(
            plain("GET / HTTP/1.1\nHost: a\n").unwrap(),
            b"GET / HTTP/1.1\r\nHost: a\r\n\r\n"
        );
        let body = plain("POST / HTTP/1.1\nContent-Length: 0\n\na\r\n\r\nb\n").unwrap();
        assert!(body.ends_with(b"Content-Length: 7\r\n\r\na\r\n\r\nb\n"));
        assert!(plain("GET / HTTP/1.1\nContent-Length: 0\nContent-Length: 4\n\nabcd").is_err());
        assert!(plain("GET / HTTP/1.1\nCookie: [User B]\n\n").is_err());
        let chunked = plain("POST / HTTP/1.1\nTransfer-Encoding: chunked\n\nabc").unwrap();
        assert_eq!(chunked, b"POST / HTTP/1.1\r\nContent-Length: 3\r\n\r\nabc");
        let other = written_out("GET / HTTP/1.1\nCookie: [User B]\n\n", Some(&login), &labels);
        assert!(!String::from_utf8(other.unwrap()).unwrap().contains("User B"));
    }
}
