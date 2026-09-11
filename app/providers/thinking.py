"""Per-family thinking-params registry.

Pure function :func:`opencode_request_settings` maps (model, level) to a
``ModelSettings`` slice carrying only thinking-related keys
(``extra_body`` thinking params, ``max_tokens``). The caller (``factory.py``)
merges this with the cache slice and request headers.

Populated for the three M0 families (omen, deepseek, muse-spark). Every other
family from ``agent/notes/06-opencode-port.md`` is an explicit stub raising
:exc:`UnsupportedFamilyError` so missing coverage fails loudly instead of
silently sending the wrong wire format.
"""

from __future__ import annotations

from pydantic_ai.settings import ModelSettings

from app.exceptions import UnsupportedFamilyError
from app.providers.catalog import MODEL_CATALOG, resolve_model_id

MAX_OUTPUT_TOKENS = 25_000

DEEPSEEK_EFFORT = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max"}
OMEN_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high"}
MUSE_SPARK_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high"}


def _deepseek_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build DeepSeek params: thinking toggle plus reasoning effort."""
    # Temperature is deliberately never set: DeepSeek rejects it when thinking is on.
    state = "enabled" if thinking else "disabled"
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"thinking": {"type": state}, "reasoning_effort": DEEPSEEK_EFFORT[level]},
    }
    return settings


def _omen_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build Omen params (M0 best-effort reasoning-effort passthrough)."""
    # Omen has no entry in the port registry; effort passthrough verified later
    # against the live catalog. Temperature left at the provider default.
    extra_body: dict = {}
    if thinking:
        extra_body["reasoning_effort"] = OMEN_EFFORT[level]
    settings: ModelSettings = {"max_tokens": MAX_OUTPUT_TOKENS, "extra_body": extra_body}
    return settings


def _muse_spark_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build Muse Spark (Responses) reasoning params."""
    # Responses wire: top-level reasoning object. Muse Spark cannot take "none",
    # so thinking-off still floors at "low". Summary stays "auto".
    del thinking  # effort floor applies whether thinking is on or off
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"reasoning": {"effort": MUSE_SPARK_EFFORT[level], "summary": "auto"}},
    }
    return settings


def opencode_request_settings(model_id: str, level: str, *, thinking: bool = True) -> ModelSettings:
    """Return the thinking-params slice for a model at a unified level.

    Levels are ``minimal|low|medium|high|xhigh``.
    """
    canonical = resolve_model_id(model_id)
    family = MODEL_CATALOG[canonical].family
    if family == "deepseek":
        return _deepseek_settings(level, thinking=thinking)
    if family == "omen":
        return _omen_settings(level, thinking=thinking)
    if family == "muse-spark":
        return _muse_spark_settings(level, thinking=thinking)
    raise UnsupportedFamilyError(f"Thinking params for family '{family}' are not mapped yet.")
