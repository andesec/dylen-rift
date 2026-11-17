"""Trusted setup for a network-none tool worker and its local proxy bridge."""

from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

PR_SET_DUMPABLE = 4


def _non_dumpable() -> None:
    """Prevent same-host process-memory inspection of bridge authority."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "could not make the runtime supervisor non-dumpable")


def _wait_for_bridge(port: int) -> None:
    """Wait briefly for the trusted loopback proxy before dropping privileges."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("the controlled worker proxy did not become ready")


def main() -> None:
    """Start the protected bridge, then permanently become the tool user."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--secret-file", default="/run/dylen-auth/bridge.secret")
    parser.add_argument("--capability-file", default="/run/dylen-auth/job.capability")
    parser.add_argument("--socket", default="/run/dylen/proxy.sock")
    parser.add_argument("--proxy-port", type=int, default=18080)
    parser.add_argument("--uid", type=int, default=10001)
    parser.add_argument("--gid", type=int, default=10001)
    parser.add_argument("--mode", choices=("terminal", "browser"), default="terminal")
    args = parser.parse_args()
    _non_dumpable()
    subprocess.Popen(
        [
            sys.executable,
            "-m",
            "app.runtime.worker_bridge",
            "worker",
            "--secret-file",
            args.secret_file,
            "--capability-file",
            args.capability_file,
            "--socket",
            args.socket,
            "--listen-port",
            str(args.proxy_port),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
        preexec_fn=_non_dumpable,
    )
    _wait_for_bridge(args.proxy_port)
    # The supervisor must enter/read the directory before dropping the child
    # UID, without DAC_OVERRIDE. Tools write through their group; root retains
    # directory ownership so they cannot revoke supervisor access with chmod.
    os.chmod("/workspace", 0o770)
    os.chown("/workspace", 0, args.gid)
    proxy = f"http://127.0.0.1:{args.proxy_port}"
    trust = "/tmp/dylen-runtime-ca.pem"
    gateway_ca = "/tmp/dylen-gateway-ca.pem"
    # The authority directory is root-only. Publish only the CA certificates,
    # never bridge credentials, where the unprivileged TLS clients can read them.
    bundle = Path("/etc/ssl/certs/ca-certificates.crt").read_bytes() + Path("/run/dylen-auth/ca.pem").read_bytes()
    descriptor = os.open(trust, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(bundle)
    # NSS imports a single certificate per certutil call, so the gateway CA
    # needs its own world-readable file; the bundle above stays for OpenSSL.
    ca_descriptor = os.open(gateway_ca, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(ca_descriptor, "wb") as handle:
        handle.write(Path("/run/dylen-auth/ca.pem").read_bytes())
    os.environ.update(
        {
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
            "ALL_PROXY": proxy,
            "http_proxy": proxy,
            "https_proxy": proxy,
            "all_proxy": proxy,
            "NO_PROXY": "",
            "no_proxy": "",
            "REQUESTS_CA_BUNDLE": trust,
            "CURL_CA_BUNDLE": trust,
            "SSL_CERT_FILE": trust,
            "NODE_EXTRA_CA_CERTS": trust,
        }
    )
    if args.mode == "browser":
        from app.runtime.worker import _drop_tool_privileges

        for relative in (".pki/nssdb", ".local/share/pki/nssdb"):
            directory = Path("/workspace") / relative
            directory.mkdir(parents=True, exist_ok=True)
            for parent in (directory, *[path for path in directory.parents if path != Path("/workspace") and Path("/workspace") in path.parents]):
                os.chown(parent, args.uid, args.gid)
            subprocess.run(["certutil", "-N", "--empty-password", "-d", f"sql:{directory}"], check=True, user=args.uid, group=args.gid, extra_groups=[])
            subprocess.run(["certutil", "-A", "-d", f"sql:{directory}", "-n", "Dylen engagement inspection", "-t", "C,,", "-i", gateway_ca], check=True, user=args.uid, group=args.gid, extra_groups=[])
        os.environ["HOME"] = "/workspace"
        _drop_tool_privileges()
        os.execv(sys.executable, [sys.executable, "-m", "app.runtime.browser"])
    os.execv(sys.executable, [sys.executable, "-m", "app.runtime.worker"])


if __name__ == "__main__":
    main()
