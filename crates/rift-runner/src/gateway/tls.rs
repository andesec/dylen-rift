//! Opening encrypted connections: toward programs with a certificate of our own, toward targets
//! with whatever the target still speaks.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use chrono::{Datelike, Days, Utc};
use core_domain::{BlockedBy, ExchangeOutcome};
use core_security::ScopeEnforcer;
use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, Issuer, KeyPair,
    KeyUsagePurpose,
};
use tokio_rustls::rustls::pki_types::{PrivateKeyDer, PrivatePkcs8KeyDer};
use tokio_rustls::rustls::server::Acceptor;
use tokio_rustls::rustls::{self, ServerConfig};
use tokio_rustls::LazyConfigAcceptor;
use serde::{Deserialize, Serialize};
use tokio::io::AsyncWriteExt;

use super::pipe::{fill, Pipe};
use super::{blocked, Gateway, Place};

/// Certificates kept for hosts asked for again.
const KEPT: usize = 1_000;
const VALID_DAYS: u64 = 365;
/// How long a target may take to agree on an encryption.
#[cfg(target_os = "linux")]
const PATIENCE: std::time::Duration = std::time::Duration::from_secs(10);

/// What the port finder sends to learn about the certificate at an address.
pub const CERTIFICATE: &str = "CERTIFICATE";

/// A target's own certificate, which programs never see: they get one of ours.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SeenCertificate {
    /// Such as `TLS 1.3`.
    pub version: String,
    pub names: String,
    pub issuer: String,
    pub until: String,
    /// What is wrong with it or with the encryption.
    pub problem: Option<String>,
}

/// The latest certificate at each address a program connected to without naming a host.
#[derive(Default)]
pub struct Certificates(Mutex<HashMap<(String, u16), SeenCertificate>>);

impl Certificates {
    fn all(&self) -> std::sync::MutexGuard<'_, HashMap<(String, u16), SeenCertificate>> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn add(&self, address: (String, u16), seen: SeenCertificate) {
        let mut all = self.all();
        if all.len() >= KEPT {
            all.clear();
        }
        all.insert(address, seen);
    }

    pub fn at(&self, address: &(String, u16)) -> Option<SeenCertificate> {
        self.all().get(address).cloned()
    }
}

/// Makes a certificate for every host a program asks for. Its key never leaves this process and is
/// new at every start.
pub struct Authority {
    issuer: Issuer<'static, KeyPair>,
    certificate: String,
    /// One key for all hosts: making one for each would take longer than the requests.
    key: KeyPair,
    made: Mutex<HashMap<String, Arc<ServerConfig>>>,
}

impl Authority {
    pub fn new() -> Result<Self, rcgen::Error> {
        let mut params = dated(CertificateParams::new(Vec::<String>::new())?);
        params.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
        params.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
        params.distinguished_name.push(DnType::CommonName, "Dylen Rift Gateway");
        let key = KeyPair::generate()?;
        let certificate = params.self_signed(&key)?.pem();
        Ok(Self {
            issuer: Issuer::new(params, key),
            certificate,
            key: KeyPair::generate()?,
            made: Mutex::default(),
        })
    }

    /// Writes the certificate, alone and together with the system's, for programs to trust.
    #[cfg(target_os = "linux")]
    pub fn publish(&self, folder: &std::path::Path) -> std::io::Result<()> {
        let system = std::fs::read_to_string("/etc/ssl/certs/ca-certificates.crt")?;
        std::fs::write(folder.join("ca.pem"), &self.certificate)?;
        std::fs::write(folder.join("bundle.pem"), format!("{system}\n{}", self.certificate))
    }

    fn settings_for(&self, host: &str) -> Result<Arc<ServerConfig>, String> {
        let mut made = self.made.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some(settings) = made.get(host) {
            return Ok(settings.clone());
        }
        let settings = Arc::new(self.make(host).map_err(|err| err.to_string())?);
        if made.len() >= KEPT {
            made.clear();
        }
        made.insert(host.to_string(), settings.clone());
        Ok(settings)
    }

    fn make(&self, host: &str) -> Result<ServerConfig, Box<dyn std::error::Error>> {
        let mut params = dated(CertificateParams::new(vec![host.to_string()])?);
        params.distinguished_name.push(DnType::CommonName, host);
        params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
        params.use_authority_key_identifier_extension = true;
        let certificate = params.signed_by(&self.key, &self.issuer)?;
        let key = PrivateKeyDer::from(PrivatePkcs8KeyDer::from(self.key.serialize_der()));
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let mut settings = ServerConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()?
            .with_no_client_auth()
            .with_single_cert(vec![certificate.der().clone()], key)?;
        // One request at a time on a connection, so closing it stops only the one that is blocked.
        settings.alpn_protocols = vec![b"http/1.1".to_vec()];
        Ok(settings)
    }
}

