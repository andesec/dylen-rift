"""M0 model catalog for the OpenCode Go provider.

Only three models ship in M0. The full supported set lives in
``agent/notes/06-opencode-port.md`` — adding it later is a data change here
(new ``ModelInfo`` entries plus their family mapping in ``thinking.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

GO_OPENAI_BASE_URL = "https://opencode.ai/zen/go/v1"
GO_ANTHROPIC_BASE_URL = "https://opencode.ai/zen/go"

MUSE_SPARK_TRAINS_WARNING = "Muse Spark Contributor trains on your prompts — never use it on sensitive client data."

# Canonical id -> API wire name. The user may type either side (see resolve_model_id).
API_ALIASES = {"deepseek-v4.1-flash": "deepseek-flash"}


@dataclass(frozen=True)
class ModelInfo:
    """Static catalog entry for one model."""

    id: str
    api_name: str
    wire: str  # "chat" (/chat/completions) or "responses" (/responses)
    family: str  # thinking-registry family key (see thinking.py)
    retention: str
    trains_on_prompts: bool
    cost_note: str
    description: str


MODEL_CATALOG: dict[str, ModelInfo] = {
    "omen-alpha": ModelInfo(
        id="omen-alpha",
        api_name="omen-alpha",
        wire="chat",
        family="omen",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Suggested default. Generalist coding model on the chat wire shape.",
    ),
    "deepseek-v4.1-flash": ModelInfo(
        id="deepseek-v4.1-flash",
        api_name="deepseek-flash",
        wire="chat",
        family="deepseek",
        retention="0-day",
        trains_on_prompts=False,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Fast DeepSeek chat model (API name: deepseek-flash).",
    ),
    "muse-spark-1.3-contributor": ModelInfo(
        id="muse-spark-1.3-contributor",
        api_name="muse-spark-1.3-contributor",
        wire="responses",
        family="muse-spark",
        retention="Trains on prompts",
        trains_on_prompts=True,
        cost_note="Metered against the Go subscription cap; check opencode.ai usage.",
        description="Responses-wire model. " + MUSE_SPARK_TRAINS_WARNING,
    ),
}

_ALIAS_TO_CANONICAL = {alias: canonical for canonical, alias in API_ALIASES.items()}
_ALIAS_TO_CANONICAL.update({info.api_name: info.id for info in MODEL_CATALOG.values()})


def resolve_model_id(model_id_or_alias: str) -> str:
    """Resolve a canonical id, API name, or alias to the canonical catalog id."""
    from app.exceptions import UnknownModelError

    key = model_id_or_alias.strip()
    if key in MODEL_CATALOG:
        return key
    if key in _ALIAS_TO_CANONICAL:
        return _ALIAS_TO_CANONICAL[key]
    raise UnknownModelError(f"Unknown model: {key}")
