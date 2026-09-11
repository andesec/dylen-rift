# dylen-pt — HOWTO

A local, console-based pentesting suite. It is a terminal app (like Claude Code
or Gemini CLI) built with Textual + Rich — the console is the interface, not a
browser page. It shows a research plan and a testing plan, you approve or edit
them, then it tests the target in front of you under a deterministic scope gate.
M1 covers shell actions, scope, permissions, evidence, coverage, and an audit
trail.

## The interface

```
 Dylen Pentesting Tool  v0.1.0                     ← title bar (product · version)
 ┌───────────────────────────────────────────────┐
 │ transcript: plans, agent narration, evidence  │  ← scrollback (Rich tables/panels)
 └───────────────────────────────────────────────┘
 ⠹ planning research…                               ← spinner while the agent works
 ┌───────────────────────────────────────────────┐
 │ type a message, or / for commands             │  ← composer (grows with content)
 └───────────────────────────────────────────────┘
 deepseek-v4.1-flash · research · ask · cov 3 tested   ← dim status footer
```

Approvals and onboarding choices appear as a centred dialog. Use arrow keys or
number keys `1`–`n`, Enter to confirm, Esc to cancel. The composer is multi-line:
**Enter** submits, **Shift/Alt+Enter** or **Ctrl+J** inserts a newline, and
**Ctrl+V** pastes from the clipboard (terminal paste works too). It grows up to
ten lines, then scrolls. Type `/` to see command hints; slash commands work at
every prompt, including onboarding and authorization.

## 1. Configure

Create `.env` from the example and set the two secrets:

```bash
cp .env.example .env
```

| Variable | Meaning |
|---|---|
| `OPENCODE_API_KEY` | OpenCode Go provider key (required to plan/test). |
| `DYLEN_PT_DATABASE_URL` | Postgres URL. Default: `postgresql+asyncpg://dylen:dylen_password@localhost:5432/dylen-pt`. |

Optional `~/.dylen-pt/config.toml` (non-secrets only; see `config.example.toml`):

```toml
[model]
default = "deepseek-v4.1-flash"
thinking_level = "medium"   # minimal | low | medium | high | xhigh

[cache]
retention = "24h"

[logging]
level = "INFO"
```

Permission rules are **not** in TOML; they live in Postgres per engagement.

## 2. Start everything

One command builds and starts Postgres, the watchable browser, OWASP Juice Shop
(the practice target), and the app; the console attaches to your terminal.
Postgres is migrated automatically on boot.

```bash
make up
```

Juice Shop is enabled by default through the `juice-shop` Compose profile
(`COMPOSE_PROFILES=juice-shop` in `.env`). Without the Makefile:

```bash
docker compose up --build --attach app
```

**Disable Juice Shop:** set `COMPOSE_PROFILES=` (empty) in `.env`.

### Changing host ports

Only host ports are configurable; service-to-service addresses are fixed on the
Compose network (`postgres:5432`, `juice-shop:3000`, `browser:9222`). If a host
port is taken, change it in `.env` and re-run `make up` — Compose recreates only
the affected container, and the app keeps using the internal names:

| Variable | Host port for |
|---|---|
| `POSTGRES_PORT` | Postgres 5432 |
| `VNC_PORT` | noVNC 6080 |
| `CDP_PORT` | Browser CDP 9222 |
| `JUICE_SHOP_PORT` | Juice Shop 3000 |

The app never uses host ports, so saved scopes such as `http://juice-shop:3000`
keep working across changes. Changing `POSTGRES_USER` / `POSTGRES_PASSWORD` /
`POSTGRES_DB` after the first run is different: Postgres only applies those when
initializing an empty data directory, so they require removing the `pt-pg-data`
volume first.

Stop with `Ctrl-C`, or `make dev-stop` from another shell.

### Local (without Docker), optional

Requires Python 3.12+, `uv`, and a Postgres (you can use just the compose one):

```bash
make install
docker compose up -d postgres
make dev
```

## 3. OrbStack (macOS) — supported runtime

OrbStack is a drop-in Docker + Compose runtime; everything above works unchanged.
Start it and confirm the CLI is pointed at it:

```bash
orb start
docker context show        # should print "orbstack"
docker compose version
```

If `docker context show` prints something else (e.g. `desktop-linux`), switch:
`docker context use orbstack`.

### How you actually run dylen-pt

