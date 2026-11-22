"""Per-family thinking-params registry.

Pure function :func:`opencode_request_settings` maps (model, level) to a
``ModelSettings`` slice carrying only thinking-related keys
(``extra_body`` thinking params, ``max_tokens``). The caller (``factory.py``)
merges this with the cache slice and request headers.

Populated for the supported families (deepseek, muse-spark). Every other family
from ``agent/notes/06-opencode-port.md`` is an explicit stub raising
:exc:`UnsupportedFamilyError` so missing coverage fails loudly instead of
silently sending the wrong wire format.
"""

from __future__ import annotations

from pydantic_ai.settings import ModelSettings

from app.exceptions import UnsupportedFamilyError
from app.providers.catalog import MODEL_CATALOG, resolve_model_id

MAX_OUTPUT_TOKENS = 25_000

DEEPSEEK_EFFORT = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
MUSE_SPARK_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high"}
MIMO_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high"}
MIMO_BUDGET = {"minimal": 8192, "low": 8192, "medium": 16384, "high": 32768, "xhigh": 32768}
QWEN_BUDGET = {"minimal": 1024, "low": 1024, "medium": 4096, "high": 8192, "xhigh": 8192}


def _deepseek_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build DeepSeek params: thinking toggle plus reasoning effort."""
    # Temperature is deliberately never set: DeepSeek rejects it when thinking is on.
    state = "enabled" if thinking else "disabled"
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"thinking": {"type": state}, "reasoning_effort": DEEPSEEK_EFFORT.get(level, "high")},
    }
    return settings


def _muse_spark_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build Muse Spark (Responses) reasoning params."""
    # Responses wire: top-level reasoning object. Muse Spark cannot take "none",
    # so thinking-off still floors at "low". Summary stays "auto".
    del thinking  # effort floor applies whether thinking is on or off
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"reasoning": {"effort": MUSE_SPARK_EFFORT.get(level, "medium"), "summary": "auto"}},
    }
    return settings


def _glm_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build GLM (5.2) params: binary thinking toggle."""
    is_on = thinking and level not in ("off", "disabled", "none")
    state = "enabled" if is_on else "disabled"
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"thinking": {"type": state}},
    }
    return settings


GLM_5_3_EFFORT = {"low": "low", "high": "high", "max": "max"}


def _glm_5_3_settings(level: str) -> ModelSettings:
    """Build GLM-5.3 params: graded reasoning_effort ladder (low/high/max).

    The OpenCode Go gateway accepts the wire-exact low/high/max ladder and
    thinking is mandatory on this model (the gateway rejects
    ``thinking.type=disabled``), so unknown levels fall back to the Z.ai
    server default of "max".
    """
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"reasoning_effort": GLM_5_3_EFFORT.get(level, "max")},
    }
    return settings


def _kimi_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build Kimi params: binary thinking toggle (no temperature)."""
    is_on = thinking and level not in ("off", "disabled", "none")
    state = "enabled" if is_on else "disabled"
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {"thinking": {"type": state}},
    }
    return settings


def _mimo_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build MiMo V2.5 Pro params: reasoning effort + token budget."""
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {
            "reasoning_effort": MIMO_EFFORT.get(level, "medium"),
            "budget_tokens": MIMO_BUDGET.get(level, 16384),
        },
    }
    return settings


def _qwen_settings(level: str, *, thinking: bool) -> ModelSettings:
    """Build Qwen Anthropic-wire params: enable toggle + token budget."""
    is_on = thinking and level not in ("off", "disabled", "none")
    settings: ModelSettings = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "extra_body": {
            "enable_thinking": is_on,
            "thinking_budget": QWEN_BUDGET.get(level, 4096),
        },
    }
    return settings


def opencode_request_settings(model_id: str, level: str, *, thinking: bool = True) -> ModelSettings:
    """Return the thinking-params slice for a model at a unified level.

    Levels are ``minimal|low|medium|high|xhigh`` or model-native.
    """
    canonical = resolve_model_id(model_id)
    family = MODEL_CATALOG[canonical].family
    if family == "deepseek":
        return _deepseek_settings(level, thinking=thinking)
    if family == "muse-spark":
        return _muse_spark_settings(level, thinking=thinking)
    if family == "glm":
        if canonical == "glm-5.3":
            return _glm_5_3_settings(level)
        return _glm_settings(level, thinking=thinking)
    if family == "kimi":
        return _kimi_settings(level, thinking=thinking)
    if family == "mimo":
        return _mimo_settings(level, thinking=thinking)
    if family == "qwen":
        return _qwen_settings(level, thinking=thinking)
    raise UnsupportedFamilyError(f"Thinking params for family '{family}' are not mapped yet.")
