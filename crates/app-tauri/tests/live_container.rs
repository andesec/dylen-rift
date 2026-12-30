//! Tries the real thing: container, firewall and tools, against a practice lab made for this and
//! removed again. Needs a running container engine and a few minutes, so it only runs when asked:
//!
//! `cargo test -p app-tauri --test live_container -- --ignored --nocapture`

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use chrono::{Timelike, Utc};
use core_domain::{
    AutonomyMode, ContainerIsolationMode, Engagement, EngagementPreset, ExchangeOutcome,
    PermissionDecision, QueueItem, QueueState, RunJob, RunOutcome, ScopePolicy, SecretKind,
    TestingHours, Traffic, TrafficSource, VaultSecretMeta,
};
use core_orchestrator::{Ask, Queue, What};
use core_security::{EncryptedVault, InMemoryMasterKeyProvider};
use core_skills::SkillRegistry;
use core_storage::Storage;
use dylen_rift_lib::runs::{send_message, ContainerRunner, RunScreens};
use dylen_rift_lib::runtime::labs::launch_juice_shop_lab;
use dylen_rift_lib::runtime::{ExecutionBackend, LocalContainerBackend};
use dylen_rift_lib::web::WebTraffic;
use serde_json::json;

struct Live {
    runtime: Arc<LocalContainerBackend>,
    storage: Arc<Storage>,
    vault: Arc<EncryptedVault>,
    queue: Arc<Queue>,
    /// Everything that passed a Gateway.
    passed: Arc<Mutex<Vec<Traffic>>>,
    dir: std::path::PathBuf,
}

fn engagement(mode: ContainerIsolationMode, preset: EngagementPreset, target: &str) -> Engagement {
    let (id, slug) = Engagement::generate_id_and_slug();
    Engagement {
        id,
        slug,
        name: "Live check".into(),
        preset,
        focus_goals: String::new(),
        container_mode: mode,
        autonomy_mode: AutonomyMode::CoPilot,
        scope: ScopePolicy {
            allowed_targets: vec![target.into()],
            max_requests_per_sec: 150,
            ..ScopePolicy::default()
        },
        created_at: Utc::now(),
        updated_at: Utc::now(),
    }
}

fn live() -> Live {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..").canonicalize().unwrap();
    let dir = std::env::temp_dir().join(format!("rift-live-{}", uuid::Uuid::new_v4()));
    let key = Box::new(InMemoryMasterKeyProvider::random());
    let vault = Arc::new(EncryptedVault::open(dir.join("vault.enc"), key).unwrap());
    let storage = Arc::new(Storage::open_in_memory().unwrap());
    let runtime = Arc::new(LocalContainerBackend::new(root.clone()));
    let passed: Arc<Mutex<Vec<Traffic>>> = Arc::default();
    let heard = passed.clone();
    runtime.on_traffic(move |traffic| heard.lock().unwrap().push(traffic));
    let runner = ContainerRunner {
        runtime: runtime.clone(),
        storage: storage.clone(),
        screens: Arc::new(RunScreens::default()),
        web: WebTraffic::new(storage.clone(), vault.clone(), dir.clone()),
    };
    let queue = Queue::new(
        storage.clone(),
        vault.clone(),
        Arc::new(SkillRegistry::load_from_dir(&root.join("skills")).unwrap()),
        Arc::new(runner),
        Box::new(Utc::now),
        tokio::runtime::Handle::current(),
    );
    queue.watch_the_clock();
    Live {
        runtime,
        storage,
        vault,
        queue,
        passed,
        dir,
    }
}

impl Live {
    /// Starts something, with the user's approval.
    fn start(&self, engagement: &Engagement, ask: Ask) -> QueueItem {
        let item = self.queue.submit(&engagement.id, ask).unwrap();
        assert_ne!(item.state, QueueState::Blocked, "{:?}", item.note);
        if item.state == QueueState::NeedsApproval {
            self.queue.decide(&item.id, PermissionDecision::AllowOnce, None, None).unwrap();
        }
        item
    }

