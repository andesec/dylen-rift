"""ScopeGate matcher and resolution tests (deterministic, no network)."""

from __future__ import annotations

from app.security.scope import HardDenyPattern, ScopeEntry, ScopeGate


def make_gate(allowed, excluded=(), hard_deny=(), mapping=None):
    """Build a gate with a fake resolver based on a host->IPs mapping."""
    lookup = mapping or {}
    return ScopeGate(allowed, excluded, hard_deny, resolver=lambda host: lookup.get(host, []))


async def test_exact_domain_allowed():
    gate = make_gate([ScopeEntry(kind="domain", value="example.com")], mapping={"example.com": ["10.0.0.1"]})
    decision = await gate.check("example.com")
    assert decision.allowed
    assert decision.resolved_ips == ["10.0.0.1"]


async def test_domain_denies_other_hosts():
    gate = make_gate([ScopeEntry(kind="domain", value="example.com")])
    assert not (await gate.check("other.com")).allowed


async def test_wildcard_matches_subdomain_only():
    gate = make_gate([ScopeEntry(kind="wildcard", value="*.example.com")], mapping={"api.example.com": ["10.0.0.2"]})
    assert (await gate.check("api.example.com")).allowed
    assert not (await gate.check("example.com")).allowed


async def test_ip_and_cidr_matching():
    gate = make_gate([ScopeEntry(kind="cidr", value="10.0.0.0/24"), ScopeEntry(kind="ip", value="192.168.1.5")])
    assert (await gate.check("10.0.0.42")).allowed
    assert (await gate.check("192.168.1.5")).allowed
    assert not (await gate.check("10.0.1.1")).allowed


async def test_url_origin_matching():
    gate = make_gate([ScopeEntry(kind="url", value="http://localhost:3000")], mapping={"localhost": ["127.0.0.1"]})
    assert (await gate.check("http://localhost:3000/rest/user/login")).allowed
    assert not (await gate.check("http://localhost:8080/")).allowed
    assert not (await gate.check("https://localhost:3000/")).allowed


async def test_exclusions_deny():
    allowed = [ScopeEntry(kind="wildcard", value="*.example.com")]
    excluded = [ScopeEntry(kind="domain", value="admin.example.com", excluded=True)]
    gate = make_gate(allowed, excluded, mapping={"admin.example.com": ["10.0.0.3"], "api.example.com": ["10.0.0.3"]})
    assert not (await gate.check("admin.example.com")).allowed
    assert (await gate.check("api.example.com")).allowed


async def test_hard_deny_wins():
    gate = make_gate([ScopeEntry(kind="domain", value="evil.com")], hard_deny=[HardDenyPattern(kind="domain", pattern="evil.com")])
    decision = await gate.check("evil.com")
    assert not decision.allowed
    assert decision.rule_matched is not None


async def test_resolved_ip_outside_declared_ranges_denied():
    allowed = [ScopeEntry(kind="domain", value="example.com"), ScopeEntry(kind="cidr", value="10.0.0.0/24")]
    gate = make_gate(allowed, mapping={"example.com": ["192.168.1.10"]})
    assert not (await gate.check("example.com")).allowed


async def test_resolved_ip_inside_declared_range_allowed():
    allowed = [ScopeEntry(kind="domain", value="example.com"), ScopeEntry(kind="cidr", value="10.0.0.0/24")]
    gate = make_gate(allowed, mapping={"example.com": ["10.0.0.10"]})
    assert (await gate.check("example.com")).allowed


async def test_check_command_allows_local_only():
    gate = make_gate([ScopeEntry(kind="url", value="http://localhost:3000")])
    decision = await gate.check_command("echo hello")
    assert decision.allowed


async def test_check_command_denies_out_of_scope_target():
    gate = make_gate([ScopeEntry(kind="url", value="http://localhost:3000")], mapping={"localhost": ["127.0.0.1"]})
    decision = await gate.check_command("curl -s http://evil.example/")
    assert not decision.allowed


async def test_check_command_denies_opaque_target():
    gate = make_gate([ScopeEntry(kind="url", value="http://localhost:3000")])
    decision = await gate.check_command("curl -s http://$HOST/")
    assert not decision.allowed


async def test_check_command_allows_host_port_for_url_scope():
    gate = make_gate([ScopeEntry(kind="url", value="https://stage.dylen.app")], mapping={"stage.dylen.app": ["10.0.0.1"]})
    decision = await gate.check_command("openssl s_client -connect stage.dylen.app:443 -servername stage.dylen.app")
    assert decision.allowed


async def test_check_host_port_target_matches_domain_and_url():
    gate = make_gate([ScopeEntry(kind="url", value="https://stage.dylen.app")], mapping={"stage.dylen.app": ["10.0.0.1"]})
    decision = await gate.check("stage.dylen.app:443")
    assert decision.allowed

