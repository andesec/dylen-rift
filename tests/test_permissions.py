"""Permission preset resolution and configured rule matching."""

from __future__ import annotations

from app.security.permissions import PermissionEngine, PermissionRuleSpec


def resolve(engine, *, tool="curl", command="curl http://localhost:3000/", destructive="safe", scope=True):
    return engine.resolve(tool=tool, command=command, destructive_level=destructive, scope_allowed=scope)


def test_ask_preset_prompts():
    assert resolve(PermissionEngine("ask")).decision == "ask"


def test_auto_preset_allows_in_scope():
    assert resolve(PermissionEngine("auto")).decision == "allow"


def test_auto_preset_denies_destructive_ask_tier():
    assert resolve(PermissionEngine("auto"), destructive="ask").decision == "deny"


def test_destructive_deny_is_non_overridable():
    assert resolve(PermissionEngine("auto"), destructive="deny").decision == "deny"
    assert resolve(PermissionEngine("configured"), destructive="deny").decision == "deny"


def test_configured_allow_rule():
    rules = [PermissionRuleSpec(tool="curl", pattern="curl *", effect="allow")]
    assert resolve(PermissionEngine("configured", rules)).decision == "allow"


def test_configured_deny_rule():
    rules = [PermissionRuleSpec(tool="nmap", pattern="nmap *", effect="deny")]
    assert resolve(PermissionEngine("configured", rules), tool="nmap", command="nmap -sV x").decision == "deny"


def test_configured_unmatched_prompts():
    rules = [PermissionRuleSpec(tool="nmap", pattern="nmap *", effect="allow")]
    assert resolve(PermissionEngine("configured", rules)).decision == "ask"


def test_scope_denial_propagates():
    assert resolve(PermissionEngine("auto"), scope=False).decision == "deny"
