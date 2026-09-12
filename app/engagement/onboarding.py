"""Scope onboarding: interactive entry or scope file, then typed authorization.

Both entry points produce one :class:`ScopeDocument`. Nothing is persisted until
the learner types the authorization phrase.
"""

from __future__ import annotations

import getpass
from collections.abc import Awaitable, Callable
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.config import dylen_home
from app.engagement.consent import (
    AUTHORIZATION_PHRASE,
    Authorization,
    authorization_statement,
    build_authorization,
    verify_confirmation,
)
from app.engagement.models import Engagement, ScopeDocument, ScopeTarget
from app.exceptions import EngagementError
from app.security.scope import HardDenyPattern, ScopeGate
from app.storage.repositories import EngagementRepository

Ask = Callable[[str], Awaitable[str]]
Notify = Callable[[str], None]
Choose = Callable[..., Awaitable[str]]

_TARGET_KINDS = ("domain", "wildcard", "cidr", "ip", "url")

# Patterns that are never tested regardless of what the learner enters.
BUILTIN_HARD_DENY: list[HardDenyPattern] = [
    HardDenyPattern(kind="ip", pattern="169.254.169.254", source="builtin", note="cloud instance metadata"),
    HardDenyPattern(kind="cidr", pattern="169.254.0.0/16", source="builtin", note="link-local range"),
    HardDenyPattern(kind="domain", pattern="metadata.google.internal", source="builtin", note="cloud instance metadata"),
]


def scopes_dir() -> Path:
    """Return the directory where saved scope files live."""
    return dylen_home() / "scopes"


def default_scope_path(name: str) -> Path:
    """Return the default scope-file path for an engagement name."""
    safe = "".join(char if char.isalnum() or char in "-_" else "-" for char in name).strip("-") or "scope"
    return scopes_dir() / f"{safe}.yaml"


def save_scope_document(document: ScopeDocument, path: Path | None = None) -> Path:
    """Write a scope document to YAML, returning the path."""
    resolved = path or default_scope_path(document.name)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = document.model_dump(mode="json", exclude_none=True)
    resolved.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return resolved


def build_gate(document: ScopeDocument) -> ScopeGate:
    """Build a ScopeGate from a scope document plus the builtin hard-deny list."""
    hard_deny = [*BUILTIN_HARD_DENY, *document.hard_deny]
    return ScopeGate(document.allowed_entries(), document.excluded_entries(), hard_deny)


async def collect_scope(
    ask: Ask, *, choose: Choose | None = None, notify: Notify = print, default_operator: str | None = None
) -> ScopeDocument:
    """Interactively collect an engagement scope.

    When ``choose`` is provided the target kind is picked from a menu; otherwise
    it is typed. ``notify`` receives validation messages (defaults to ``print``).
    """
    name = (await ask("Engagement name")).strip()
    if not name:
        raise EngagementError("An engagement name is required.")

    operator_default = default_operator or system_user()
    operator = (await ask("Operator", default=operator_default)).strip() or operator_default

    targets = await _collect_targets(ask, choose, notify, excluded=False)
    if not targets:
        raise EngagementError("At least one in-scope target is required.")
    excluded = await _collect_targets(ask, choose, notify, excluded=True)

    rate_raw = (await ask("Rate limit (requests/sec, blank for none)")).strip()
    rate_limit = float(rate_raw) if rate_raw else None

    criticality = (await ask("Default criticality", default="medium")).strip() or "medium"
    try:
        return ScopeDocument(
            name=name,
            operator=operator,
            default_criticality=criticality,
            rate_limit_rps=rate_limit,
            targets=targets,
            excluded=excluded,
        )
    except ValidationError as exc:
        raise EngagementError(f"Scope is invalid: {exc.error_count()} validation error(s)") from exc


