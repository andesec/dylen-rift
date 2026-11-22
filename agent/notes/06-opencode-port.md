# 06 — Porting reference: `dylen-engine/app/ai/providers/opencode.py`

The proven implementation to adapt. 2,363 lines, but most is app-specific (audit, telemetry, file refs, token-limit continuation, JSON repair). For dylen-pt we port the **routing + thinking registry + headers**, and let PydanticAI handle tool calls/structured output/streaming.

## What to port (small, high-value)

### Base URLs (confirmed)
```python
GO_OPENAI_BASE_URL   = "https://opencode.ai/zen/go/v1"
GO_ANTHROPIC_BASE_URL= "https://opencode.ai/zen/go"   # SDK appends /v1/messages
ZEN_OPENAI_BASE_URL  = "https://opencode.ai/zen/v1"
```

### Supported model set (dylen-pt decision)

**Excluded on purpose: Kimi K3, GPT 5.6 Luna, Grok 4.6, every Qwen below 3.8, and every DeepSeek except V4.1.**

```python
# /chat/completions (OpenAI-compatible)
GO_OPENAI_MODELS = {
    "glm-5.3", "glm-5.3-flash", "glm-5.2",
    "kimi-k2.7-code", "kimi-k2.6",
    "deepseek-v4.1-flash",
    "mimo-v2.6-pro",
    "longcat-2.0", "hy3", "hy4-preview",
}
# /messages (Anthropic-compatible)
GO_ANTHROPIC_MODELS = {"qwen4-max", "qwen3.8-flash", "minimax-m3"}
# /responses (OpenAI Responses)
GO_RESPONSES_MODELS = {"muse-spark-1.3-contributor", "muse-spark-1.2-contributor"}
# Zen (secondary)
ZEN_OPENAI_MODELS = {"big-pickle", "mimo-v2.5-free", "nemotron-3-ultra-free", "nemotron-3.5-lightning-free"}
# Current provider IDs are sent unchanged; no DeepSeek alias translation.
```

Notes:
- Dropping Grok/Luna leaves only **Muse Spark** on `/responses`. Muse Spark Contributor **trains on your prompts** — never use it on sensitive client data.
- Updated 2026-11-17: send `deepseek-v4.1-flash` unchanged. The former `deepseek-flash` wire alias now returns HTTP 400.
- Verify each supported model against the live `…/zen/go/v1/models` catalog before shipping; endpoint sets drift.

### Structured-output capability sets (PydanticAI profiles won't know these custom IDs)
```python
STRUCTURED_OUTPUT_MODELS = {"kimi-k2.7-code","kimi-k2.6","mimo-v2.6-pro","muse-spark-1.2-contributor",
    "muse-spark-1.3-contributor","qwen4-max"}
JSON_MODE_MODELS = {"glm-5.2","glm-5.3","glm-5.3-flash","longcat-2.0","big-pickle"}
```
Use these to override/augment `model.profile` for Zen/Go model IDs.

### Thinking-param registry (the crown jewel — per-family wire format)
Repo levels are unified (`minimal|low|medium|high|xhigh`); each family maps differently:

| Family | Wire format |
|---|---|
| DeepSeek | `extra_body["thinking"]={"type":enabled/disabled}` + top-level `reasoning_effort` (`low/high/max`; xhigh→max) |
| Qwen | `extra_body["enable_thinking"]=bool` + `extra_body["thinking_budget"]` (1024/4096/8192). **Structured output disables thinking** |
| GLM-5.3 | `extra_body["reasoning_effort"]="low"/"high"/"max"` — Go accepts the wire-exact ladder; thinking is mandatory (gateway rejects `disabled`), default `max` |
| GLM (5.2) | `extra_body["thinking"]={"type":enabled/disabled}` |
| Kimi | `extra_body["thinking"]={"type":enabled/disabled}`; **no temperature** |
| MiMo V2.5 Pro | top-level `reasoning_effort` (low/medium/high) + `extra_body["budget_tokens"]` (8192/16384/32768) |
| Legacy MiMo | `extra_body["thinking"]={"type":enabled/disabled}` |
| Nemotron 3.5 Lightning | `extra_body["chat_template_kwargs"]={"enable_thinking":bool}` |
| Hy3 / Hy4-preview | top-level `reasoning_effort` = `none/low/high` |
| Anthropic family (MiniMax, Qwen Max/Plus) | top-level `thinking={"type":"enabled","budget_tokens":1024/4096/8192}` |
| Responses (Muse Spark) | top-level `reasoning={"effort":..., "summary":"auto"}`; Muse Spark can't take `none` → use `low` |

