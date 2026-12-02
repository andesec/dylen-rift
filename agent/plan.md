# Dylen Rift — Plan

> Repository/install follow-up (2026-11-17): user requested `andesec/dylen-rift`, the local `dylen-rift` folder and a self-contained macOS app with bundled Python backend. The [rebrand plan](../TODO/dylen-rift-rebrand.md#repository-rename-and-self-contained-installation) owns packaging, credentials outside the bundle and installation results. Docker/PostgreSQL remain external services.

> Branding decision (2026-11-17): **Dylen Rift** uses the standalone blue/cyan manta with its long internal lightning split. Implementation and verification boundaries: [rebrand plan](../TODO/dylen-rift-rebrand.md). Existing infrastructure names, storage paths and environment variables retain their established identifiers.

> Current Sol continuation (2026-11-15): use [the replacement completion prompt](../TODO/sol-completion-prompt.md), also embedded in section 12 of the feature specification. It follows the latest recorded conservative pacing decision, freezes the existing scope and requires a finite completion ledger. It does not authorize reduced scope, weaker safeguards or unapproved checks.

> Feature specification (2026-11-14, revision 2): [Live terminal and engagement rate control](../TODO/terminal-and-engagement-rate-control.html). Includes the 35-point review disposition, contracts, expected files, mockups and verification gates. [Section 11](../TODO/terminal-and-engagement-rate-control.html#handoff) contains the manual Sol/Terra ownership split.

> **Implementation checkpoint — 2026-11-14: `BLOCKED_AT_GATE`.** Sol implementation is present but not release-ready. A disposable Item 1 proof passed once (`1 passed in 18.74s`) before later production changes to trusted capability injection, explicit DNS, scoped TLS, durable budget leases and gateway orchestration. The changed path has not been rebuilt or reverified, so that earlier result is historical evidence only. Shell/script/explicit HTTP, PTY control, native decisions, exact rates, Electron security and the renderer controller are implemented in code. Controlled browser execution, managed TCP-connect checks, approved worker export, local-lab binding, self-signed fingerprint trust and current A1–A17 evidence remain incomplete. Concurrent Terra renderer work and its handoff are present in the checkout but have not received combined Sol verification. See [notes/13-terminal-runtime-handoff.md](notes/13-terminal-runtime-handoff.md).

> Incorporates review comments + research (`notes/07-comment-decisions.md`). Fact-checks: `notes/05-factcheck.md`, `notes/06-opencode-port.md`.

## Goal

A locally running **Desktop application** (Electron + React frontend over a Python backend) that **performs a full penetration test in front of the learner** and **teaches through guidance and discussion as it works** — with monetization as a deliberate ~month-3 checkpoint. `make dev` launches the Desktop app. `make cli` launches the legacy Textual terminal UI.

## Product priority (corrected)

1. **Pentesting** — the primary product. It must actually and thoroughly pentest.
2. **Teaching layer** — second. The way the learner participates in and learns from the run.
3. **Reporting / trust / evidence** — supporting layer that makes the first two credible and deliverable.

Everything below exists to serve that order.

## Key changes
- Teaching framing fixed (performs the pentest; teaches along the way).
- Priority reordered: pentesting first, teaching second, trust/reporting supporting.
- `/btw` → **mentor channel** (`/coach`): the teaching layer, not a side channel.
- **Plan-first in every mode:** research plan → testing plan → present to learner → execute.
- **Prefix caching** made first-class (Go requires `x-opencode-session`; cache reads 5–120× cheaper).
- **Frameworks:** WSTG **v5 (dev) + v4.2**, plus **MITRE ATT&CK** and **ATLAS**.
- **Storage:** database layer (Postgres) + filesystem for blobs.
- **Runtime:** runs in **Docker**.
- **HTTP:** Chrome-emulating client + **Playwright** browser tool.
- **Skills:** industry-standard **Agent Skills** (`SKILL.md` + YAML frontmatter), bundled + user drop-in, loaded on demand.
- **User chooses the model** — we inform, they decide.

## Locked decisions

| Decision | Choice |
|---|---|
| Stack | Python 3.12+, `uv`, **PydanticAI**, **Electron + React** (primary UI), Rich + Textual (legacy TUI), **SQLAlchemy async + Postgres**, **Playwright** |
| Runtime | **Docker-first** (dev + use); no per-OS installers early |
| Autonomy | `interactive` (default) + `auto`; both **plan-first** |
| Permissions | `ask` / `auto` / `configured` rules engine, separate from autonomy |
| Scope | Deterministic, fail-closed **ScopeGate outside the model** |
| Providers | **OpenCode Go primary**; Zen + PydanticAI-native + local secondary; **prefix caching**; **user selects model** |
| Frameworks | OWASP WSTG (v5 dev + v4.2) + OWASP Top 10/ASVS; **MITRE ATT&CK** (STIX) + **ATLAS**; PTES as scaffold |
| Teaching | **Mentor channel `/coach`** (Q&A + directive injection) + `/explain` + `/learn` |
| Planning | Research plan → testing plan → present → execute, always |
| Storage | DB for queryable state; filesystem (content-addressed) for artifacts |
| HTTP | Chrome-emulating client; Playwright for JS/UI; stealth opt-in + scoped |
| Skills | **Agent Skills** (`SKILL.md` + YAML frontmatter); bundled under `skills/`, user packs under `~/.dylen-pt/skills/`; progressive disclosure |

---

## Architecture

```
┌──────────────────────────────────────────────────────┐
│ Desktop (Electron + React) · Textual TUI (legacy)    │
├──────────────────────────────────────────────────────┤
│ Event bus (typed events → console · transcript · DB) │
├──────────────────────────────────────────────────────┤
│ Agent core (PydanticAI)                              │
│  · plan-first controller (research→testing plan)     │
│  · mode controller (interactive / auto)              │
│  · mission state + compaction + prefix cache         │
│  · mentor channel /coach (Q&A + steering)            │
├──────────────┬─────────────────┬─────────────────────┤
│ Tool layer   │ ScopeGate +     │ Frameworks engine    │
│ shell        │ Permission eng. │ WSTG · ATT&CK ·      │
│ http(Chrome) │ ask/auto/config │ ATLAS · OWASP        │
│ browser(UI)  │                 │ + Skills · Teaching  │
├──────────────┴─────────────────┴─────────────────────┤
│ Evidence & Coverage (metadata in DB, blobs on disk)  │
├──────────────────────────────────────────────────────┤
│ Storage: Postgres + content-addressed files + audit    │
├──────────────────────────────────────────────────────┤
│ Provider layer (Go primary + Zen/native/local)       │
│  · per-family routing · thinking registry            │
│  · prefix caching · x-opencode-session · user picks   │
└──────────────────────────────────────────────────────┘
        All of the above runs inside Docker.
```

---

## 1. Provider layer (Go-first, cache-first)

**Primary: OpenCode Go** — $10/mo, API base `https://opencode.ai/zen/go/v1`, auth `OPENCODE_API_KEY`.

- **Route by wire shape:** OpenAI-compatible `/chat/completions` (`OpenAIChatModel`), Responses `/responses` (`OpenAIResponsesModel`), Anthropic `/messages` (`AnthropicModel` against `https://opencode.ai/zen/go`). Exact model sets + thinking registry in `notes/06-opencode-port.md`.
- **Prefix caching is a first-class requirement** (comment 6):
  - Stable, cache-friendly system-prompt prefix (methodology + scope rarely change).
  - Per-session `prompt_cache_key`; `prompt_cache_retention: "24h"`; explicit `cache_control` / `CachePoint` breakpoints so earlier turns stay cached as the run grows.
  - Send the **required `x-opencode-session`** header (same-session provider routing = cache affinity).
  - Surface **cache-hit rate** and cost in `/usage`.
- **Model selection is the user's** (comment 5): show each model's retention/training/cost/capability; the user picks. Default suggestion only, never enforced.
- Headers (decided): own `User-Agent: dylen-pt/<version>` + `x-opencode-session`; no native-CLI impersonation.
- Force streaming on long requests (Cloudflare 524) as a config flag.
- Secondary: OpenCode Zen, PydanticAI-native (OpenAI/Anthropic/Google/OpenRouter), local (Ollama/vLLM) for no-egress.

## 2. Agent core — plan-first + mentor channel

- **Plan-first, always** (comment 7): regardless of mode, each pentest starts with a **research plan** then a **testing plan**, described to the learner, then executed. This is a primary teaching moment.
  - Interactive: plans are presented for approval/edit before execution.
  - Auto: plans are narrated, then executed within permissions/budgets.
- **Modes:** `interactive` (approve/edit/reject/take over each step) and `auto` (bounded loop, kill switch). Both plan-first.
- **Mentor channel `/coach`** (comment 4 — renamed from `/btw`): the teaching layer. The learner can, at any time, ask "why did you do that?" and receive an explanation **without stopping the run**, or inject direction ("also check X") which is **promoted into the plan** as guidance. This is central, not a side channel.
- **Context management:** raw output → disk; compact mission state is working memory; compact near the model's context-window threshold; restart-with-context. Queryable state lives in the DB.

## 3. Tool layer

- `shell` — workhorse: any command, timeout, output cap, tee to log.
- `http_request` — **Chrome-emulating client** (comment 9): full realistic header set, UA, `sec-ch-ua*`, `sec-fetch-*`, `Accept-Language`, cookie jar, HTTP/2, redirects; full request/response capture → evidence; scope-checked. Goal: not look like a bot/agent.
- `browser` — **Playwright** for JS/UI-heavy flows: navigate, fill, click, screenshot, capture network; feeds evidence. Stealth hardening (`patchright`/`camoufox`) is **opt-in and ScopeGate-controlled**.
- `nmap` — wrapper + XML parse (structured evidence).
- `record_finding(title, severity, evidence_refs, refs{owasp,wstg,attack,atlas}, remediation)`.
- `read_file` / `write_file`; `teach(concept, explanation, refs)`.
- Native breadth (ffuf/nuclei/sqlmap) via `shell` until M5.
- Decorator-based registration.

## 4. ScopeGate + permission engine

- **ScopeGate** (deterministic, fail-closed, outside the model): target resolution (DNS→IP), scope match (domains/CIDRs/URLs), method/port allowlist, rate limit, destructive-action ceiling, identity; **default deny**; audit every decision. Applies to shell, HTTP, and browser.
- **Permission engine (UX):** `ask` / `auto` / `configured` rules; "always allow" persists a rule.
- Browser/stealth and destructive actions are always gated regardless of permission preset.

## 5. Evidence & coverage

- **EvidenceRecord:** links a finding to the concrete observation(s) — tool call id, request/response or command + output hash, identity/role/session, timestamps, state change; separate from model narrative; replayable bundle.
- **CoverageRecord:** target, phase, framework refs (WSTG scenario + ATT&CK technique), status (`tested_finding` / `tested_clean` / `skipped` / `blocked` / `error`), reason, evidence ref, timestamp.
- Coverage map drives `/status` (tested vs. untested vs. blocked) — attacks the false-negative problem and shows the learner their gaps.

## 6. Storage & runtime

- **Database (Postgres via SQLAlchemy async):** sessions, plans, findings, coverage, evidence metadata, audit events, permission decisions, model usage/cost, cache stats, mentor Q&A.
- **Filesystem (content-addressed sha256):** raw HTTP captures, tool stdout/stderr, screenshots, payloads, wordlists, replay bundles. DB stores hashes/paths.
- **Docker-first:** `docker-compose` runs three services — `app` (Python backend, security tooling, and the legacy console), `browser` (watchable Chromium exposing noVNC + CDP for Playwright), and `postgres`; sessions and blobs on mounted volumes. The primary operator surface is the Desktop app (`make dev`); `make cli` starts the legacy Textual UI. VS Code debug/run configs target the compose stack. No per-OS installer work early.

## 7. Methodology & frameworks

- **OWASP:** WSTG **v5 dev + v4.2 stable** (versioned IDs), OWASP Top 10, ASVS, API Security Top 10. Consume published **checklists** and **`llms.txt`** for machine-readable coverage.
- **MITRE ATT&CK v19.2** via **STIX/TAXII** for technique mapping (`T####`).
- **MITRE ATLAS** for AI/LLM surfaces (prompt injection, model abuse).
- PTES phases as conceptual scaffold only.
- Phase engine: recon → enum/content discovery → vuln analysis → exploitation → post-exploitation → reporting, each mapped to the frameworks above; coverage feeds `/status`.

## 8. Teaching

- **Mentor channel `/coach`** (core): ask-why without halting; inject direction that becomes plan guidance.
- Inline `teach` cards + why-narration during execution.
- `/explain last` — re-explain the previous action.
- `/learn <topic>` — guided lesson tied to the live target (later phase).
- Plans themselves are teaching artifacts.

## 9. Sessions & reporting

- `~/.dylen-pt/sessions/<id>/`: DB + `state.md`, `transcript.jsonl`, `coverage.json`, `logs/`, `evidence/` (blobs), `findings.json`, `report.md`. Resume anytime.
- `/report` → report from findings + coverage (executive + technical + coverage appendix; Markdown now, DOCX/PDF later).

## 10. Skills

- **Agent Skills standard** (Anthropic-compatible): each pack is a directory with a `SKILL.md` carrying YAML frontmatter (`name`, `description`, optional `license`, `allowed-tools`, `metadata`) plus optional bundled resources (references, scripts, assets).
- **Locations:** bundled packs ship under `skills/`; user packs drop into `~/.dylen-pt/skills/`. User packs take precedence on name clash.
- **Progressive disclosure:** only name + description enter the prompt catalog; the full body is read when the agent selects a skill, and bundled resources are read on demand.
- **Use:** skills carry pentest methodology/technique playbooks and framework mappings, complementing the phase engine rather than replacing it.
- **Safety:** skill content is guidance only; ScopeGate, permissions, and destructive-action limits still apply to every action a skill suggests.

---

## Build phases

| Phase | Deliverable | Verified by |
|---|---|---|
| **M0 — Skeleton + runtime** | uv project; **Dockerfile/compose**; config; Go provider routed per family with **thinking registry + prefix caching + required `x-opencode-session`**; local model; REPL streaming; `/model` (user picks), `/usage` (incl. cache hits), `/help`; smoke test | Chat round-trips on Go + local; cache hits observed; session header sent |
| **M1 — Plan-first agent + scope + storage** | PydanticAI agent; **research→testing plan flow**; `shell`; ScopeGate; permissions; consent gate; audit; **Postgres layer + evidence/coverage records** | Juice Shop login-bypass SQLi in interactive mode; plans shown before execution; every command gated/logged; `/status` works |
| **M2 — Frameworks + HTTP + browser** | WSTG v5/4.2 + ATT&CK/ATLAS engine; Chrome-emulating `http_request`; **Playwright** browser tool; `nmap`; `record_finding`; **Agent Skills loader + bundled packs**; session resume | Product-search UNION SQLi unaided; a JS/UI flow exercised via browser; findings carry OWASP+ATT&CK refs; a user skill pack is discovered and loaded |
| **M3 — Auto + mentor + report** | Auto mode (budgets, compaction, kill switch); **mentor channel `/coach`**; `/report`; findings library; teaching cards | Unattended Juice Shop run → report with coverage appendix; learner asks "why" mid-run and steers it without stopping |
| **M4 — Team/report/coverage surface** | FastAPI event server + web UI: replay, dashboards, report rendering, client portal basics | Same session viewable in terminal + browser |
| **M5 — Beyond web + hardening** | API phase (OpenAPI-aware), network/host phase, native parsers, **browser stealth hardening**, isolation | Network scenario on Metasploitable/vulnverse |

## Verification & testing

- Automated scenario checks on Juice Shop (v20.x) + DVWA: expected coverage + findings.
- Manual dogfooding on HTB/THM (builds pentest intuition — the moat).
- Provider smoke matrix: Go + local; assert `x-opencode-session` + cache instrumentation.

## Risks / mitigations

- **Bot detection / fingerprinting** → Chrome-emulating client; Playwright; stealth opt-in behind ScopeGate; verify against WAF-protected test targets.
- **Cache misses = cost blowups** → cache-first prefix design, per-session keys, 24h retention, `/usage` visibility.
- **Endpoint/model drift** → validate against live Go catalog; user selects from live list.
- **Scope escapes via shell/browser** → ScopeGate + ask-default + audit; destructive and stealth actions always gated.
- **Framework staleness** (WSTG v5 in dev) → pin versions, support v4.2 fallback, consume checklists.
- **Legal/reputational** (prompt injection via target, authorization, data handling, reproducibility) → deterministic scope, consent/authorization gate, no cross-engagement learning, honest coverage, non-destructive bias; Docker isolation.
- **Docker image size / tool packaging** → start thin (shell + nmap + browser), grow deliberately.
- **Model refusals** → authorized-testing framing + scope proof; provider pluggability is the escape hatch.

---

## Month-3 monetization checkpoint (deferred)

Decide from real use: which outputs matter (report? coverage? evidence replay? local privacy?), whether solo testers / small firms would pay, and the open-core shape (free local CLI → paid team/report/coverage surface). Do **not** build pricing tiers or client portals before then.

---

## First implementation slice (M0)

`pyproject.toml` (uv) → `Dockerfile` + `docker-compose.yml` (app + watchable browser + Postgres) → `config.py` → `providers/` (Go routing + thinking registry + **prefix caching + `x-opencode-session`**) + a local model → Postgres bootstrap → `repl.py` (prompt_toolkit + Rich, streaming) → `/model`, `/usage`, `/help` → smoke test. Then M1 on top.
