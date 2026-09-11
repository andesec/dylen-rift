"""Go provider layer: catalog, thinking registry, headers, cache, factory."""

from __future__ import annotations

from app.providers.cache import DEFAULT_RETENTION, build_cache_extra_body
from app.providers.catalog import GO_ANTHROPIC_BASE_URL, GO_OPENAI_BASE_URL, MODEL_CATALOG, ModelInfo, resolve_model_id
from app.providers.factory import build_request_settings, create_model
from app.providers.headers import SESSION_HEADER, build_headers, user_agent
from app.providers.thinking import MAX_OUTPUT_TOKENS, opencode_request_settings

__all__ = [
    "DEFAULT_RETENTION",
    "GO_ANTHROPIC_BASE_URL",
    "GO_OPENAI_BASE_URL",
    "MAX_OUTPUT_TOKENS",
    "MODEL_CATALOG",
    "ModelInfo",
    "SESSION_HEADER",
    "build_cache_extra_body",
    "build_headers",
    "build_request_settings",
    "create_model",
    "opencode_request_settings",
    "resolve_model_id",
    "user_agent",
]
