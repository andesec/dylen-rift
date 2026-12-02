"""Model catalog for the OpenCode Go provider.

Only the curated subset below ships. The full supported set lives in
``agent/notes/06-opencode-port.md`` — adding it later is a data change here
(new ``ModelInfo`` entries plus their family mapping in ``thinking.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

GO_OPENAI_BASE_URL = "https://opencode.ai/zen/go/v1"
GO_ANTHROPIC_BASE_URL = "https://opencode.ai/zen/go"

MUSE_SPARK_TRAINS_WARNING = "Muse Spark Contributor trains on your prompts — never use it on sensitive client data."


@dataclass(frozen=True)
class ModelInfo:
    """Static catalog entry for one model."""

    id: str
    api_name: str
    wire: str  # "chat" (/chat/completions) or "responses" (/responses)
    family: str  # thinking-registry family key (see thinking.py)
    display_name: str
    reasoning_levels: tuple[str, ...]  # wire-supported effort ladder shown in the desktop picker
    default_reasoning: str
    structured_output: str  # "native" (JSON-schema response_format) or "prompted"
    retention: str
    trains_on_prompts: bool
    cost_note: str
    description: str


MODEL_CATALOG: dict[str, ModelInfo] = {
    "deepseek-v4.1-flash": ModelInfo(
        id="deepseek-v4.1-flash",
        api_name="deepseek-v4.1-flash",
        wire="chat",
        family="deepseek",
        display_name="DeepSeek V4.1 Flash",
        reasoning_levels=("minimal", "low", "medium", "high", "xhigh"),
        default_reasoning="medium",
        structured_output="prompted",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Default. Fast DeepSeek chat model.",
    ),
    "muse-spark-1.3-contributor": ModelInfo(
        id="muse-spark-1.3-contributor",
        api_name="muse-spark-1.3-contributor",
        wire="responses",
        family="muse-spark",
        display_name="Muse Spark 1.3",
        reasoning_levels=("low", "medium", "high"),
        default_reasoning="medium",
        structured_output="native",
        retention="Trains on prompts",
        trains_on_prompts=True,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Responses-wire model. " + MUSE_SPARK_TRAINS_WARNING,
    ),
    "glm-5.3": ModelInfo(
        id="glm-5.3",
        api_name="glm-5.3",
        wire="chat",
        family="glm",
        display_name="GLM 5.3",
        reasoning_levels=("low", "high", "max"),
        default_reasoning="max",
        structured_output="prompted",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="General Language Model v5.3 for reasoning & complex tool use.",
    ),
    "glm-5.2": ModelInfo(
        id="glm-5.2",
        api_name="glm-5.2",
        wire="chat",
        family="glm",
        display_name="GLM 5.2",
        reasoning_levels=("off", "on"),
        default_reasoning="on",
        structured_output="prompted",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Stable GLM 5.2 chat model.",
    ),
    "kimi-k2.7-code": ModelInfo(
        id="kimi-k2.7-code",
        api_name="kimi-k2.7-code",
        wire="chat",
        family="kimi",
        display_name="Kimi K2.7 Code",
        reasoning_levels=("off", "on"),
        default_reasoning="on",
        structured_output="native",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Specialized coding and payload analysis model.",
    ),
    "mimo-v2.6-pro": ModelInfo(
        id="mimo-v2.6-pro",
        api_name="mimo-v2.6-pro",
        wire="chat",
        family="mimo",
        display_name="MiMo V2.6 Pro",
        reasoning_levels=("low", "medium", "high"),
        default_reasoning="medium",
        structured_output="prompted",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Pro-tier multi-modal reasoning engine.",
    ),
    "qwen4-max": ModelInfo(
        id="qwen4-max",
        api_name="qwen4-max",
        wire="chat",
        family="qwen",
        display_name="Qwen 4 Max",
        reasoning_levels=("low", "medium", "high"),
        default_reasoning="medium",
        structured_output="native",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Anthropic-wire compatible Qwen 4 Max high-capacity model.",
    ),
}

_ALIAS_TO_CANONICAL = {info.api_name: info.id for info in MODEL_CATALOG.values()}


def resolve_model_id(model_id_or_alias: str) -> str:
    """Resolve a canonical id, API name, or alias to the canonical catalog id."""
    from app.exceptions import UnknownModelError

    key = model_id_or_alias.strip()
    if key in MODEL_CATALOG:
        return key
    if key in _ALIAS_TO_CANONICAL:
        return _ALIAS_TO_CANONICAL[key]
    raise UnknownModelError(f"Unknown model: {key}")
