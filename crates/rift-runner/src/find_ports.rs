//! Finds open ports through the Gateway, then has Nmap look at those.
//!
//! Every connection is led to the Gateway, which accepts it before it has reached the target. To
//! Nmap, every port would look open. So the Gateway tries the ports, and Nmap gets the open ones.

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{IpAddr, TcpStream};
use std::process::Command;

use core_domain::{PROXY_VAR, RESULT_FILE_VAR};

use crate::gateway::{SeenCertificate, CERTIFICATE, FIND_PORTS};

/// `[--ports 80,443 | --top-ports 100] TARGET -- NMAP ARGUMENTS`. Returns the exit code.
pub fn run(args: &[String]) -> Result<i32, String> {
    let split = args.iter().position(|arg| arg == "--").ok_or("What Nmap should do is missing.")?;
    let (ours, nmap) = (&args[..split], &args[split + 1..]);
    let [kind, wanted, target] = ours else {
        return Err("Which ports to try, and where, is missing.".into());
    };
    let ports = match kind.as_str() {
        "--ports" => wanted.clone(),
        "--top-ports" => most_common(wanted)?,
        _ => return Err(format!("{kind} isn't known.")),
    };
    println!("Trying ports on {target} at the engagement's speed limit");
    let (open, answered) = ask_gateway(target, &ports)?;

    let result = std::env::var_os(RESULT_FILE_VAR);
    let mut results = match &result {
        Some(path) => Some(std::fs::File::create(path).map_err(|err| err.to_string())?),
        None => None,
    };
    let mut keep = |text: &str| match &mut results {
        Some(file) => writeln!(file, "{text}").map_err(|err| err.to_string()),
        None => Ok(()),
    };
    if open.is_empty() {
        println!("{}", if answered == 0 { "Nothing answered." } else { "No open port." });
        let up = u8::from(answered > 0);
        keep(&format!("<nmaprun><runstats><hosts up=\"{up}\"/></runstats></nmaprun>"))?;
        return Ok(0);
    }

    let is_range = open.len() > 1 || target.contains('/');
    let xml = std::env::temp_dir().join(format!("nmap-{}.xml", std::process::id()));
    let mut code = 0;
    for (address, ports) in open {
        let numbers = ports;
        let ports: Vec<String> = numbers.iter().map(u16::to_string).collect();
        let host = if is_range { address.to_string() } else { target.clone() };
        let ports = ports.join(",");
        println!("\n$ {} -p {ports} {host}", nmap.join(" "));
        let ended = Command::new(&nmap[0])
            .args(&nmap[1..])
            .args(["-p", &ports, "-oX"])
            .arg(&xml)
            .arg(&host)
            .status()
            .map_err(|err| format!("Nmap didn't start: {err}"))?;
        code = code.max(ended.code().unwrap_or(1));
        // Each host at once, so that stopping keeps what is known so far.
        keep(&std::fs::read_to_string(&xml).unwrap_or_default())?;
        for port in numbers {
            if let Some(seen) = certificate_at(address, port) {
                println!("Port {port}: {}, certificate for {}", seen.version, seen.names);
                keep(&as_xml(port, &seen))?;
            }
        }
        let _ = std::fs::remove_file(&xml);
    }
    Ok(code)
}

/// The ports Nmap finds open most often. It has the list itself.
fn most_common(count: &str) -> Result<String, String> {
    let out = Command::new("nmap")
        .args(["-v", "-oG", "-", "--top-ports", count])
        .output()
        .map_err(|err| format!("Nmap didn't start: {err}"))?;
    let text = String::from_utf8_lossy(&out.stdout);
    ports_scanned(&text).ok_or_else(|| "Nmap didn't say which ports are the usual ones.".into())
}

/// Reads `# Ports scanned: TCP(100;7,9,13,21-23) UDP(0;) …`.
fn ports_scanned(text: &str) -> Option<String> {
    let (_, rest) = text.split_once("TCP(")?;
    let (_, rest) = rest.split_once(';')?;
    let (ports, _) = rest.split_once(')')?;
    (!ports.is_empty()).then(|| ports.to_string())
}

/// The target's own certificate, if Nmap spoke to the port with encryption. Nmap itself only saw the
/// Gateway's.
fn certificate_at(address: IpAddr, port: u16) -> Option<SeenCertificate> {
    let place = match address {
        IpAddr::V4(ip) => format!("{ip}:{port}"),
        IpAddr::V6(ip) => format!("[{ip}]:{port}"),
    };
    let mut gateway = connect().ok()?;
    write!(gateway, "{CERTIFICATE} {place} HTTP/1.1\r\n\r\n").ok()?;
    let mut answer = String::new();
    gateway.read_to_string(&mut answer).ok()?;
    let (_, body) = answer.split_once("\r\n\r\n")?;
    serde_json::from_str::<Option<SeenCertificate>>(body).ok()?
}

/// Goes after the results of Nmap for the same host.
fn as_xml(port: u16, seen: &SeenCertificate) -> String {
    let plain = |text: &str| {
        text.chars()
            .filter(|c| !c.is_control())
            .collect::<String>()
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('"', "&quot;")
    };
    format!(
        "<certificate portid=\"{port}\" version=\"{}\" names=\"{}\" issuer=\"{}\" until=\"{}\" \
         problem=\"{}\"/>",
        plain(&seen.version),
        plain(&seen.names),
        plain(&seen.issuer),
        plain(&seen.until),
        plain(seen.problem.as_deref().unwrap_or_default())
    )
}

fn connect() -> Result<TcpStream, String> {
    let proxy = std::env::var(PROXY_VAR).map_err(|_| "The Gateway isn't there.")?;
    let address = proxy.trim_start_matches("http://");
    TcpStream::connect(address).map_err(|_| "The Gateway doesn't answer.".into())
}

type Open = BTreeMap<IpAddr, Vec<u16>>;

fn ask_gateway(target: &str, ports: &str) -> Result<(Open, u64), String> {
    let gone = |_| "The Gateway doesn't answer.".to_string();
    let mut gateway = connect()?;
    write!(gateway, "{FIND_PORTS} {target} HTTP/1.1\r\nPorts: {ports}\r\n\r\n").map_err(gone)?;
    let mut open = Open::new();
    for line in BufReader::new(gateway).lines() {
        let line = line.map_err(gone)?;
        let words: Vec<&str> = line.split_whitespace().collect();
        match words.as_slice() {
            ["open", address, port] => {
                if let (Ok(address), Ok(port)) = (address.parse(), port.parse()) {
                    println!("Open: {address} port {port}");
                    open.entry(address).or_default().push(port);
                }
            }
            ["done", answered, _] => {
                for ports in open.values_mut() {
                    ports.sort_unstable();
                }
                return Ok((open, answered.parse().unwrap_or(0)));
            }
            ["refused", ..] => return Err(line.trim_start_matches("refused ").to_string()),
            _ => {}
        }
    }
    Err("The Gateway stopped before all ports were tried.".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nmaps_own_list_of_ports_is_read() {
        let said = "# Nmap 7.93 scan\n# Ports scanned: TCP(4;7,21-23) UDP(0;) SCTP(0;)\n";
        assert_eq!(ports_scanned(said).as_deref(), Some("7,21-23"));
        assert_eq!(ports_scanned("# Ports scanned: TCP(0;) UDP(0;)"), None);
    }
}
