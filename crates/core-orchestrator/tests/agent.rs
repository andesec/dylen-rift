//! An agent that runs things, against a scripted model and a pretend container.

mod common;

use std::sync::atomic::Ordering;

use common::*;
use core_domain::{
    PermissionDecision, QueueState, RequestFormat, RunsOn, TurnRole, TurnStatus,
};
use core_orchestrator::NewMessage;
use serde_json::{json, Value};
use tokio_util::sync::CancellationToken;

const FORMAT: RequestFormat = RequestFormat::ChatCompletions;

fn run(target: &str) -> Vec<Value> {
    calls("run_tool", json!({ "tool": "httpx", "target": target, "why": "To see what answers" }))
}

fn message(id: &str, text: &str) -> NewMessage {
    NewMessage {
        id: id.into(),
        text: text.into(),
        mentions: Vec::new(),
    }
}

/// What the model got back from its calls, in one request.
fn results(request: &Value) -> Vec<String> {
    request["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|message| message["role"] == "tool")
        .map(|message| message["content"].as_str().unwrap().to_string())
        .collect()
}

#[tokio::test]
async fn it_runs_what_is_allowed_and_hears_about_the_rest() {
    let server = Server::start(|n, _| match n {
        0 => run("app.acme.test"),
        1 => run("evil.example"),
        2 => calls("run_command", json!({ "command": "curl app.acme.test", "why": "" })),
        _ => says(FORMAT, "Done.", 10),
    })
    .await;
    let lab = lab(server, FORMAT, model(), RunsOn::OwnDevice);
    *lab.runner.writes.lock().unwrap() =
        r#"{"url":"http://app.acme.test","host":"app.acme.test","title":"Shop"}"#.into();
    let id = lab.engagement.id.clone();
    let asking = async {
        let mut asked = None;
        until("the command asks", || {
            let open = lab.engine.storage.open_queue_items(&id).unwrap();
            asked = open.into_iter().find(|item| item.state == QueueState::NeedsApproval);
            asked.is_some()
        })
        .await;
        let no = Some("Not now".to_string());
        lab.engine
            .queue
            .decide(&asked.unwrap().id, PermissionDecision::Deny, None, no)
            .unwrap();
    };
    let (thread, ()) = tokio::join!(lab.say(lab.thread(), "Look around"), asking);

    assert_eq!(lab.runner.started().len(), 1);
    let told = results(lab.server.sent().last().unwrap());
    assert_eq!(told.len(), 3);
    assert!(told[0].contains("Shop"), "{}", told[0]);
    assert!(told[1].contains("evil.example"), "{}", told[1]);
    assert!(told[2].contains("Not now"), "{}", told[2]);
    assert_eq!(lab.turns(&thread).last().unwrap().content, "Done.");
}

#[tokio::test]
async fn it_reads_an_answer_without_what_is_secret_or_personal_in_it() {
    let server = Server::start(|n, _| match n {
        0 => calls(
            "send_request",
            json!({ "address": "http://app.acme.test/api/me", "why": "To see who that is" }),
        ),
        1 => calls("read_request", json!({ "id": 1, "part": "answer" })),
        2 => calls("send_request", json!({ "from": 1, "method": "DELETE", "why": "" })),
        _ => says(FORMAT, "Done.", 10),
    })
    .await;
    let lab = lab(server, FORMAT, model(), RunsOn::Cloud);
    *lab.runner.answers.lock().unwrap() =
        r#"{"id":104,"email":"amina@mail.example","token":"opaque-session-1"}"#.into();
    lab.say(lab.thread(), "Who is signed in?").await;

    assert_eq!(lab.runner.sent.lock().unwrap().len(), 1);
    let last = lab.server.sent().last().unwrap().clone();
    let told = results(&last);
    assert_eq!(told.len(), 3);
    for answer in &told[..2] {
        for kept in ["104", "[EMAIL_1]", "[TOKEN_"] {
            assert!(answer.contains(kept), "{kept} not in {answer}");
        }
    }
    assert!(told[2].contains("unknown field `method`"), "{}", told[2]);
    let all = last.to_string();
    for hidden in ["amina@", "opaque-session-1", "fresh-session"] {
        assert!(!all.contains(hidden), "{hidden} in {all}");
    }
}

#[tokio::test]
async fn stop_leaves_nothing_running() {
    let server = Server::start(|_, _| run("app.acme.test")).await;
    let lab = lab(server, FORMAT, model(), RunsOn::OwnDevice);
    lab.runner.keeps_running.store(true, Ordering::SeqCst);
    let (thread, _) =
        lab.engine.add_message(lab.thread(), message("m1", "Go")).await.ok().unwrap();
    let cancel = CancellationToken::new();
    let stopping = async {
        until("it runs", || lab.runner.started().len() == 1).await;
        cancel.cancel();
    };
    tokio::join!(lab.engine.answer(&thread.id, &cancel, &Quiet), stopping);
    assert!(lab.engine.storage.open_queue_items(&lab.engagement.id).unwrap().is_empty());
    assert_eq!(lab.server.sent().len(), 1, "the model isn't asked again");
    let turns = lab.turns(&thread);
    assert_eq!(turns[turns.len() - 2].role, TurnRole::Tool, "what happened is kept");
    assert_eq!(turns.last().unwrap().status, TurnStatus::Stopped);
}

#[tokio::test]
async fn an_interrupted_run_goes_on_without_repeating_anything() {
    let server = Server::start(|n, _| match n {
        0 => run("app.acme.test"),
        _ => says(FORMAT, "Done.", 10),
    })
    .await;
    let lab = lab(server, FORMAT, model(), RunsOn::OwnDevice);
    lab.runner.keeps_running.store(true, Ordering::SeqCst);
    let (thread, _) =
        lab.engine.add_message(lab.thread(), message("m1", "Go")).await.ok().unwrap();
    // Rift closes while the tool runs: the answer just ends, and the start of the app cleans up.
    let never = CancellationToken::new();
    tokio::select! {
        () = lab.engine.answer(&thread.id, &never, &Quiet) => unreachable!(),
        () = until("it runs", || lab.runner.started().len() == 1) => {}
    }
    lab.engine.queue.recover().unwrap();

    lab.engine.prepare_retry(&thread.id).ok().unwrap();
    lab.engine.answer(&thread.id, &CancellationToken::new(), &Quiet).await;
    assert_eq!(lab.runner.started().len(), 1);
    let told = results(lab.server.sent().last().unwrap());
    assert!(told[0].contains("may have partly run"), "{}", told[0]);
    assert_eq!(lab.turns(&thread).last().unwrap().content, "Done.");
}

#[tokio::test]
async fn messages_and_limits_apply_between_steps() {
    let server = Server::start(|_, _| run("app.acme.test")).await;
    let lab = lab(server, FORMAT, model(), RunsOn::OwnDevice);
    let mut scope = lab.engagement.scope.clone();
    scope.auto_pause_steps = Some(3);
    lab.engine
        .storage
        .update_engagement_scope(&lab.engagement.id, &scope, lab.engagement.container_mode)
        .unwrap();
    let thread = lab.thread();
    lab.engine.offer(&thread.id, vec![message("m2", "Skip the images")]);
    let thread = lab.say(thread, "Go").await;

    let sent = lab.server.sent();
    assert_eq!(sent.len(), 3);
    assert!(!sent[0].to_string().contains("Skip the images"));
    assert!(sent[1].to_string().contains("Skip the images"));
    assert_eq!(lab.turns(&thread).last().unwrap().status, TurnStatus::Paused);

    // Going on starts a new count, and doesn't show the model the pause.
    lab.engine.prepare_retry(&thread.id).ok().unwrap();
    lab.engine.answer(&thread.id, &CancellationToken::new(), &Quiet).await;
    assert_eq!(lab.server.sent().len(), 6);
}

#[tokio::test]
async fn a_new_message_replaces_what_was_interrupted() {
    let server = Server::start(|n, _| match n {
        0 => run("app.acme.test"),
        _ => says(FORMAT, "Fine.", 10),
    })
    .await;
    let lab = lab(server, FORMAT, model(), RunsOn::OwnDevice);
    lab.engine.queue.pause_queue(&lab.engagement.id, true).unwrap();
    let (thread, _) =
        lab.engine.add_message(lab.thread(), message("m1", "Go")).await.ok().unwrap();
    let open = || lab.engine.storage.open_queue_items(&lab.engagement.id).unwrap();
    let never = CancellationToken::new();
    tokio::select! {
        () = lab.engine.answer(&thread.id, &never, &Quiet) => unreachable!(),
        () = until("it waits", || !open().is_empty()) => {}
    }
    let thread = lab.say(thread, "Something else").await;
    assert!(open().is_empty());
    assert!(lab.runner.started().is_empty());
    let told = results(lab.server.sent().last().unwrap());
    assert_eq!(told.len(), 1, "every call has a result, or providers refuse the chat");
    assert_eq!(lab.turns(&thread).last().unwrap().content, "Fine.");
}
