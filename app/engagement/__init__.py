"""Engagement subsystem: scope models, onboarding, consent, and scope formats."""

from __future__ import annotations

from app.engagement.consent import (
    AUTHORIZATION_PHRASE,
    Authorization,
    authorization_statement,
    build_authorization,
    verify_confirmation,
)
from app.engagement.models import Engagement, ScopeDocument, ScopeTarget
from app.engagement.onboarding import (
    BUILTIN_HARD_DENY,
    build_gate,
    collect_scope,
    confirm_authorization,
    default_scope_path,
    offer_save,
    persist_engagement,
    save_scope_document,
    scopes_dir,
    system_user,
)
from app.engagement.scope_formats import (
    LoadedScope,
    load_scope_file,
    parse_burp,
    parse_hackerone,
    parse_hackerone_csv,
)

__all__ = [
    "AUTHORIZATION_PHRASE",
    "Authorization",
    "BUILTIN_HARD_DENY",
    "Engagement",
    "LoadedScope",
    "ScopeDocument",
    "ScopeTarget",
    "authorization_statement",
    "build_authorization",
    "build_gate",
    "collect_scope",
    "confirm_authorization",
    "default_scope_path",
    "load_scope_file",
    "offer_save",
    "parse_burp",
    "parse_hackerone",
    "parse_hackerone_csv",
    "persist_engagement",
    "save_scope_document",
    "scopes_dir",
    "system_user",
    "verify_confirmation",
]
