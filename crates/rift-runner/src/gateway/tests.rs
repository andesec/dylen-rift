//! Drives the Gateway with raw bytes against a small server on this computer, and looks at what
//! the server got to see.

use std::sync::Mutex;
use std::time::Duration;

use tokio::io::AsyncReadExt;
use tokio::net::TcpListener;

use core_domain::{SlotUse, TroubleCause};

use super::*;

struct Lab {
    gateway: Arc<Gateway>,
    events: mpsc::Receiver<GatewayEvent>,
    change_scope: watch::Sender<Arc<ScopePolicy>>,
    target: SocketAddr,
    /// Everything the server received.
    got: Arc<Mutex<Vec<u8>>>,
}

const ANSWER: &str = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok";

/// A server that answers whenever what it got ends like a whole request.
async fn lab(change: impl FnOnce(&mut ScopePolicy)) -> Lab {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let target = listener.local_addr().unwrap();
    let got: Arc<Mutex<Vec<u8>>> = Arc::default();
    tokio::spawn({
        let got = got.clone();
        async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                let got = got.clone();
                tokio::spawn(async move {
                    let mut chunk = [0; 4096];
                    while let Ok(count @ 1..) = stream.read(&mut chunk).await {
                        got.lock().unwrap().extend_from_slice(&chunk[..count]);
                        if chunk[..count].ends_with(b"\r\n\r\n") || chunk[..count].ends_with(b"end")
                        {
                            stream.write_all(ANSWER.as_bytes()).await.unwrap();
                        }
                    }
                });
            }
        }
    });
    let mut scope = ScopePolicy {
        allowed_targets: vec![target.to_string(), format!("localhost:{}", target.port())],
        excluded_targets: vec!["/admin/delete/*".into()],
        ..ScopePolicy::default()
    };
    change(&mut scope);
    let (change_scope, scope) = watch::channel(Arc::new(scope));
    let (sender, events) = mpsc::channel(64);
    let authority = Authority::new().unwrap();
    let gateway = Gateway::new(scope, authority, sender, 1_000);
    Lab { gateway, events, change_scope, target, got }
}

impl Lab {
    /// A program's connection. `led` means the firewall brought it, so it knows of no proxy.
    async fn open(&self, led: bool) -> TcpStream {
        let door = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let client = TcpStream::connect(door.local_addr().unwrap()).await.unwrap();
        let (inside, _) = door.accept().await.unwrap();
        let (gateway, target) = (self.gateway.clone(), self.target);
        tokio::spawn(async move {
            if led {
                gateway.caught(inside, 1, target).await;
            } else {
                http::serve(&gateway, Pipe::new(inside), 1, http::Route::Proxy).await;
            }
        });
        client
    }

    /// Sends bytes, says that there won't be more, and returns everything that came back.
    async fn say(&self, led: bool, bytes: &str) -> String {
        let mut client = self.open(led).await;
        let _ = client.write_all(bytes.as_bytes()).await;
        let _ = client.shutdown().await;
        let mut back = Vec::new();
        let read = client.read_to_end(&mut back);
        let _ = tokio::time::timeout(Duration::from_secs(5), read).await.expect("it hung");
        String::from_utf8(back).unwrap()
    }

    fn got(&self) -> String {
        String::from_utf8(std::mem::take(&mut *self.got.lock().unwrap())).unwrap()
    }

    async fn outcome(&mut self) -> Exchange {
        match self.events.recv().await {
            Some(GatewayEvent::Seen { exchange }) => exchange,
            other => panic!("{other:?}"),
        }
    }
}