dylen-pt is a native console app — there is **no web UI for it**. `make up` starts
Postgres, the browser, and Juice Shop, then attaches the app container's
stdin/stdout to the terminal you ran it from. The REPL prompt and all output
appear in that terminal, and your keystrokes go into the container. That is the
whole interface.

Docker is not a reduced experience: the same console UI (colors, tables, prompts)
renders in the attached terminal, exactly as it does when running locally. If you
start detached (`docker compose up -d`) you are only streaming logs and cannot
interact — attach to get the UI back.

If you started it detached (`docker compose up -d`), attach to the console later:

```bash
docker attach dylen-pt-app     # detach again with Ctrl-p Ctrl-q
```

Or open a shell inside the running container (not the REPL):

```bash
docker compose exec app sh     # Compose allocates a TTY by default
orb debug dylen-pt-app         # OrbStack's richer debug shell
```

### Accessing the web services

OrbStack gives every container a zero-config domain (no port numbers needed):

| Service | URL |
|---|---|
| Juice Shop | <http://juice-shop.dylen-pt.orb.local> (also <http://localhost:3000>) |
| Watchable browser (noVNC) | <http://browser.dylen-pt.orb.local> (also <http://localhost:6080/vnc.html>) |
| OrbStack dashboard | <http://orb.local> |

The app console has no domain because it is not a web service.

### Scope URLs under OrbStack

- **App in Docker** (`make up`): scope `url: http://juice-shop:3000` (the Compose
  service name).
- **App locally** (`make dev`): scope `url: http://localhost:<JUICE_SHOP_PORT>`
  (default 3000; your `.env` may differ) or `url: http://juice-shop.dylen-pt.orb.local`.

OrbStack also supports host networking (`network_mode: host`) natively if you
ever need it, and persists volumes under its own store (visible in the app).

## 4. First run

Startup connects Postgres and applies migrations. Then:

1. **Onboarding (chat).** The concierge agent talks you through it: tell it the
   engagement name, who authorized it, the targets, any exclusions, and an
   optional rate limit. It shows its running understanding as it goes and asks you
   to confirm when the scope is complete. You can paste a scope-file path (`.json`,
   `.yaml`, `.csv`) at any point to import one instead. Without an
   `OPENCODE_API_KEY` it falls back to step-by-step prompts.
2. **Authorization.** The scope is shown. Type exactly
   `I am authorized to test these targets` to continue. Nothing is persisted
   before this.
3. **Research plan.** The agent proposes concrete recon steps and shows them. The
   dialog offers Approve / Edit / Reject / Quit. Edit opens `$EDITOR` on the plan
   YAML and re-validates on save. The first step checks reachability; if it fails,
   the run stops before any test plan is built.
4. **Test plan.** Generated from the research results. Same approve/edit/reject flow.
5. **Testing.** Each step runs through: destructive ceiling -> ScopeGate ->
   permission engine -> execute. Evidence and coverage are recorded automatically.
   The executor may propose extra steps (you approve each) and records findings.
6. **`/status`.** Coverage (tested/clean/skipped/blocked/error), scope, action and
   denial counts, and the current phase.

## Scope file format

The canonical scope is YAML (it also carries authorization, criticality, and the
hard-deny list). A complete worked example is in
[`examples/scope/scope.example.yaml`](examples/scope/scope.example.yaml);
a minimal one (`~/.dylen-pt/scopes/<engagement>.yaml`):

```yaml
name: juice-shop-local
operator: nd
default_criticality: medium
rate_limit_rps: 5
targets:
  - kind: url
    value: http://localhost:3000
    criticality: high
    note: local Juice Shop
excluded:
  - kind: domain
    value: admin.example.com
hard_deny: []          # extra never-test patterns; builtin ones always apply
```

Top-level fields: `name` and `operator` are required; `default_criticality`
(default `medium`), `rate_limit_rps`, `targets`, `excluded`, and `hard_deny` are
optional. Each target has `kind` and `value` plus optional `criticality` and
`note`.

`kind` is one of `domain`, `wildcard`, `cidr`, `ip`, `url`. `wildcard` values use
`*.example.com`. `url` matching compares scheme + host + port (origin). Anything
not matched is denied. `excluded` wins over `targets`; `hard_deny` (each entry
`{kind, pattern, source, note}`) is never tested, and builtins always cover cloud
metadata (e.g. `169.254.169.254`, `metadata.google.internal`).

### Importing the two common formats

