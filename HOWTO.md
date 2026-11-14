# dylen-pt — HOWTO

A terminal pentest suite. It chats you through scope, shows a research plan and a
testing plan, you approve them, and it tests the target in front of you under a
scope gate. Runs in Docker or locally.

## Run it

```bash
cp .env.example .env      # set OPENCODE_API_KEY
make up                   # builds + starts Postgres, browser, Juice Shop, app
```

The console attaches to your terminal. Stop with `Ctrl-C` or `make dev-stop`.

No Docker: `make install && docker compose up -d postgres && make dev`.

- Host ports: set `POSTGRES_PORT`, `JUICE_SHOP_PORT`, `VNC_PORT`, `CDP_PORT` in `.env`.
- macOS: OrbStack is supported — `orb start`, then `docker context use orbstack`.
- There is no web UI for the app; the terminal is the interface.

## What you see

```
 Dylen Pentesting Tool  v0.1.0
 ▼ Thinking            ← dim, streams live, click caret to collapse
 assistant reply       ← Markdown, scrollable transcript
 ───────────────────────────────────────────
 > type a message, or / for commands
 model · phase · permissions · coverage · usage
```

- **Enter** send · **Shift/Alt+Enter** or **Ctrl+J** newline · **Up/Down** recall history · **Ctrl+V** paste · **PageUp/PageDown** scroll · **Ctrl+C** quit · type **/** for commands.
- Choices (plans, approvals, scope) show inline as a numbered list: type the number or the word. Empty Enter = default.

## First run

1. **Scope chat** — tell it the target, operator, exclusions, rate limit. Or paste a scope-file path to import one.
2. **Authorize** — type exactly `I am authorized to test these targets`. Nothing is saved before this.
3. **Research plan** — approve / edit / reject. Step 1 checks the target is reachable.
4. **Test plan** — generated from research; approve / edit / reject.
5. **Testing** — each action goes through scope + permissions, then runs. Evidence, coverage, and findings are recorded.
6. **`/status`** — see coverage (tested/clean/skipped/blocked/error) any time.

## Commands

| Command | What it does |
|---|---|
| `/status` | Coverage, scope, counts, phase |
| `/scope` | Show authorized targets |
| `/permissions [ask\|auto\|configured]` | Show/set the permission preset |
| `/model [id]` | Switch model |
| `/thinking [level]` | Set thinking level |
| `/usage` | Tokens and cache-hit ratio |
| `/calls [n]` | Recent LLM calls (audit) |
| `/sessions [n]` | List past sessions |
| `/resume <#\|id>` | Resume a session and offer to continue its run |
| `/help` | Help |
| `/exit` | Exit |

## Resume after restart

A session is saved as soon as you type your first message.

```bash
/resume          # opens a scrollable picker
/resume ses_abc… # resume a specific session by id
/sessions        # plain text list
```

Picking one loads the engagement, scope, permissions, model, usage, and plan
progress, then offers to continue unfinished work. Nothing runs without your yes.

## Scope file

Saved under `~/.dylen-pt/scopes/`. Minimal example:

```yaml
name: juice-shop-local
operator: nd
targets:
  - {kind: url, value: http://localhost:3000}
excluded:
  - {kind: domain, value: admin.example.com}
```

`kind` is `domain` | `wildcard` | `cidr` | `ip` | `url`. Everything not listed is
denied. More examples in [`examples/scope/`](examples/scope/). Onboarding also
imports HackerOne JSON/CSV and Burp scope JSON.

## Where things live

```
~/.dylen-pt/
  config.toml          # non-secret settings
  sessions/<ses_...>/  # evidence blobs, logs, transcript
```

## Troubleshooting

| Problem | Fix |
|---|---|
| PostgreSQL could not be reached or prepared | If using Dylen's Docker setup, start Docker or OrbStack and run `docker compose up -d postgres` from the project folder. Otherwise, check the database and `DYLEN_PT_DATABASE_URL`. Restart Dylen after changing environment variables. |
| `Model provider is not configured` | Set `OPENCODE_API_KEY` in `.env`. |
| `port is already allocated` | Change `POSTGRES_PORT` / `JUICE_SHOP_PORT` / `VNC_PORT` in `.env`, then `make up`. |
| Editor didn't open | Set `$EDITOR` (defaults to `vi`). |
| TUI garbled / no colour | Use a real interactive terminal (not piped or a log pane). |
| Action denied | Reason is shown inline; out-of-scope commands never run. |