/// Some programs refuse certificates that are valid for many years.
fn dated(mut params: CertificateParams) -> CertificateParams {
    let today = Utc::now().date_naive();
    let day = |date: chrono::NaiveDate| {
        rcgen::date_time_ymd(date.year(), date.month() as u8, date.day() as u8)
    };
    params.not_before = day(today - Days::new(1));
    params.not_after = day(today + Days::new(VALID_DAYS));
    params
}

/// Why an encrypted connection couldn't be opened.
pub enum Unopened {
    /// The target's side failed.
    Target(String),
    Other(ExchangeOutcome),
}

/// Opens both ends of an encrypted connection. The target's comes first, so a program never hears
/// "connected" from a target that isn't there.
pub async fn open(
    gateway: &Gateway,
    client: Pipe,
    target: Pipe,
    place: &mut Place,
) -> Result<(Pipe, Pipe), Unopened> {
    let refused = |reason| Unopened::Other(blocked(BlockedBy::Scope, reason));
    let unclear = |_| Unopened::Other(blocked(BlockedBy::Unreadable, UNCLEAR_START));
    let address = (!place.named).then(|| (place.host.clone(), place.port));
    let start = LazyConfigAcceptor::new(Acceptor::default(), client).await.map_err(unclear)?;
    let asked = start.client_hello().server_name().map(str::to_string);
    if let Some(name) = &asked {
        let scope = gateway.scope();
        let checked = ScopeEnforcer::check_host_name(&scope, name, &place.host);
        if !checked.allowed {
            return Err(refused(checked.reason));
        }
        if !place.named && ScopeEnforcer::knows_host(&scope, name) {
            place.host = name.clone();
            place.named = true;
            let checked = ScopeEnforcer::check_request(&scope, name, place.port, "");
            if !checked.allowed {
                return Err(refused(checked.reason));
            }
        }
    }
    let name = asked.unwrap_or_else(|| place.host.clone());
    let (target, seen) = to_target(target, &name).await.map_err(Unopened::Target)?;
    place.remark.clone_from(&seen.problem);
    if let Some(address) = address {
        gateway.certificates.add(address, seen);
    }
    let settings = gateway
        .authority
        .settings_for(&name)
        .map_err(|reason| Unopened::Other(ExchangeOutcome::NoAnswer { reason }))?;
    let client = start.into_stream(settings).await.map_err(|err| {
        tracing::info!("a program ended the handshake: {err}");
        Unopened::Other(ExchangeOutcome::NoAnswer {
            reason: "The program didn't accept Rift's certificate.".into(),
        })
    })?;
    Ok((Pipe::new(client), target))
}

/// Lets a program look at the target's own certificate, and do nothing else: the start of an
/// encrypted connection goes through untouched, and what a program would say afterwards doesn't.
pub async fn show_certificate(
    gateway: &Gateway,
    mut client: Pipe,
    mut target: Pipe,
    place: &Place,
) -> ExchangeOutcome {
    let name = loop {
        match name_asked_for(&client.waiting) {
            Ok(Some(name)) => break name,
            Ok(None) => {}
            Err(()) => return blocked(BlockedBy::Unreadable, UNCLEAR_START),
        }
        if !matches!(client.fill().await, Ok(count) if count > 0) {
            return ExchangeOutcome::Answered { status: None };
        }
    };
    if let Some(name) = name {
        let checked = ScopeEnforcer::check_host_name(&gateway.scope(), &name, &place.host);
        if !checked.allowed {
            return blocked(BlockedBy::Scope, checked.reason);
        }
    }

    // In TLS 1.3 both sides end the handshake with a record that looks like content. The target
    // sends its own first, and the program's is short, so one short record may follow.
    let mut finishing = false;
    let mut finished = false;
    let (mut client_reads, mut client_writes) = tokio::io::split(&mut client.io);
    let (mut target_reads, mut target_writes) = tokio::io::split(&mut target.io);
    let mut asked = std::mem::take(&mut client.waiting);
    let mut told = std::mem::take(&mut target.waiting);
    loop {
        let mut may_pass = 0;
        while let Some((kind, len)) = record(&asked[may_pass..]) {
            let is_handshake = matches!(kind, CHANGE_CIPHER | ALERT | HANDSHAKE);
            let is_finish = kind == CONTENT && finishing && !finished && len <= LONGEST_FINISH;
            if !is_handshake && !is_finish {
                let _ = target_writes.write_all(&asked[..may_pass]).await;
                // A goodbye looks like content too. It is the shortest there is.
                if finished && len <= GOODBYE {
                    return ExchangeOutcome::Answered { status: None };
                }
                let reason = "A tool may look at the target's certificate this way, but Rift can't \
                              read what else it sends over the connection, so it stopped that.";
                return blocked(BlockedBy::Unreadable, reason);
            }
            finished |= is_finish;
            may_pass += len;
        }
        if target_writes.write_all(&asked[..may_pass]).await.is_err()
            || target_writes.flush().await.is_err()
        {
            return ExchangeOutcome::Answered { status: None };
        }
        asked.drain(..may_pass);

        let mut seen = 0;
        while let Some((kind, len)) = record(&told[seen..]) {
            finishing |= kind == CONTENT;
            seen += len;
        }
        if client_writes.write_all(&told[..seen]).await.is_err()
            || client_writes.flush().await.is_err()
        {
            return ExchangeOutcome::Answered { status: None };
        }
        told.drain(..seen);

        let got = tokio::select! {
            got = fill(&mut client_reads, &mut asked) => got,
            got = fill(&mut target_reads, &mut told) => got,
        };
        if !matches!(got, Ok(count) if count > 0) {
            return ExchangeOutcome::Answered { status: None };
        }
    }
}