Budget maps: Anthropic/Qwen `{minimal:1024, low:1024, medium:4096, high:8192}`; MiMo `{low:8192, medium:16384, high:32768}`.

**Temperature exclusions:** DeepSeek (when thinking on) and Kimi reject/discourage temperature.

### Defaults
- `max_output_tokens` default: **25,000**.
- **Force streaming** (`_FORCE_STREAM_MODE=True`) to avoid Cloudflare 524 on long non-streaming requests. Port as a config flag.

## How it maps onto PydanticAI (verified)

PydanticAI's `ModelSettings` **supports `extra_body` and `extra_headers`** on OpenAI and Anthropic model classes, plus `openai_reasoning_effort` / unified `thinking` / `anthropic_thinking`. So the registry becomes a pure function:

```python
def opencode_request_settings(model_id: str, level: str, *, thinking: bool, schema: bool) -> ModelSettings:
    # returns ModelSettings(extra_body={...}, extra_headers={...}, reasoning_effort=..., temperature=...)
```

Wire it with:
```python
model = OpenAIChatModel(
    api_model_name,
    provider=OpenAIProvider(
        base_url=GO_OPENAI_BASE_URL,
        api_key=os.environ["OPENCODE_API_KEY"],
        openai_client=AsyncOpenAI(base_url=GO_OPENAI_BASE_URL, max_retries=0, default_headers=BASE_HEADERS),
    ),
)
```
and pass the computed `ModelSettings` per call. Anthropic-family models use `AnthropicModel` with `base_url="https://opencode.ai/zen/go"`. The previous "unknown ModelSettings merge" uncertainty is **resolved** — `extra_body` is the supported mechanism.

## Headers — a deliberate decision

The dylen-engine code **impersonates the native CLI**:
```
x-opencode-client: cli
x-opencode-project: <sha1("git-remote:github.com/andesec/dylen-engine")>
x-opencode-session: ses_<sha256-derived>
x-opencode-request: msg_<26-char id>
User-Agent: opencode/1.18.29
```
The **Go docs explicitly ask clients to identify with their own User-Agent** ("such as `my-coding-agent/1.0`") and send a stable `x-opencode-session`, and say traffic is monitored for abuse. Mimicking the native UA is therefore a ToS/abuse-monitoring risk.

**Decision for dylen-pt: comply.** `User-Agent: dylen-pt/<version>`, keep a stable `x-opencode-session: <conversation-id>`, and do **not** forge `x-opencode-client/project/request`. Keep header construction behind one function. (dylen-engine made a different call; note the divergence.)

## What NOT to port
- The 2,000 lines of audit/telemetry/file/multimodal/token-continuation/JSON-repair machinery. PydanticAI owns tool calls, structured output, and streaming. Re-add only if a concrete need appears.

## M1 addendum (2026-09-11)

- M1 drives the model with structured output only: `PromptedOutput` / `NativeOutput`, never `ToolOutput`. `app/agent/deps.py::output_spec` picks `NativeOutput` when the model profile reports `supports_json_schema_output`, otherwise `PromptedOutput`.
- Tool schemas are now a discriminated union on `kind` (`ShellAction`, `CoverageAction`, `FindingAction`, `AskUserAction`, `FinishAction`) returned inside `AgentDecision`; one action per turn.
- Per-request settings still merge the thinking slice (`thinking.py`), the cache slice (`cache.py`), and headers (`headers.py`) in `providers/factory.py`. M1 does not add provider endpoints or model IDs.

## Catalog update (2026-09-12)

- The shipped catalog (`app/providers/catalog.py`) now contains only `deepseek-v4.1-flash` and `muse-spark-1.3-contributor`. The app default is `deepseek-v4.1-flash`; `omen-alpha` was removed from the app catalog and the supported sets.
- `app/providers/thinking.py` dropped the `omen` family and its `OMEN_EFFORT` map; the remaining mapped families are `deepseek` and `muse-spark`.
- `deepseek-v4.1-flash` is not in `STRUCTURED_OUTPUT_MODELS`, so it is marked `structured_output="prompted"` in `app/providers/catalog.py`. Capability is catalog data, not the generic OpenAI `model.profile` (which claims JSON-schema support and produced a live 400: `[invalid_request_error] This response_format type is unavailable now`). `output_spec` now reads `ModelInfo.structured_output`.

