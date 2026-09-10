# 07 — Review comments: decisions & research

Responses to the 10 review comments on the plan, with research backing.

## Comment-by-comment

| # | Comment | Decision |
|---|---|---|
| 1 | "It doesn't teach by building it" | Corrected. It teaches by **performing the full pentest in front of the learner**, with guidance/discussion throughout. |
| 2 | Pentesting is the primary product | Corrected priority: **1) pentesting, 2) teaching layer, 3) reporting/trust/evidence**. The trust layer supports the first two, it is not "the product." |
| 3 | Support OWASP + MITRE ATT&CK + ATLAS | Added. WSTG/OWASP + ATT&CK + ATLAS, machine-readable via STIX. PTES demoted to scaffold. |
| 4 | `/btw` is actually the teaching layer | Redesigned as the **mentor channel (`/coach`)**: mid-run Q&A that does not halt the loop, plus directive injection ("also try X") promoted into the plan. |
| 5 | User decides the model | Changed. We **inform** (retention, training, cost, capability) and let the **user choose**. No prescription. |
| 6 | Prefix caching is critical | Added as a first-class requirement (see below). |
| 7 | Every pentest starts with research plan → testing plan | Added. **Plan-first in all modes**, presented to the learner, then executed. |
| 8 | Database layer + Docker | Added. SQLite (default) for queryable state; filesystem for blobs; **runs in Docker**. |
| 9 | Chrome-like HTTP + Playwright | Added. Browser-emulating HTTP client + Playwright browser tool. Research below. |
| 10 | WSTG 4.2 is 6 years old | Use **WSTG v5 (dev)** + v4.2 stable, versioned IDs. Research below. |

## Research findings

### WSTG v5 (comment 10)
- Stable = **v4.2 (Dec 2020)**. **v5.0 in development**, milestone ~**68% complete**, 2026 target. Dev content live at `wstg.owasp.org/latest`.
- v5 adds: **AI/ML app security** (prompt injection, model output manipulation, LLM API abuse), **WebSocket** testing, **modern auth** (OAuth2/PKCE, FIDO2/WebAuthn, passkeys), **serverless/cloud-native**, expanded **GraphQL**, **supply chain**.
- IDs are versioned (`WSTG-v42-INFO-02`) and **change between versions** — store the version.
- The repo now **publishes checklists** (`checklists/`, latest 2026-08-10) and an **`llms.txt`** (W3C standard). → consume checklists/`llms.txt` for machine-readable coverage instead of hardcoding.
- **Decision:** support v5 dev content with v4.2 as stable fallback; always record scenario ID + version.

### Browser automation in modern pentest tools (comment 9)
- **Yes, it is standard.** XBOW uses a steerable headless browser; Shannon ("built-in browser to execute real exploits"); PentAGI ("HTTP proxy, browser automation, terminal"); Pentest Copilot; plus AI-native browser frameworks `browser-use` (wraps Playwright) and `Stagehand` (Playwright + AI).
- **Stealth matters:** baseline Playwright/Puppeteer is detectable. Stealth options: `patchright` (stealth Playwright fork), `camoufox` (Firefox fork, C-level fingerprint spoofing), or managed stealth (Hyperbrowser/Anchor/Solari).
- **Decision:** `http_request` emulates Chrome (real header set, UA, sec-ch-ua, sec-fetch, Accept-Language, cookies, HTTP/2); add a **Playwright** browser tool for JS/UI flows. Keep stealth hardening (patchright/camoufox) as a **scoped, opt-in** feature — it is dual-use and belongs behind ScopeGate.

### Prefix caching (comment 6)
- Go **auto-caches the prefix, but only ~5 min TTL, no per-session key, no explicit breakpoints**. Cache reads are **5–120× cheaper** than input.
- Community tooling fixes this with three knobs: **`prompt_cache_key`** (per-session), **`prompt_cache_retention: "24h"`**, and **`cache_control` breakpoints** (Anthropic-style) so earlier turns stay cached as the conversation grows.
- **`x-opencode-session` is required** by Go (notice ~2026-09-03; missing requests may error) and is the same-session routing key that makes caching work.
- PydanticAI supports this: `CachePoint`, `openai_prompt_cache_key`, `openai_prompt_cache_options`; for Go's OpenAI-compatible endpoint pass `prompt_cache_key` / `prompt_cache_retention` via `extra_body`.
- **Decision:** cache-first design — stable system-prompt prefix, per-session cache key, 24h retention, explicit breakpoints, and surface cache-hit rate in `/usage`.

### Frameworks machine-readable (comment 3)
- **MITRE ATT&CK v19.2** (Aug 2026). Official **STIX 2.1** collections, **TAXII 2.1** server, ATT&CK Data Model, Navigator layers. Enterprise: 14 tactics / 193 techniques. Use technique IDs (e.g. `T1190`).
- **MITRE ATLAS** (AI/LLM adversary tactics, v5.4.0) for AI-surface findings.
- WSTG exposes checklists + `llms.txt`.
- **Decision:** findings/coverage carry OWASP/WSTG refs **and** ATT&CK technique IDs, plus ATLAS where the target is AI/LLM.

### DB vs disk + Docker (comment 8)
- **DB (SQLite default, Postgres optional):** sessions, plans, findings, coverage records, evidence *metadata* (hash/path), audit events, permission decisions, model usage/cost, cache stats, mentor Q&A.
- **Filesystem (content-addressed by sha256):** raw HTTP captures, tool stdout/stderr, screenshots, payloads, wordlists, replay bundles. DB stores pointers/hashes.
- **Docker:** the whole app + tooling runs in a container (mounted volumes for DB + sessions). No per-OS installers early.
