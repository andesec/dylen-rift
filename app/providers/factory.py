"""Model factory: route by wire shape and assemble per-request settings.

``extra_body``/``extra_headers`` is the passthrough mechanism. This module is
the only place where the thinking slice (``thinking.py``), the cache slice
(``cache.py``), and the request headers (``headers.py``) are merged, so the
header/cache wiring stays provable by inspection.
"""

from __future__ import annotations

from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from app.providers.audit import instrument_model
from app.providers.cache import DEFAULT_RETENTION, build_cache_extra_body
from app.providers.catalog import GO_OPENAI_BASE_URL, MODEL_CATALOG, resolve_model_id
from app.providers.headers import build_headers
from app.providers.thinking import opencode_request_settings

# The generic OpenAI profile claims JSON-schema/JSON-object support for every
# model, but the Go provider rejects those response_format types for models that
# only do prompted output. Clear both so the request carries no response_format.
PROMPTED_ONLY_PROFILE = ModelProfile(supports_json_schema_output=False, supports_json_object_output=False)


def create_model(model_id_or_alias: str, *, api_key: str) -> Model:
    """Create a chat or responses model routed by the catalog wire shape.

    Every model is wrapped for LLM call auditing; the wrapper is inert until a
    session installs an audit sink.
    """
    canonical = resolve_model_id(model_id_or_alias)
    info = MODEL_CATALOG[canonical]
    provider = OpenAIProvider(base_url=GO_OPENAI_BASE_URL, api_key=api_key)
    profile = PROMPTED_ONLY_PROFILE if info.structured_output == "prompted" else None
    if info.wire == "responses":
        base = OpenAIResponsesModel(info.api_name, provider=provider, profile=profile)
    else:
        base = OpenAIChatModel(info.api_name, provider=provider, profile=profile)
    return instrument_model(base)


def build_request_settings(
    model_id_or_alias: str,
    *,
    session_id: str,
    level: str,
    thinking: bool = True,
    retention: str = DEFAULT_RETENTION,
) -> ModelSettings:
    """Merge thinking params, cache key/retention, and headers into settings."""
    thinking_settings = opencode_request_settings(resolve_model_id(model_id_or_alias), level, thinking=thinking)
    thinking_body = dict(thinking_settings.get("extra_body") or {})
    cache_body = build_cache_extra_body(session_id, retention)
    settings: ModelSettings = {
        "max_tokens": thinking_settings.get("max_tokens"),
        "extra_body": {**thinking_body, **cache_body},
        "extra_headers": build_headers(session_id),
    }
    return settings