The onboarding file prompt accepts `.yaml`, `.json`, `.yml`, and `.csv`, and
auto-detects the two formats most people already have:

- **HackerOne structured scope** — API JSON (the `data[].attributes` shape) or the
  program-page CSV export. Asset types `URL`, `WILDCARD`, `DOMAIN`, `CIDR`, and
  `IP_ADDRESS` are imported; `eligible_for_submission: false` becomes an
  exclusion; non-network assets (apps, source, hardware) are reported as skipped.
  See [`examples/scope/scope.hackerone.example.json`](examples/scope/scope.hackerone.example.json).
- **Burp Suite scope JSON** — the `target.scope` settings file (Settings →
  Project → Scope → Load settings). Plain host/wildcard/IP/CIDR rules are
  imported; a protocol-specific rule becomes the matching URL origin; `exclude`
  rules become exclusions. Path-restricted rules are listed as skipped rather
  than silently widened. See
  [`examples/scope/scope.burp.example.json`](examples/scope/scope.burp.example.json).

Skipped entries are printed after load; they are simply not authorized.

## Commands

| Command | Purpose |
|---|---|
| `/status` | Coverage, scope, action/denial counts, current phase. |
| `/scope` | Show the authorized targets. |
| `/permissions [ask\|auto\|configured]` | Show/set the permission preset. `ask` prompts per action. |
| `/model [id]` | List models or switch (persisted to `config.toml`). |
| `/usage` | Tokens and cache-hit ratio this run. |
| `/calls [n]` | Recent LLM calls from the audit log (default 20). |
| `/help` | Help. |
| `/exit` | Exit (Ctrl-D). |

### LLM call audit

Every model request is recorded in the `llm_call_audit` table: agent, purpose,
provider, model, request/response payloads, status, error, token counts
(input/output/thinking/cache), duration, and timestamps. Rows are written
`pending` before the request and finalized after it; bodies are redacted before
storage. `/calls` shows the latest rows for the session. Audit writes fail open —
a database hiccup is logged, never allowed to interrupt the run. The aggregate
`usage_records` table (`/usage`) is unchanged.

## Try it against OWASP Juice Shop

Juice Shop is part of the Compose stack and starts by default on the host at
<http://localhost:3000>. The scope URL differs by where the app runs:

- **App in Docker** (`make up`): scope `url: http://juice-shop:3000` — that is the
  service name on the Compose network.
- **App locally** (`make dev`): scope `url: http://localhost:<JUICE_SHOP_PORT>`
  (default 3000).

Approve the plans and let the test plan exercise `POST /rest/user/login` for the
login-bypass SQL injection.

If you disabled Juice Shop and want it back, set `COMPOSE_PROFILES=juice-shop` in
`.env`, or run it standalone:

```bash
docker run --rm -p 3000:3000 bkimminich/juice-shop
```

## Where things live

```
~/.dylen-pt/
  config.toml            # non-secret settings
  scopes/                # saved scope files
  sessions/<ses_...>/
    evidence/<sha256>    # raw stdout/stderr blobs
    logs/dylen-pt.log    # rotating logs
    transcript.jsonl     # ordered replay events
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Bind for 0.0.0.0:PORT failed: port is already allocated` | Another app owns that host port (common for 3000/5432/6080). Set `JUICE_SHOP_PORT`, `POSTGRES_PORT`, and/or `VNC_PORT` in `.env` to free ports, then `make up` again. The app itself always reaches Postgres as `postgres:5432` and Juice Shop as `juice-shop:3000` on the Compose network, so only host access changes. |
| `Cannot reach PostgreSQL at ...` | Start Postgres (`make up` or `docker compose up -d postgres`) or fix `DYLEN_PT_DATABASE_URL`. |
| `Model provider is not configured` | Set `OPENCODE_API_KEY` in `.env`. |
| An action was denied | The reason is shown inline and logged; out-of-scope commands never run. |
| Editor didn't open during plan edit | Set `$EDITOR` (or `$VISUAL`); defaults to `vi`. The TUI suspends while the editor runs and resumes after. |
| The TUI is garbled / no colour | Run it in a modern interactive terminal (Terminal.app, iTerm2, VS Code integrated). A log pane or piped output is not a TTY and cannot drive the UI. |
| Buttons/choices won't respond | Use arrows + Enter, or press the number next to the option; `Esc` cancels. `ctrl+c` quits. |