## LLM call audit (2026-09-12)

Ported from `../dylen-engine` (`app/telemetry/llm_audit.py`, `app/ai/providers/audit.py`, `app/schema/audit.py`). Every model API request now writes one row to `llm_call_audit`.

- **Table + migration**: `app/storage/models.py::LlmCallAudit`, Alembic `0003_llm_call_audit.py`. Postgres `TEXT` for request/response bodies (audit data, not reusable storage). Columns: `session_id` (no FK, so pre-authorization onboarding calls are recorded), agent, purpose, provider, model, request_type, request/response payloads, status, error, input/output/total/thinking/cache-read/cache-write tokens, `usage_json`, duration, started/finished/created timestamps.
- **Process** (`app/telemetry/llm_audit.py`): `start_llm_call()` inserts `pending` before the request; `finalize_llm_call()` updates in a `finally` with response, normalized usage, duration, and `success`/`error`. Insert/update failures are logged and swallowed so auditing never breaks a run.
- **Context** (`app/telemetry/context.py`): `audit_session()` installs the repo + session id for a run; `llm_call_context(agent=..., purpose=...)` tags each call. The flow sets these around onboarding, research, testing, and executor calls.
- **Wrapper** (`app/providers/audit.py`): `AuditModel(WrapperModel)` wraps `request()`; `create_model` instruments every model. Inert until a sink is installed.
- **Redaction**: request/response/error strings pass through `app.security.redaction.redact` before storage.
- `usage_records` is unchanged; `llm_call_audit` is the detailed per-call record, `usage_records` stays the aggregate. `/calls [n]` shows the most recent rows.

## Streaming + reasoning display (2026-09-12)

Agents now run through `agent.run_stream_events()` (`app/agent/streaming.py::run_agent_streamed`) instead of `agent.run()`. All agents still use structured output, so the assistant *message* only exists once the response is parsed; PydanticAI's partial `stream_output()` does not emit a string field until its closing quote, so prose cannot stream under the structured contract. Reasoning parts (`ThinkingPart`) *do* stream, so they are forwarded token-by-token to the UI as a dim, collapsible block above the message.

- The audit wrapper gained `AuditModel.request_stream`, so streamed requests are audited exactly like non-streamed ones (the earlier `request()`-only wrapper would have silently skipped every streamed call).
- Assistant messages are rendered with Textual's `Markdown` widget; the transcript is a `VerticalScroll` of widgets (not `RichLog`) so collapsible reasoning blocks can live inline.
- Prompts (`system.md`, `onboarding.md`) instruct `say` to be Markdown with blank-line paragraph separation and `-` bullets.
- If the Go provider returns no reasoning for a model, the thinking block simply does not appear.


## Authentication error messages (2026-11-17)

Desktop onboarding failed with provider HTTP 401 and `api_key_expired`; the engagement flow replaced it with its generic failure message. `app/flow.py` now maps that structured error to a clear expired-key message with replacement/restart steps, and other provider 401 errors to rejected-key guidance. Existing flow error handlers share the mapper; unrelated error messages and recovery control flow remain unchanged. Provider response bodies are never included in these user messages. Reviewed by source inspection only; no automated checks or model probes were run. Replacing the expired credential is still required.

## Model slug refresh (2026-11-17)

The next onboarding attempt returned HTTP 400: `deepseek-flash` is not included in Go. Read the public `https://opencode.ai/zen/go/v1/models` catalog without credentials or inference calls: DeepSeek now uses `deepseek-v4.1-flash`; MiMo V2.5 Pro is absent and V2.6 Pro is listed. The user explicitly approved replacing the MiMo picker entry. Updated the canonical catalog and both desktop picker lists; removed obsolete DeepSeek translation. All seven outgoing slugs match the public catalog by CLI comparison. Shared flow error messages now cover provider HTTP failures beyond authentication without exposing response bodies. No automated checks or inference requests were run.

Canonical change record: `TODO/provider-model-slugs.md`. Remaining separate defect found during metadata inspection: Qwen 3.8 Max advertises `messages`, but the factory routes it through chat completions. MiMo request parameters and live behavior have not been verified; this change updates slugs and picker names only. Catalog and desktop lists remain static, so future provider changes still require updates.