async def confirm_authorization(ask: Ask, document: ScopeDocument, *, write: Notify = print) -> Authorization:
    """Show the scope and require the typed authorization phrase.

    A mismatch re-asks instead of discarding the run; the phrase must still match
    exactly before anything is persisted.
    """
    declared = [f"{target.kind}: {target.value}" for target in document.targets]
    statement = authorization_statement(document.name, document.operator, declared)
    write(statement)
    write(f"Type this exactly to authorize: {AUTHORIZATION_PHRASE}")
    while True:
        typed = await ask("Authorization phrase")
        if verify_confirmation(typed):
            return build_authorization(document.operator, confirmed=True)
        write("That did not match. Type the phrase exactly as shown, or /exit to cancel.")


async def offer_save(ask: Ask, document: ScopeDocument) -> Path | None:
    """Offer to save the entered scope to a file."""
    answer = (await ask("Save this scope to a file? [y/N]: ")).strip().lower()
    if answer not in {"y", "yes"}:
        return None
    path = default_scope_path(document.name)
    try:
        return save_scope_document(document, path)
    except OSError as exc:
        raise EngagementError("Could not save the scope file.") from exc


async def persist_engagement(
    repository: EngagementRepository,
    document: ScopeDocument,
    authorization: Authorization,
    *,
    scope_source: str,
    scope_file_path: str | None,
) -> Engagement:
    """Persist the engagement plus its scope and hard-deny entries."""
    declared = [f"{target.kind}: {target.value}" for target in document.targets]
    statement = authorization_statement(document.name, document.operator, declared)
    scope_rows = [_scope_row(target, excluded=False) for target in document.targets]
    scope_rows += [_scope_row(target, excluded=True) for target in document.excluded]
    hard_rows = [
        {"kind": entry.kind, "pattern": entry.pattern, "source": "builtin", "note": entry.note}
        for entry in BUILTIN_HARD_DENY
    ]
    hard_rows += [
        {"kind": entry.kind, "pattern": entry.pattern, "source": entry.source, "note": entry.note}
        for entry in document.hard_deny
    ]
    orm = await repository.create(
        name=document.name,
        operator=document.operator,
        authorized_at=authorization.authorized_at,
        authorization_statement=statement,
        scope_source=scope_source,
        scope_file_path=scope_file_path,
        default_criticality=document.default_criticality,
        rate_limit_rps=document.rate_limit_rps,
        scope_entries=scope_rows,
        hard_deny_entries=hard_rows,
    )
    return Engagement(
        id=orm.id,
        name=orm.name,
        operator=orm.operator,
        authorized_at=orm.authorized_at,
        authorization_statement=orm.authorization_statement,
        scope_source=scope_source,
        scope_file_path=orm.scope_file_path,
        default_criticality=orm.default_criticality,
        rate_limit_rps=orm.rate_limit_rps,
    )


async def _collect_targets(ask: Ask, choose: Choose | None, notify: Notify, *, excluded: bool) -> list[ScopeTarget]:
    """Collect target entries until the operator is done."""
    targets: list[ScopeTarget] = []
    title = "Excluded target" if excluded else "In-scope target"
    while True:
        if choose is not None:
            options = [(kind, kind) for kind in _TARGET_KINDS] + [("done", "Done")]
            kind = await choose(f"{title}: choose a kind", options, default="done")
            if kind == "done":
                break
        else:
            kind = (await ask(f"{title} kind (domain/wildcard/cidr/ip/url), blank to finish")).strip().lower()
            if not kind:
                break
            if kind not in _TARGET_KINDS:
                notify("Unknown target kind. Use domain/wildcard/cidr/ip/url.")
                continue
        value = (await ask(f"{title} value (e.g. http://host:port)")).strip()
        if not value:
            notify("Target value cannot be empty.")
            continue
        try:
            targets.append(ScopeTarget(kind=kind, value=value))
        except ValidationError:
            notify("That target is not valid.")
    return targets


def _scope_row(target: ScopeTarget, *, excluded: bool) -> dict:
    """Map a scope target to a storage row."""
    return {
        "kind": target.kind,
        "value": target.value,
        "excluded": excluded,
        "criticality": target.criticality,
        "note": target.note,
    }


def system_user() -> str:
    """Best-effort default operator name."""
    try:
        return getpass.getuser()
    except Exception:
        return "operator"
