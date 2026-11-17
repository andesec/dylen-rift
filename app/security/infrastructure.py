"""Non-overridable infrastructure destinations denied to target traffic."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Iterable

ALWAYS_DENIED_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "0.0.0.0/32",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "224.0.0.0/4",
        "255.255.255.255/32",
        "::/128",
        "::1/128",
        "fe80::/10",
        "ff00::/8",
    )
)
ALWAYS_DENIED_HOSTS = frozenset({"host.docker.internal", "gateway.docker.internal", "postgres", "docker", "metadata.google.internal"})
METADATA_IPS = frozenset({ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("100.100.100.200"), ipaddress.ip_address("fd00:ec2::254")})


@dataclass(frozen=True)
class InfrastructureVerdict:
    """Result of the hard infrastructure check."""

    allowed: bool
    reason: str


def check_infrastructure(host: str, resolved_ips: Iterable[str] = (), *, dynamic_denied_ips: Iterable[str] = ()) -> InfrastructureVerdict:
    """Deny infrastructure before and after normal scope matching."""
    normalized = host.lower().rstrip(".")
    if normalized in ALWAYS_DENIED_HOSTS:
        return InfrastructureVerdict(False, "destination is reserved application infrastructure")
    denied = set(METADATA_IPS)
    for value in dynamic_denied_ips:
        try:
            denied.add(ipaddress.ip_address(value))
        except ValueError:
            continue
    candidates = list(resolved_ips)
    try:
        candidates.append(str(ipaddress.ip_address(normalized)))
    except ValueError:
        pass
    for value in candidates:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return InfrastructureVerdict(False, "destination resolved to an invalid address")
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if address in denied or any(address in network for network in ALWAYS_DENIED_NETWORKS):
            return InfrastructureVerdict(False, "destination is reserved application infrastructure")
    return InfrastructureVerdict(True, "destination is not reserved infrastructure")