const CHANGE_CIPHER: u8 = 20;
const ALERT: u8 = 21;
const HANDSHAKE: u8 = 22;
const CONTENT: u8 = 23;
/// Header, then a message with a header of its own and the longest usual hash, its type and its tag.
const LONGEST_FINISH: usize = 5 + 4 + 48 + 1 + 16;
/// Header, an alert, its type and its tag.
const GOODBYE: usize = 5 + 2 + 1 + 16;

const UNCLEAR_START: &str = "The start of this encrypted connection couldn't be read.";

/// Kind and length, header included, of the TLS record at the start, once all of it is there.
fn record(bytes: &[u8]) -> Option<(u8, usize)> {
    let header = bytes.first_chunk::<5>()?;
    let len = 5 + usize::from(u16::from_be_bytes([header[3], header[4]]));
    (bytes.len() >= len).then_some((header[0], len))
}

/// The name in the first message of a TLS connection, from any version. `Ok(None)` when it hasn't
/// arrived completely, `Ok(Some(None))` when it names none.
fn name_asked_for(bytes: &[u8]) -> Result<Option<Option<String>>, ()> {
    let mut hello = Vec::new();
    let mut at = 0;
    loop {
        if let Some(header) = hello.first_chunk::<4>() {
            let len = u32::from_be_bytes([0, header[1], header[2], header[3]]) as usize;
            if header[0] != 1 {
                return Err(());
            }
            if hello.len() >= 4 + len {
                hello.truncate(4 + len);
                return Ok(Some(name_in_hello(&hello[4..])?));
            }
        }
        match record(&bytes[at..]) {
            Some((HANDSHAKE, len)) => {
                hello.extend_from_slice(&bytes[at + 5..at + len]);
                at += len;
            }
            Some(_) => return Err(()),
            None => return Ok(None),
        }
    }
}

fn name_in_hello(hello: &[u8]) -> Result<Option<String>, ()> {
    fn take<'a>(left: &mut &'a [u8], count: usize) -> Result<&'a [u8], ()> {
        let (taken, rest) = left.split_at_checked(count).ok_or(())?;
        *left = rest;
        Ok(taken)
    }
    let left = &mut &hello[..];
    // Version and random, then session, ciphers and compression, each behind its length.
    take(left, 34)?;
    let session = take(left, 1)?[0];
    take(left, session.into())?;
    let ciphers = take(left, 2)?;
    take(left, u16::from_be_bytes([ciphers[0], ciphers[1]]).into())?;
    let compressions = take(left, 1)?[0];
    take(left, compressions.into())?;
    let Ok(_) = take(left, 2) else { return Ok(None) };
    while let Ok(header) = take(left, 4) {
        let kind = u16::from_be_bytes([header[0], header[1]]);
        let content = take(left, u16::from_be_bytes([header[2], header[3]]).into())?;
        if kind == 0 {
            // A list with one entry: its length, the kind of name, and the name behind its length.
            let name = content.get(5..).ok_or(())?;
            return String::from_utf8(name.to_vec()).map(Some).map_err(|_| ());
        }
    }
    Ok(None)
}

