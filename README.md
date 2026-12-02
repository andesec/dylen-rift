# Dylen Rift

A locally running Desktop pentesting app that performs a full penetration test in front of the learner — and teaches the techniques as it works.

Dylen Rift is a **Desktop application**: an Electron + React frontend over a Python backend. `make dev` launches that Desktop app. `make cli` launches the legacy Textual terminal UI.

---

## What it is

Dylen Rift runs a real pentest against an **authorized** target and narrates every step, so the learner watches the methodology happen instead of reading about it afterward. The pentest comes first; teaching is how the learner participates in the run.

- **Plan-first, always.** Every run starts with a research plan, then a testing plan, presented before execution. Interactive plans can be approved or edited; auto plans are narrated.
- **Mentor channel `/coach`.** Ask "why did you do that?" mid-run without stopping it, or inject direction ("also check X") that is promoted into the plan.
- **Deterministic ScopeGate.** Scope decisions are fail-closed and live outside the model — no tool call runs against an out-of-scope target.
- **Evidence & coverage.** Findings link to concrete observations (`EvidenceRecord`); tested/clean/skipped/blocked coverage drives `/status`.
- **Frameworks.** OWASP WSTG (v5 dev + v4.2), OWASP Top 10/ASVS/API Top 10, and MITRE ATT&CK + ATLAS.
- **Skills.** Reusable pentest playbooks in the industry-standard Agent Skills format (`SKILL.md` + YAML frontmatter).
- **Provider choice.** OpenCode Go is primary; Zen, PydanticAI-native, and local models are secondary. Prefix caching is first-class and cache-hit rate surfaces in `/usage`. The user selects the model.
- **Docker-first runtime.** The app, a watchable browser, and Postgres run together via Compose.

The full design lives in [`agent/plan.md`](agent/plan.md).

---