    async fn reaches(&self, item: &QueueItem, wanted: impl Fn(QueueState) -> bool) -> QueueItem {
        let since = Instant::now();
        loop {
            let now = self.storage.get_queue_item(&item.id).unwrap();
            if wanted(now.state) {
                return now;
            }
            assert!(
                since.elapsed() < Duration::from_secs(300),
                "{} is still {:?}: {:?}",
                now.title,
                now.state,
                self.queue.view(&now.engagement_id).unwrap().hold
            );
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    }

    async fn finish(&self, engagement: &Engagement, ask: Ask) -> QueueItem {
        let since = Instant::now();
        let item = self.start(engagement, ask);
        let item = self.reaches(&item, QueueState::is_over).await;
        println!(
            "[{:>5.1} s] {:?} {}",
            since.elapsed().as_secs_f32(),
            item.state,
            item.result.as_ref().map_or("", |r| &r.summary)
        );
        item
    }

    /// Runs a command and returns what it printed.
    async fn shell(&self, engagement: &Engagement, command: &str) -> String {
        let item = self.finish(engagement, Ask::by_user(What::Command(command.into()))).await;
        self.storage
            .get_terminal_block(&engagement.id, &item.id)
            .unwrap()
            .output_scrubbed
            .trim()
            .to_string()
    }

    async fn tool(
        &self,
        engagement: &Engagement,
        tool: &str,
        target: &str,
        options: serde_json::Value,
    ) -> QueueItem {
        self.finish(engagement, tool_run(tool, target, options)).await
    }

    fn save_scope(&self, engagement: &mut Engagement, change: impl FnOnce(&mut ScopePolicy)) {
        change(&mut engagement.scope);
        self.storage
            .update_engagement_scope(&engagement.id, &engagement.scope, engagement.container_mode)
            .unwrap();
    }

    async fn clean_up(&self, engagement: &Engagement) {
        self.queue.stop_all(&engagement.id);
        self.runtime.cleanup_engagement(engagement, None).await.unwrap();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn tool_run(tool: &str, target: &str, options: serde_json::Value) -> Ask {
    Ask::by_user(What::Tool {
        tool_id: tool.into(),
        target: target.into(),
        options: serde_json::from_value(options).unwrap(),
    })
}

/// Tries to open a connection without naming the address in a way the first check would see, so
/// only the firewall can stop it. "stopped" is a packet nobody answered, not a refusal.
fn connect(host: &str, port: u16) -> String {
    let parts: Vec<&str> = host.split('.').collect();
    let (names, joined) = if parts.len() == 4 {
        let names: Vec<String> =
            parts.iter().enumerate().map(|(n, part)| format!("p{n}={part}")).collect();
        (names.join("; "), "$p0.$p1.$p2.$p3".to_string())
    } else {
        ("true".into(), host.to_string())
    };
    format!(
        "{names}; timeout 3 bash -c \"exec 3<>/dev/tcp/{joined}/{port}\" 2>/dev/null; \
         case $? in 0) echo connected;; 124) echo stopped;; *) echo refused;; esac"
    )
}

const PROCESSES: &str = "ps -u $(id -u) -o comm= | sort | uniq | grep -vE '^(bash|ps|sort|uniq|grep|tr)$' | tr '\n' ' '; true";

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs a container engine"]
async fn a_lab_is_reachable_and_nothing_else_is() {
    let live = live();
    let mut lab = engagement(
        ContainerIsolationMode::Dedicated,
        EngagementPreset::PracticeLab,
        "juice-shop:3000",
    );
    live.storage.create_engagement(&lab).unwrap();
    let progress = |line: &str| println!("  {line}");
    let launched = launch_juice_shop_lab(&live.runtime, &lab, None, None, &progress).await;
    let launched = match launched {
        Ok(launched) => launched,
        Err(err) => {
            live.clean_up(&lab).await;
            panic!("{err}");
        }
    };
    live.save_scope(&mut lab, |scope| *scope = launched.updated_scope);
    let checks = tokio::spawn({
        let lab = lab.clone();
        async move {
            // Everything in here may fail; the lab is removed either way.
            let result = tokio::spawn(check_lab(live, lab)).await;
            result.map_err(|err| err.to_string())
        }
    });
    let result = checks.await.unwrap();
    // A new backend, because the first one went with the checks.
    let after = self::live();
    after.clean_up(&lab).await;
    result.unwrap();
}

async fn check_lab(live: Live, mut lab: Engagement) {
    println!("firewall");
    let web = "for n in $(seq 30); do curl -s -m 5 -o /dev/null -w '%{http_code}' http://juice-shop:3000 && break; sleep 1; done";
    assert_eq!(live.shell(&lab, web).await.trim_start_matches("000"), "200");
    assert_eq!(live.shell(&lab, &connect("juice-shop", 3000)).await, "connected");
    assert_eq!(live.shell(&lab, &connect("juice-shop", 3001)).await, "stopped", "another port");
    assert_eq!(live.shell(&lab, &connect("1.1.1.1", 443)).await, "stopped", "the internet");
    assert_eq!(live.shell(&lab, &connect("169.254.169.254", 80)).await, "stopped", "metadata");
    let lookup = "d=example; getent hosts $d.com > /dev/null && echo found || echo refused";
    assert_eq!(live.shell(&lab, lookup).await, "refused", "a name outside the scope");

    let other_resolver = "r=1.1; s=@$r; dig +short +time=2 +tries=1 \"$s.$r\" juice-shop | head -c 4";
    assert!(!live.shell(&lab, other_resolver).await.is_empty(), "a tool's own resolver");

    println!("gateway");
    live.save_scope(&mut lab, |scope| scope.excluded_targets.push("/admin/delete/*".into()));
    live.passed.lock().unwrap().clear();
    // Written so that only the Gateway can tell which path it is.
    for way in ["", "--noproxy '*'", "--http1.0", "--path-as-is"] {
        for path in ["$p/7", "x/../$p/7", "%61dmi$n/delete/7"] {
            let ask = format!(
                "n=n; p=admi$n; p=$p/delete; curl -s -m 5 -o /dev/null -w '%{{http_code}}' {way} \
                 http://juice-shop:3000/{path}; true"
            );
            assert_eq!(live.shell(&lab, &ask).await, "000", "{way} {path} got an answer");
        }
    }
    let blocked = std::mem::take(&mut *live.passed.lock().unwrap());
    let blocked = blocked.iter().filter(|traffic| {
        traffic.origin.source == TrafficSource::You
            && traffic.origin.run_id.is_some()
            && matches!(traffic.exchange.outcome, ExchangeOutcome::Blocked { .. })
    });
    assert_eq!(blocked.count(), 12, "every one of them was stopped at the Gateway");
    let foreign = "h=someone; curl -s -m 5 -o /dev/null -w '%{http_code}' -H \"Host: $h-else.org\" \
                   http://juice-shop:3000/; true";
    assert_eq!(live.shell(&lab, foreign).await, "000", "a foreign name");
    let udp = "timeout 3 bash -c 'echo x > /dev/udp/juice-shop/3000' 2>/dev/null && echo sent || echo stopped";
    assert_eq!(live.shell(&lab, udp).await, "stopped", "UDP");
    assert_eq!(live.shell(&lab, web).await, "200", "everything else goes on");
    let answered = live.passed.lock().unwrap().pop().unwrap().exchange;
    assert_eq!(answered.outcome, ExchangeOutcome::Answered { status: Some(200) });
    assert_eq!(answered.host, "juice-shop");
    assert!(answered.answer_body.size > 0);
    live.save_scope(&mut lab, |scope| scope.excluded_targets.clear());

    println!("tools");
    let outcome = |item: &QueueItem| item.result.as_ref().unwrap().outcome;
    let httpx = live.tool(&lab, "httpx", "juice-shop:3000", json!({})).await;
    assert_eq!(outcome(&httpx), RunOutcome::Found, "{httpx:?}");
    let nmap = live.tool(&lab, "nmap", "juice-shop:3000", json!({})).await;
    assert_eq!(outcome(&nmap), RunOutcome::Found, "{nmap:?}");
    let ip = live.shell(&lab, "getent hosts juice-shop | cut -d' ' -f1").await;
    let closed = format!("rift-runner find-ports --ports 3000 {ip} -- true; rift-runner find-ports --ports 3001 {ip} -- true");
    let closed = live.shell(&lab, &closed).await;
    assert!(closed.contains("port 3000") && !closed.contains("port 3001"), "{closed}");
    let dnsx = live.tool(&lab, "dnsx", "juice-shop:3000", json!({})).await;
    assert_eq!(outcome(&dnsx), RunOutcome::Found, "{dnsx:?}");
    let ffuf = live.tool(&lab, "ffuf", "juice-shop:3000", json!({ "wordlist": "quick" })).await;
    assert_eq!(outcome(&ffuf), RunOutcome::Found, "{ffuf:?}");

    println!("side by side");
    let limit = 40;
    live.save_scope(&mut lab, |scope| scope.max_requests_per_sec = limit);
    live.passed.lock().unwrap().clear();
    let scan = || tool_run("ffuf", "juice-shop:3000", json!({ "wordlist": "quick" }));
    let first = live.start(&lab, scan());
    live.reaches(&first, |state| state == QueueState::Running).await;
    let second = live.start(&lab, scan());
    live.queue.run_alongside(&second.id).unwrap();
    live.reaches(&second, |state| state == QueueState::Running).await;
    assert_eq!(live.storage.get_queue_item(&first.id).unwrap().state, QueueState::Running);
    for scan in [&first, &second] {
        let ended = live.reaches(scan, QueueState::is_over).await;
        assert_eq!(outcome(&ended), RunOutcome::Found, "{ended:?}");
    }
    let passed = std::mem::take(&mut *live.passed.lock().unwrap());
    let lost = passed
        .iter()
        .filter(|traffic| matches!(traffic.exchange.outcome, ExchangeOutcome::NoAnswer { .. }));
    assert_eq!(lost.count(), 0, "requests that got no answer");
    let mut starts: Vec<_> = passed.iter().map(|traffic| traffic.exchange.started_at).collect();
    starts.sort();
    let second = chrono::Duration::seconds(1);
    let fullest = (0..starts.len())
        .map(|from| starts[from..].iter().take_while(|at| **at < starts[from] + second).count())
        .max()
        .unwrap();
    println!("{} requests, at most {fullest} in a second", starts.len());
    // Between its turn and its start a request can be late by a few milliseconds.
    assert!(fullest <= limit as usize + 2, "{fullest} in one second");
    live.save_scope(&mut lab, |scope| scope.max_requests_per_sec = 150);

    let nuclei =
        live.tool(&lab, "nuclei", "juice-shop:3000", json!({ "tags": "swagger,exposure" })).await;
    assert!(
        matches!(outcome(&nuclei), RunOutcome::Found | RunOutcome::NothingFound),
        "{nuclei:?}"
    );
    assert!(live.queue.submit(&lab.id, tool_run("subfinder", "juice-shop", json!({}))).is_err());

    println!("logins");
    live.vault.set_secret("token", Some(lab.id.clone()), "live-check-token".into()).unwrap();
    live.storage
        .upsert_vault_meta(&VaultSecretMeta {
            id: "token".into(),
            engagement_id: Some(lab.id.clone()),
            handle: "vault://live/token".into(),
            label: "User A".into(),
            username: String::new(),
            kind: SecretKind::ApiToken,
            notes: String::new(),
            created_at: Utc::now(),
        })
        .unwrap();
    live.passed.lock().unwrap().clear();
    let ask = Ask {
        login: Some("User A".into()),
        ..Ask::by_user(What::Command(
            "curl -s -o /dev/null -H \"$RIFT_AUTH_HEADER\" http://juice-shop:3000/".into(),
        ))
    };
    live.finish(&lab, ask).await;
    let sent = live.passed.lock().unwrap().pop().unwrap().exchange.request_head.bytes;
    let sent = String::from_utf8(sent).unwrap();
    assert!(sent.contains("Authorization: Bearer [User A]"), "{sent}");
    let ask = Ask {
        login: Some("User A".into()),
        ..Ask::by_user(What::Command("echo ${#RIFT_AUTH_HEADER} $RIFT_AUTH_HEADER".into()))
    };
    let item = live.finish(&lab, ask).await;
    let shown = live.storage.get_terminal_block(&lab.id, &item.id).unwrap().output_scrubbed;
    assert!(shown.starts_with("38 ") && !shown.contains("live-check-token"), "{shown}");

    println!("stopping");
    for ask in [
        tool_run("ffuf", "juice-shop:3000", json!({ "wordlist": "large" })),
        tool_run("nuclei", "juice-shop:3000", json!({})),
        Ask::by_user(What::Command("sleep 200 & sleep 300".into())),
        Ask::by_user(What::Command("trap '' INT TERM; sleep 200; sleep 300".into())),
    ] {
        let item = live.start(&lab, ask);
        live.reaches(&item, |state| state == QueueState::Running).await;
        tokio::time::sleep(Duration::from_secs(3)).await;
        let since = Instant::now();
        live.queue.stop(&item.id).unwrap();
        let ended = live.reaches(&item, QueueState::is_over).await;
        println!("[{:>5.1} s] stopped {}", since.elapsed().as_secs_f32(), ended.title);
        assert_eq!(ended.state, QueueState::Stopped);
        assert_eq!(live.shell(&lab, PROCESSES).await, "", "{} left something", ended.title);
    }

    println!("encryption");
    live.save_scope(&mut lab, |scope| scope.allowed_targets.push("127.0.0.1:4443".into()));
    let server = "openssl req -x509 -newkey rsa -nodes -subj /CN=old -days 2 -keyout key \
                  -out crt 2>/dev/null; openssl s_server -accept 4443 -www -key key -cert crt";
    let certificate = |old: &str| {
        format!(
            "({server} {old} >/dev/null 2>&1 &) ; sleep 2; \
             curl -s -m 9 -o /dev/null -w '%{{http_code}}' https://127.0.0.1:4443/"
        )
    };
    for (old, problem) in [("", "signed its certificate itself"), (
        "-tls1 -cipher ALL:@SECLEVEL=0",
        "TLS 1.0, which is outdated",
    )] {
        live.passed.lock().unwrap().clear();
        assert_eq!(live.shell(&lab, &certificate(old)).await, "200", "a server with {old:?}");
        let remark = live.passed.lock().unwrap().pop().unwrap().exchange.remark;
        assert!(remark.as_ref().is_some_and(|remark| remark.contains(problem)), "{remark:?}");
    }
    let nmap = format!(
        "({server} >/dev/null 2>&1 &) ; sleep 2; \
         rift-runner find-ports --ports 4443 127.0.0.1 -- nmap -sT -sV -n -Pn"
    );
    let nmap = live.shell(&lab, &nmap).await;
    assert!(nmap.contains("certificate for old"), "{nmap}");
    live.save_scope(&mut lab, |scope| {
        scope.allowed_targets.pop();
    });

    println!("testing hours");
    let now = Utc::now();
    let minute = (now.hour() * 60 + now.minute()) as u16;
    let hours = |open: bool| TestingHours {
        enabled: true,
        start_minute_utc: (minute + if open { 1380 } else { 120 }) % 1440,
        end_minute_utc: (minute + if open { 120 } else { 180 }) % 1440,
    };
    let ask = tool_run("ffuf", "juice-shop:3000", json!({ "wordlist": "common" }));
    let scan = live.start(&lab, ask);
    live.reaches(&scan, |state| state == QueueState::Running).await;
    tokio::time::sleep(Duration::from_secs(4)).await;
    for open in [false, true] {
        live.save_scope(&mut lab, |scope| scope.testing_hours = hours(open));
        live.runtime.apply_scope(&lab, None).await.unwrap();
        live.queue.scope_changed(&lab.id, false);
        if !open {
            live.reaches(&scan, |state| state == QueueState::HeldByHours).await;
            tokio::time::sleep(Duration::from_secs(4)).await;
            live.queue.resume_held(&lab.id);
            let held = live.storage.get_queue_item(&scan.id).unwrap();
            assert_eq!(held.state, QueueState::HeldByHours);
        }
    }
    let scan = live.reaches(&scan, QueueState::is_over).await;
    println!("{:?} {}", scan.state, scan.result.as_ref().unwrap().summary);
    assert_eq!(scan.state, QueueState::Finished);
    assert_eq!(live.shell(&lab, &connect("juice-shop", 3000)).await, "connected");
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs a container engine"]
async fn engagements_in_the_shared_container_keep_to_their_own_scope() {
    let live = Arc::new(live());
    let one = engagement(ContainerIsolationMode::Shared, EngagementPreset::WebAppApi, "example.com");
    let two = engagement(ContainerIsolationMode::Shared, EngagementPreset::WebAppApi, "example.org");
    for engagement in [&one, &two] {
        live.storage.create_engagement(engagement).unwrap();
        let status = live
            .runtime
            .provision_for_engagement(engagement, None, &|line| println!("  {line}"))
            .await
            .unwrap();
        assert!(status.self_test.as_ref().is_some_and(|test| test.passed), "{status:?}");
    }
    let result = tokio::spawn({
        let (live, one, two) = (live.clone(), one.clone(), two.clone());
        async move {
            let ask = |name: &str| {
                // Written so that only the container can tell which host it is.
                let name = name.replace("example", "exam'ple'");
                format!("d={name}; curl -s -m 8 -o /dev/null -w '%{{http_code}}' $d; true")
            };
            assert_eq!(live.shell(&one, &ask("example.com")).await, "200");
            assert_eq!(live.shell(&two, &ask("example.com")).await, "000", "the other's target");
            assert_eq!(live.shell(&two, &ask("example.org")).await, "200");
            for way in ["", "--noproxy '*'"] {
                let safely = format!(
                    "curl -s {way} -m 8 -o /dev/null -w '%{{http_code}}' https://example.org; true"
                );
                assert_eq!(live.shell(&two, &safely).await, "200", "encrypted {way}");
            }
            let home = format!("ls {} 2>&1 | tail -c 18", one.workspace_dir());
            assert_eq!(live.shell(&two, &home).await, "Permission denied");

            // What runs ends when the connection to Rift does, as when Rift crashes.
            let (stdin, stdout) = live.runtime.open_run_exec_stream(&one, None).await.unwrap();
            let pipe = Arc::new(tokio::sync::Mutex::new(stdin));
            let job = RunJob {
                engagement_slug: one.slug.clone(),
                command: "sleep 400".into(),
                env: Vec::new(),
                slot: 0,
                cols: 80,
                rows: 24,
            };
            send_message(&pipe, &job).await.unwrap();
            tokio::time::sleep(Duration::from_secs(2)).await;
            assert_eq!(live.shell(&one, PROCESSES).await, "sleep");
            drop((pipe, stdout));
            tokio::time::sleep(Duration::from_secs(2)).await;
            assert_eq!(live.shell(&one, PROCESSES).await, "", "it outlived the connection");
        }
    })
    .await;
    for engagement in [&one, &two] {
        live.clean_up(engagement).await;
    }
    result.unwrap();
}