/// Speaks TLS with a target, old versions included. Its certificate isn't refused: test systems
/// often have bad ones. What is wrong with it is told instead.
#[cfg(target_os = "linux")]
pub async fn to_target(target: Pipe, name: &str) -> Result<(Pipe, SeenCertificate), String> {
    use openssl::error::ErrorStack;
    use openssl::ssl::{SslConnector, SslMethod, SslOptions, SslVerifyMode};
    use std::sync::OnceLock;

    // Reading the system's certificates takes longer than a request, so that happens once.
    static SETTINGS: OnceLock<SslConnector> = OnceLock::new();
    let make = || -> Result<SslConnector, ErrorStack> {
        let mut settings = SslConnector::builder(SslMethod::tls_client())?;
        settings.set_verify(SslVerifyMode::NONE);
        settings.set_security_level(0);
        settings.set_min_proto_version(None)?;
        settings.set_cipher_list("ALL:@SECLEVEL=0")?;
        settings.set_options(SslOptions::ALLOW_UNSAFE_LEGACY_RENEGOTIATION);
        settings.set_alpn_protos(b"\x08http/1.1")?;
        Ok(settings.build())
    };
    let prepare = || -> Result<_, ErrorStack> {
        let settings = match SETTINGS.get() {
            Some(settings) => settings,
            None => {
                let made = make()?;
                SETTINGS.get_or_init(|| made)
            }
        };
        settings.configure()?.into_ssl(name)
    };
    let failed = |err: &dyn std::fmt::Display| {
        tracing::info!("no encrypted connection: {err}");
        format!("{name} and Rift couldn't agree on an encrypted connection.")
    };
    let ssl = prepare().map_err(|err| failed(&err))?;
    let mut stream = tokio_openssl::SslStream::new(ssl, target).map_err(|err| failed(&err))?;
    let connected = std::pin::Pin::new(&mut stream).connect();
    match tokio::time::timeout(PATIENCE, connected).await {
        Ok(connected) => connected.map_err(|err| failed(&err))?,
        Err(late) => return Err(failed(&late)),
    }
    let seen = certificate_of(stream.ssl());
    Ok((Pipe::new(stream), seen))
}

#[cfg(target_os = "linux")]
fn certificate_of(ssl: &openssl::ssl::SslRef) -> SeenCertificate {
    use openssl::asn1::Asn1Time;
    use openssl::nid::Nid;
    use openssl::x509::X509NameRef;

    let version = ssl.version_str().replace("TLSv1", "TLS 1").replace("SSLv", "SSL ");
    // `TLSv1` is how OpenSSL writes 1.0.
    let version = if version == "TLS 1" { "TLS 1.0".into() } else { version };
    let mut problems = Vec::new();
    if matches!(version.as_str(), "SSL 3" | "TLS 1.0" | "TLS 1.1") {
        problems.push(format!("The target uses {version}, which is outdated and not safe."));
    }
    let Some(certificate) = ssl.peer_certificate() else {
        problems.push("The target showed no certificate.".into());
        return SeenCertificate {
            version,
            problem: Some(problems.join(" ")),
            ..SeenCertificate::default()
        };
    };

    let named = |name: &X509NameRef, kinds: &[Nid]| {
        let entry = kinds.iter().find_map(|kind| name.entries_by_nid(*kind).next());
        entry.and_then(|entry| entry.data().to_string().ok())
    };
    let own_name = named(certificate.subject_name(), &[Nid::COMMONNAME]);
    let names: Vec<String> = certificate
        .subject_alt_names()
        .into_iter()
        .flatten()
        .filter_map(|name| name.dnsname().map(str::to_string))
        .take(NAMES_TOLD)
        .collect();
    let names = if names.is_empty() { own_name.unwrap_or_default() } else { names.join(", ") };
    let until = certificate.not_after().to_string();

    let expired = Asn1Time::days_from_now(0).is_ok_and(|now| certificate.not_after() < now);
    if expired {
        problems.push(format!("The target's certificate expired on {until}."));
    }
    // The numbers OpenSSL gives its reasons. It stops at the first it finds.
    match ssl.verify_result().as_raw() {
        0 => {}
        10 if expired => {}
        9 => problems.push("The target's certificate isn't valid yet.".into()),
        18 | 19 => problems.push("The target signed its certificate itself.".into()),
        20 | 21 => problems.push("Nobody known signed the target's certificate.".into()),
        62 | 64 => problems.push(format!("The target's certificate is for another name: {names}.")),
        _ => problems.push("The target's certificate can't be trusted.".into()),
    }
    SeenCertificate {
        version,
        names,
        issuer: named(certificate.issuer_name(), &[Nid::ORGANIZATIONNAME, Nid::COMMONNAME])
            .unwrap_or_default(),
        until,
        problem: (!problems.is_empty()).then(|| problems.join(" ")),
    }
}

/// Some certificates are for hundreds of names.
#[cfg(target_os = "linux")]
const NAMES_TOLD: usize = 10;

/// The Gateway only runs in the container, so OpenSSL is only needed there.
#[cfg(not(target_os = "linux"))]
pub async fn to_target(_target: Pipe, _name: &str) -> Result<(Pipe, SeenCertificate), String> {
    Err("Encrypted connections need the container.".into())
}