## Requirements

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- [Docker](https://docs.docker.com/get-docker/) with Compose — on macOS, [OrbStack](https://orbstack.dev/) is the supported runtime
- [Make](https://www.gnu.org/software/make/)

---

## Setup

```bash
cp .env.example .env   # then set OPENCODE_API_KEY
make install
```

`.env` is gitignored; only `.env.example` is tracked. `.env` is loaded by `make dev` and mounted into the app container.

---

## Running

### Docker (Postgres + watchable browser + Juice Shop + app)

One command builds and starts everything (including the OWASP Juice Shop practice
target on <http://localhost:3000>) and attaches the app console:

```bash
make up
```

Juice Shop is on by default via the `juice-shop` Compose profile; disable it by
setting `COMPOSE_PROFILES=` (empty) in `.env`. Directly:
`docker compose up --build --attach app`.

Stop with `Ctrl-C`, or `make dev-stop` from another shell.

- **Watch the browser:** open <http://localhost:6080/vnc.html> (noVNC). Chromium exposes CDP on `9222` for the Playwright tool.
- **OrbStack (macOS, supported):** `make up` attaches the container console to your terminal. The primary UI is the Desktop app (`make dev`). OrbStack additionally exposes Juice Shop at <http://juice-shop.dylen-pt.orb.local> and noVNC at <http://browser.dylen-pt.orb.local>. Full guidance in [`HOWTO.md`](HOWTO.md).

### Desktop app

```bash
make install
docker compose up -d postgres   # database only
make dev
```

### Legacy terminal UI

```bash
make cli
```

### Debug (VS Code)

Use the provided `.vscode` launch configs:

- **Python: Local CLI** — debug the legacy Textual UI against the local `uv` environment.
- **Docker: attach (debugpy)** — builds `docker-compose.debug.yml`, waits for the debugger, then attaches on `5678`.
- **Docker: production (no debug)** — starts the Compose stack and opens noVNC.

---

## Live terminal and request rate

Approved commands run in an isolated terminal dock under Discuss and Activity;
hiding it never stops the job. Take control stages your input (text or a
secret reference), Return to agent gives input back — a separate confirmation
is always asked before anything is sent.

Every target request shares the engagement's rate (e.g. `1 request/second`),
shown in the header with a live queue and confirmed/reserved/uncertain budget
counts. The total budget (`max_auto_requests`, default 50) is configurable
per engagement in `engagement.yaml`. Tools that cannot be paced pause with a
native dialog: use the supported alternative, skip, or run once without the
rate cap where scope still allows it.

Limits worth knowing: the controlled browser does not relay WebSocket traffic
(connections close with recorded blocked coverage; ping/pong/close frames are
never counted), and target execution needs the native desktop app or CLI —
the Dockerized app container cannot own the host Docker socket.

---

## Skills

Skill packs follow the Agent Skills standard: a directory containing `SKILL.md` with YAML frontmatter, plus optional bundled resources (references, scripts, assets).

```markdown
---
name: sql-injection
description: Detect and confirm SQL injection in authorized web targets ...
license: MIT
metadata:
  framework: OWASP-WSTG
  refs: [WSTG-INPV-05]
---
```

- **Bundled packs:** `skills/`
- **User packs:** `~/.dylen-pt/skills/` (take precedence on name clash)
- **Progressive disclosure:** only name + description enter the prompt catalog; the body and resources are read on demand.

Skill content is guidance only — ScopeGate, permissions, and the destructive-action ceiling still gate every action a skill suggests.

---

## Commands

| Command | Purpose |
|---|---|
| `make install` | Sync dependencies (`uv sync --all-extras`) |
| `make dev` | Run the Desktop app locally |
| `make cli` | Run the legacy Textual terminal UI |
| `make run` | Install dependencies, then run the Desktop app |
| `make dev-stop` | Stop Compose services |
| `make fix` | Ruff fix + format + lint |
| `make lint` | `ruff check .` |
| `make format` / `make format-check` | Format / check formatting |
| `make typecheck` | `mypy .` |
| `make test` | `pytest` (skips when no tests are collected) |
| `make cl` / `make clean` | Clean logs / caches and build artifacts |
| `make up` | Build and run everything in Docker (Postgres + browser + app console) |
| `make docker-build` / `make docker-up` | Build the image / start browser + Postgres in the background |
| `make docker-run` / `make docker-shell` | Run the console app in Docker / shell into the image |
| `make security-sca` | Snyk SCA scan |
| `make security-sast` | Bandit + Semgrep SAST scans |
| `make gp` | Git add + commit + push (`m="message"`) |

---

## Environment variables

| Variable | Purpose |
|---|---|
| `OPENCODE_API_KEY` | OpenCode Go provider key (primary model provider) |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` / `POSTGRES_PORT` | Postgres credentials and port |
| `VNC_PORT` | noVNC port for the watchable browser (default `6080`) |
| `CDP_PORT` | DevTools Protocol port (default `9222`) |
| `CDP_HOST` | Browser host for the app (`browser` under Compose, `127.0.0.1` locally) |
| `HEADLESS` | Run the browser headless (default `false`) |
| `COMPOSE_PROFILES` | Compose profiles to start; defaults to `juice-shop`. Set empty to skip Juice Shop. |
| `JUICE_SHOP_PORT` | Host port for Juice Shop (default `3000`) |

Compose sets `DYLEN_PT_DATABASE_URL` on the app service to reach Postgres.

---

## Authorized use only

Dylen Rift is an offensive security tool. Only run it against systems you **own or have explicit written authorization to test**. ScopeGate is fail-closed and default-deny; do not weaken or bypass it. Prefer non-destructive, evidence-preserving testing, and never exfiltrate data beyond the minimum needed to evidence a finding.

---

## Status

Under active development. The plan, container stack, VS Code configs, Makefile, and the Agent Skills loader are in place; the provider layer, agent core, ScopeGate, storage, and tool layer are built out per the milestones in [`agent/plan.md`](agent/plan.md).
