"""Ephemeral scope-constrained inspection certificate authority."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import ipaddress
import hashlib
import base64
import http.client
import os
import socket
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


class TLSPinMismatch(ValueError):
    """A peer chain failed its approved fingerprint before any application bytes."""

    def __init__(self, *, observed: str, expected: str, host: str, chain_der: list[str]) -> None:
        super().__init__("the target certificate changed from its approved fingerprint")
        self.observed = observed
        self.expected = expected
        self.host = host
        self.chain_der = chain_der


def pinned_http_exchange(*, host: str, address: str, port: int, fingerprint: str, method: str, path: str, headers: list[tuple[str, str]], body: bytes, maximum: int) -> dict:
    """Verify one explicit leaf pin before sending any HTTP application bytes."""
    # This context is private to the explicitly pinned connection. Other
    # gateway traffic continues using ordinary upstream certificate validation.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((address, port), timeout=30) as raw:
        with context.wrap_socket(raw, server_hostname=host) as connection:
            leaf = connection.getpeercert(binary_form=True)
            actual = hashlib.sha256(leaf).hexdigest()
            chain = connection.get_unverified_chain() if hasattr(connection, "get_unverified_chain") else [leaf]
            chain_der = [base64.b64encode(certificate).decode("ascii") for certificate in chain]
            if actual != fingerprint.lower():
                raise TLSPinMismatch(observed=actual, expected=fingerprint.lower(), host=host, chain_der=chain_der)
            safe_headers = [(name, value) for name, value in headers if name.lower() not in {"connection", "content-length", "transfer-encoding", "proxy-authorization", "proxy-connection"}]
            if any("\r" in name + value or "\n" in name + value for name, value in safe_headers) or "\r" in path or "\n" in path:
                raise ValueError("invalid pinned HTTP framing")
            safe_headers.extend([("Content-Length", str(len(body))), ("Connection", "close")])
            request = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{name}: {value}\r\n" for name, value in safe_headers) + "\r\n"
            connection.sendall(request.encode("latin-1") + body)
            response = http.client.HTTPResponse(connection)
            response.begin()
            content = response.read(maximum + 1)
            if len(content) > maximum:
                raise ValueError("pinned target response exceeds its approved limit")
            return {"status": response.status, "headers": response.getheaders(), "body": content, "tls": {"fingerprint_sha256": actual, "chain_der_base64": chain_der, "version": connection.version(), "cipher": connection.cipher(), "validation": "operator_pinned"}}


def write_scoped_ca(scope: dict, directory: Path) -> None:
    """Write mitmproxy CA material with representable scope name constraints."""
    permitted: list[x509.GeneralName] = []
    for entry in [*scope.get("targets", []), *scope.get("overrides", [])]:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        value = str(entry.get("value") or "").strip()
        if kind == "url":
            value = (urlsplit(value).hostname or "").lower().rstrip(".")
            kind = "domain"
            try:
                ipaddress.ip_address(value)
                kind = "ip"
            except ValueError:
                pass
        if kind == "domain" and value:
            permitted.append(x509.DNSName(value.lower().rstrip(".")))
        elif kind == "wildcard" and value:
            suffix = value[2:] if value.startswith("*.") else value
            permitted.append(x509.DNSName(f".{suffix.lower().rstrip('.')}"))
        elif kind in {"ip", "cidr"} and value:
            permitted.append(x509.IPAddress(ipaddress.ip_network(value, strict=False)))
    if not permitted:
        raise ValueError("scope has no names representable by a constrained inspection CA")
    permitted = list(dict.fromkeys(permitted))
    now = datetime.now(timezone.utc)
    root_key = rsa.generate_private_key(public_exponent=65_537, key_size=3072)
    signing_key = rsa.generate_private_key(public_exponent=65_537, key_size=3072)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Dylen ephemeral inspection root")])
    signing_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Dylen scoped inspection signer")])
    root = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=12))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), critical=False)
        .sign(root_key, hashes.SHA256())
    )
    signing = (
        x509.CertificateBuilder()
        .subject_name(signing_name)
        .issuer_name(root.subject)
        .public_key(signing_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=8))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(signing_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
        .sign(root_key, hashes.SHA256())
    )
    directory.mkdir(parents=True, exist_ok=True)
    combined = (
        signing_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + signing.public_bytes(serialization.Encoding.PEM)
        + root.public_bytes(serialization.Encoding.PEM)
    )
    ca_path = directory / "mitmproxy-ca.pem"
    ca_path.write_bytes(combined)
    os.chmod(ca_path, 0o600)
    trust_path = directory / "mitmproxy-ca-cert.pem"
    trust_path.write_bytes(root.public_bytes(serialization.Encoding.PEM))
    os.chmod(trust_path, 0o644)

