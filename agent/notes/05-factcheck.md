# 05 — Fact-check of plan assumptions (2026-09-10)

Verified against primary docs before rewriting the plan.

## PydanticAI (framework) — CONFIRMED, with corrections

- **Confirmed:** model-agnostic; first-party providers include OpenAI, Anthropic, Google/Gemini, xAI, Bedrock, Cerebras, Cohere, Groq, Hugging Face, Mistral, OpenRouter, Z.AI, Ollama, and many **OpenAI-compatible** endpoints (DeepSeek, vLLM, LiteLLM, Azure, etc.) via `OpenAIChatModel` + `OpenAIProvider(base_url=..., api_key=...)`.
- **Correction — capabilities already exist.** PydanticAI exposes `model.profile` (a `ModelProfile` TypedDict) with `supports_tools`, `supports_json_schema_output`, `supported_native_tools`, and `model.context_window`. The plan's hand-rolled "capability registry" should be replaced/augmented by these. `context_window` also directly supports the plan's compaction trigger.
- **Correction — unified thinking exists.** PydanticAI has a unified `thinking` setting/capability ("only ever influences the effort"). Provider-specific knobs live in typed settings classes (`OpenAIModelSettings`, `OpenAIChatModelSettings`, `OpenAIResponsesModelSettings`, e.g. `openai_reasoning_effort`, `openai_reasoning_mode`, `openai_service_tier`). So the custom cross-provider `thinking` schema is **partly reinventing** — map to the native `thinking` where supported and use provider-specific fields for edge cases.
- **RESOLVED — passthrough works.** `ModelSettings` includes `extra_body` and `extra_headers` (supported by OpenAI and Anthropic model classes), plus `openai_reasoning_effort` and the unified `thinking`/`anthropic_thinking` fields. The original phrasing ("merges unknown keys") was imprecise, but the capability exists and is the supported mechanism for the per-family thinking params. So the dylen-engine registry ports cleanly — see `notes/06-opencode-port.md`.
- The plan's "forced streaming to avoid CF 524s" is an **environment-specific dylen-engine quirk**, not a general requirement. Keep as a config flag.

## OpenCode Go and Zen — CONFIRMED (two separate providers)

**OpenCode Go** (the primary provider for dylen-pt) is a **$10/month subscription** for open coding models. Its API base is **`https://opencode.ai/zen/go/v1`** — so the original plan's `zen/go/v1` naming is actually **correct for Go**. Monitored as a coding-agent client, so it has client requirements:

- Send typical coding-agent traffic.
- Identify with our own User-Agent (e.g. `dylen-pt/0.1`), not a generic SDK/HTTP name.
- Send a stable `x-opencode-session: <conversation-id>` per conversation (routing + prompt caching).
- `/connect` in OpenCode; API key from `opencode.ai/auth`. Env var `OPENCODE_API_KEY`.

Go wire shapes (route by family):
- OpenAI-compatible `/chat/completions`: GLM-5.3/5.3-Flash/5.2, Kimi K2.7 Code/K2.6, DeepSeek V4.1 Flash, LongCat-2.0, MiMo V2.5/Pro, Hy3/Hy4-preview.
- OpenAI Responses `/responses`: Muse Spark 1.3/1.2 Contributor.
- Anthropic `/messages`: Qwen3.8 Max/Flash, MiniMax M3.
- Catalog: `https://opencode.ai/zen/go/v1/models`.

**Model set decision:** Kimi K3, GPT 5.6 Luna, Grok 4.6, all Qwen below 3.8, and all DeepSeek except V4.1 are **excluded**. See `06-opencode-port.md`.

Go usage limits are monthly dollar caps per model, enforced at 5h (20%), weekly (50%), monthly (100%). Examples: MiMo-V2.5 / GLM-5.3-Flash / Kimi K2.7 Code = $60; GLM-5.3 = $15. Surface this so a long pentest doesn't silently stall.

**OpenCode Zen** is a separate, broader pay-as-you-go gateway at `https://opencode.ai/zen/v1` (`/responses`, `/messages`, `/chat/completions`, `/models/<model>`; catalog `/models`). Secondary for dylen-pt.

**Privacy (matters for positioning):** Go is mostly **0-day retention**. The main exception in our supported set is **Muse Spark Contributor, which trains on your prompts**. (Grok 4.6 and GPT 5.6 Luna were 30-day retention, but both are excluded.) Zen is US-hosted, zero-retention except free models, and OpenAI/Anthropic 30-day retention. For sensitive client data, prefer 0-retention models or a local model.

## Methodologies

- **WSTG:** current stable is **v4.2**; **v5.0 is in development** (2026). IDs look like `WSTG-INPV-05`. The plan's WSTG mapping is valid, but **pin to versioned IDs** (`WSTG-v42-...`) because IDs can change between versions.
- **PTES:** the 7 phases (Pre-engagement, Intelligence Gathering, Threat Modeling, Vulnerability Analysis, Exploitation, Post Exploitation, Reporting) are confirmed. **But PTES is effectively dormant** — official wiki last edited 2014, docs fork Release 1.1 (2022). Use PTES only as a conceptual phase scaffold; treat **WSTG + OWASP Top 10 + ASVS** as the maintained authorities.

## OWASP Juice Shop scenario — CORRECTED

- SQL Injection is confirmed in Juice Shop, but **"scoreboard injection" is wrong.** SQLi lives in:
  - Login bypass: `' OR 1=1--` (challenge "Login Admin").
  - Product search UNION SQLi: `GET /rest/products/search?q=...` (challenges "Database Schema", "User Credentials", "Ephemeral Accountant").
- "Score Board" is a separate Miscellaneous/Tutorial challenge, not an injection.
- Current release ~v20.2.0. Use login-bypass / product-search SQLi as the M1/M2 scenario check.

## Stack assumptions — CONFIRMED

- Python 3.12+, `uv`, PydanticAI, Rich, prompt_toolkit are all valid choices.
- Local vuln targets: OWASP Juice Shop, DVWA — valid and current.