#[tokio::test]
async fn nothing_reaches_an_excluded_path_or_a_foreign_name() {
    let mut lab = lab(|_| {}).await;
    let at = lab.target;
    let port = at.port();
    let refused = [
        format!("GET /admin/delete/7 HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        format!("GET /%61dmin/x/..//DELETE/7 HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        format!("GET /shop#/../admin/delete/7 HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        format!("GET http://{at}/admin/delete/7 HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        "GET /shop HTTP/1.1\r\nHost: someone-else.org\r\n\r\n".into(),
        format!("GET /shop HTTP/1.1\r\nHost: someone-else.org@{at}\r\n\r\n"),
        format!("GET http://someone-else.org/shop HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        format!("GET /shop HTTP/1.1\r\nHost: {at}\r\nHost: someone-else.org\r\n\r\n"),
        format!("GET /shop HTTP/1.1\r\nHost: {at}\r\nX-Forwarded-Host: someone-else.org\r\n\r\n"),
        format!("GET /shop HTTP/1.1\r\nHost: {at}\r\nX-Original-URL: /admin/delete/7\r\n\r\n"),
        // Bodies that could hide a second request.
        format!("POST /shop HTTP/1.1\r\nHost: {at}\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /admin/delete/7 HTTP/1.1\r\n\r\n"),
        format!("POST /shop HTTP/1.1\r\nHost: {at}\r\nContent-Length: 0\r\nContent-Length: 40\r\n\r\n"),
        format!("POST /shop HTTP/1.1\r\nHost: {at}\r\nContent-Length: +0\r\n\r\n"),
        format!("POST /shop HTTP/1.1\r\nHost: {at}\r\nTransfer-Encoding: xchunked\r\n\r\n"),
        format!("POST /shop HTTP/1.1\r\nHost: {at}\r\nTransfer-Encoding : chunked\r\n\r\n"),
        format!("GET /shop HTTP/1.1\r\nHost: {at}\r\nX: 1\r\n folded: 2\r\n\r\n"),
        // Not HTTP as Rift reads it, but a forgiving server might answer.
        "GET /admin/delete/7\r\n\r\n".into(),
        " GET /admin/delete/7 HTTP/1.1\r\n\r\n".into(),
        "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n".into(),
        "anything at all\r\n\r\n".into(),
    ];
    for request in &refused {
        assert_eq!(lab.say(true, request).await, "", "{request:?} was answered");
        assert_eq!(lab.got(), "", "{request:?} got through");
        let outcome = lab.outcome().await.outcome;
        assert!(matches!(outcome, ExchangeOutcome::Blocked { .. }), "{request:?}: {outcome:?}");
    }
    for request in [
        format!("GET http://{at}/admin/delete/7 HTTP/1.1\r\nHost: {at}\r\n\r\n"),
        format!("GET http://localhost:{port}/Admin/delete HTTP/1.1\r\nHost: localhost\r\n\r\n"),
        format!("GET http://{at}/shop HTTP/1.1\r\nHost: someone-else.org\r\n\r\n"),
        "GET http://someone-else.org/shop HTTP/1.1\r\nHost: someone-else.org\r\n\r\n".into(),
        format!("CONNECT someone-else.org:{port} HTTP/1.1\r\n\r\n"),
        format!("CONNECT {}:{} HTTP/1.1\r\n\r\n", at.ip(), port ^ 1),
        "CONNECT 169.254.169.254:80 HTTP/1.1\r\n\r\n".into(),
    ] {
        assert_eq!(lab.say(false, &request).await, "", "{request:?} was answered");
        assert_eq!(lab.got(), "", "{request:?} got through");
        let outcome = lab.outcome().await.outcome;
        assert!(matches!(outcome, ExchangeOutcome::Blocked { .. }), "{request:?}: {outcome:?}");
    }
}

#[tokio::test]
async fn a_foreign_name_is_stopped_without_excluded_paths_too() {
    let mut lab = lab(|scope| scope.excluded_targets.clear()).await;
    let long = "a".repeat(20_000);
    for request in [
        format!("GET /?{long} HTTP/1.1\r\nHost: someone-else.org\r\n\r\n"),
        " GET / HTTP/1.1\r\nHost: someone-else.org\r\n\r\n".into(),
        "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n".into(),
    ] {
        lab.say(true, &request).await;
        assert_eq!(lab.got(), "", "{:?} got through", &request[..20]);
        let outcome = lab.outcome().await.outcome;
        assert!(matches!(outcome, ExchangeOutcome::Blocked { .. }), "{outcome:?}");
    }
    let whole_server = format!("OPTIONS * HTTP/1.1\r\nHost: {}\r\n\r\n", lab.target);
    assert_eq!(lab.say(true, &whole_server).await, ANSWER);
}

#[tokio::test]
async fn trying_ports_ends_with_the_program_that_asked() {
    let lab = lab(|scope| {
        scope.allowed_targets = vec!["127.0.0.1".into()];
        scope.max_requests_per_sec = 20;
    })
    .await;
    let (client, inside) = tokio::io::duplex(4096);
    let gateway = lab.gateway.clone();
    let trying = tokio::spawn(async move {
        gateway.find_ports(Pipe::new(inside), 1, "127.0.0.1", "1-65535").await;
    });
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert!(!trying.is_finished());
    drop(client);
    tokio::time::timeout(Duration::from_secs(5), trying).await.expect("it went on").unwrap();
}

#[tokio::test]
async fn a_dead_target_is_noticed_and_nothing_is_sent_for_a_run_that_is_over() {
    let gone = TcpListener::bind("127.0.0.1:0").await.unwrap().local_addr().unwrap();
    let mut lab = lab(|scope| scope.allowed_targets.push(gone.to_string())).await;
    lab.gateway.health.start(1, SlotUse { watched: true, ..SlotUse::default() });
    let request = format!("GET http://{gone}/ HTTP/1.1\r\nHost: {gone}\r\n\r\n");
    for _ in 0..3 {
        assert_eq!(lab.say(false, &request).await, "");
        let outcome = lab.outcome().await.outcome;
        assert!(matches!(outcome, ExchangeOutcome::NoAnswer { .. }), "{outcome:?}");
    }
    let trouble = match lab.events.recv().await {
        Some(GatewayEvent::Trouble { slot: 1, trouble }) => trouble,
        other => panic!("{other:?}"),
    };
    assert_eq!(trouble.cause, TroubleCause::RefusesConnections);

    // The next request waits, and is dropped when the run it belongs to is over.
    let mut waiting = lab.open(false).await;
    waiting.write_all(request.as_bytes()).await.unwrap();
    let mut back = Vec::new();
    let early = tokio::time::timeout(Duration::from_millis(300), waiting.read_to_end(&mut back));
    assert!(early.await.is_err(), "it didn't wait");
    lab.gateway.health.start(1, SlotUse::default());
    let read = tokio::time::timeout(Duration::from_secs(5), waiting.read_to_end(&mut back));
    let _ = read.await.expect("it still waits");
    assert_eq!(back, b"");
    assert!(lab.events.try_recv().is_err(), "something was sent for it");
}

#[tokio::test]
async fn what_is_allowed_arrives_as_it_was_written() {
    let mut lab = lab(|_| {}).await;
    let at = lab.target;
    let odd = format!(
        "GET /shop?q=<a>&next=/admin/delete/7 HTTP/1.1\r\nhOST: {at}\r\nX-Twice: 1\r\nX-Twice:  2 \r\n\r\n"
    );
    assert_eq!(lab.say(true, &odd).await, ANSWER);
    assert_eq!(lab.got(), odd);
    let seen = lab.outcome().await;
    assert_eq!(seen.outcome, ExchangeOutcome::Answered { status: Some(200) });
    assert_eq!((seen.slot, seen.sent_bytes), (1, odd.len() as u64));

    let proxied = format!(
        "POST http://{at}/shop HTTP/1.1\r\nHost: {at}\r\nProxy-Authorization: Basic eA==\r\n\
         Transfer-Encoding: chunked\r\n\r\n3;x=y\r\nend\r\n0\r\nA: b\r\n\r\n"
    );
    assert!(lab.say(false, &proxied).await.starts_with(ANSWER));
    assert_eq!(
        lab.got(),
        format!(
            "POST /shop HTTP/1.1\r\nHost: {at}\r\nTransfer-Encoding: chunked\r\n\r\n\
             3;x=y\r\nend\r\n0\r\nA: b\r\n\r\n"
        )
    );

    // Two requests on one connection are checked one by one.
    let first = format!("GET /one HTTP/1.1\r\nHost: {at}\r\n\r\n");
    let second = format!("GET /admin/delete/7 HTTP/1.1\r\nHost: {at}\r\n\r\n");
    assert_eq!(lab.say(true, &format!("{first}{second}")).await, ANSWER);
    assert_eq!(lab.got(), first);

    // A tunnel is no way around the check either.
    let tunnel = format!("CONNECT {at} HTTP/1.1\r\n\r\n");
    let back = lab.say(false, &format!("{tunnel}{second}")).await;
    assert_eq!(back, http::TUNNEL_OPEN);
    // Nuclei waits for this many bytes after the first line.
    let (_, rest) = back.split_once("\r\n").unwrap();
    assert!(rest.len() >= 5, "{rest:?}");
    assert_eq!(lab.got(), "");
    lab.gateway.pace.taken();
    let back = lab.say(false, &format!("{tunnel}{first}")).await;
    assert!(back.ends_with(ANSWER), "{back}");
    // The connection and the request it was made for count once, the next request again.
    assert_eq!(lab.gateway.pace.taken(), 1);
    lab.say(false, &format!("{tunnel}{first}{first}")).await;
    assert_eq!(lab.gateway.pace.taken(), 2);
}

#[tokio::test]
async fn a_connection_that_closes_while_a_request_waits_costs_nothing() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let at = listener.local_addr().unwrap();
    // Answers once, and hangs up a moment later.
    tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            tokio::spawn(async move {
                let mut chunk = [0; 4096];
                let _ = stream.read(&mut chunk).await;
                let _ = stream.write_all(ANSWER.as_bytes()).await;
                tokio::time::sleep(Duration::from_millis(100)).await;
            });
        }
    });
    let mut lab = lab(|scope| {
        scope.allowed_targets.push(at.to_string());
        scope.max_requests_per_sec = 2;
    })
    .await;
    let mut client = lab.open(false).await;
    let request = format!("GET http://{at}/ HTTP/1.1\r\nHost: {at}\r\n\r\n");
    for _ in 0..2 {
        // The second one is there at once, and waits half a second for its turn.
        client.write_all(request.as_bytes()).await.unwrap();
        let mut back = vec![0; ANSWER.len()];
        let read = tokio::time::timeout(Duration::from_secs(5), client.read_exact(&mut back));
        read.await.expect("it hung").unwrap();
        assert_eq!(back, ANSWER.as_bytes());
        let outcome = lab.outcome().await.outcome;
        assert_eq!(outcome, ExchangeOutcome::Answered { status: Some(200) });
    }
}

#[tokio::test]
async fn other_protocols_pass_until_the_scope_changes() {
    let mut lab = lab(|scope| scope.excluded_targets.clear()).await;
    let mut client = lab.open(true).await;
    client.write_all(b"\x00\x01 end").await.unwrap();
    let mut back = vec![0; ANSWER.len()];
    client.read_exact(&mut back).await.unwrap();
    assert_eq!(back, ANSWER.as_bytes());

    let elsewhere = ScopePolicy {
        allowed_targets: vec!["shop.example".into()],
        ..ScopePolicy::default()
    };
    lab.change_scope.send_replace(Arc::new(elsewhere));
    let read = tokio::time::timeout(Duration::from_secs(5), client.read(&mut back)).await;
    assert!(matches!(read.expect("it stayed open"), Ok(0) | Err(_)));
    let outcome = lab.outcome().await.outcome;
    assert!(matches!(outcome, ExchangeOutcome::Blocked { .. }), "{outcome:?}");
}
