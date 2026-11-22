# Dylen Rift — HOWTO

A terminal pentest suite. It chats you through scope, shows a research plan and a
testing plan, you approve them, and it tests the target in front of you under a
scope gate. Runs in Docker or locally.

## macOS app (Apple Silicon)

The self-contained **Dylen Rift.app** includes Python, the backend, production
dependencies, migrations and bundled skills. It runs independently of the source
checkout. Docker/OrbStack and PostgreSQL remain required external services.

Build with `npm --prefix desktop run pack:mac`. Install the resulting
`desktop/dist/mac-arm64/Dylen Rift.app` in `~/Applications`.

The installed app reads private environment values from `~/.dylen-pt/.env`.
Keep that file readable only by your user (`chmod 600 ~/.dylen-pt/.env`). Existing
process and project environment values take precedence. Credentials are never
included in the app bundle. Sessions, database/container names and the existing
`~/.dylen-pt` configuration paths remain unchanged.

Source: [andesec/dylen-rift](https://github.com/andesec/dylen-rift).
Local checkout: `/Users/nd/dev/andesec/dylen-rift`.

## Run it

```bash
cp .env.example .env      # set OPENCODE_API_KEY
make up                   # builds + starts Postgres, browser, Juice Shop, app
```

The console attaches to your terminal. Stop with `Ctrl-C` or `make dev-stop`.

No Docker: `make install && docker compose up -d postgres && make dev`.

Target execution needs the native desktop app or CLI on a host with Docker:
the Dockerized app container cannot own the host Docker socket, so `make up`
runs the console but target actions stay disabled until a native controller
with Docker runs them.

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
   For an interactive wildcard, choose **Domain and all subdomains** or
   **Subdomains only** before reviewing and authorizing the scope. Explicitly
   included/excluded domains and imported scope files keep their stated scope.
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

A session is saved as soon as you type your first message. Completed terminal
output is restored read-only from persisted evidence; interrupted jobs stay
interrupted and are never silently rerun.

```bash
/resume          # opens a scrollable picker
/resume ses_abc… # resume a specific session by id
/sessions        # plain text list
```

Picking one loads the engagement, scope, permissions, model, usage, and plan
progress, then offers to continue unfinished work. Nothing runs without your yes.

## Live shared terminal and request rate

The tabbed terminal dock sits under Discuss and Activity. It never steals the cursor from the conversation, opens when a command starts, and can be opened or hidden anytime via the **Terminal** button beside **Policy**.

The first tab is the engagement's shared Linux shell, running inside its Docker environment at `/workspace`. You and the agent use the same shell: the agent's commands appear at the prompt, output streams while it runs, and directory changes, exported variables, and the current foreground program belong to both of you. Each isolated script job gets its own tab with its own output and controls; typing is enabled only on the shared shell tab. Finished script tabs close on their own; close a running script tab with **×** and its job keeps running. Finished script tabs close on their own; close a running script tab with **×** and its job keeps running.

- **Direct typing**: click the shared shell tab and type at the prompt, including answers to a program that is waiting for input. Press Enter to run a line. The agent's commands and yours appear in the same session.
- **Line check**: a line that exceeds the destructive-action ceiling is refused outright and cleared from the prompt. A line that can delete or modify local state — `rm`, `mv`, `kill`, `find -delete`, and similar — asks once for native confirmation before it runs; canceling clears it from the prompt. Everything else you type goes into the shell. The shared shell container has no direct network, and managed egress still passes the scope-checked gateway. Typed input is recorded as a hash and length, never as stored text.
- **Ctrl+C**: with text selected, copies the selection. Without a selection, interrupts the foreground process.
- **Stop agent**: **Stop** in Discuss ends model orchestration but leaves the foreground program running. You can keep answering it, interrupt it, or use the prompt after it exits. The shared shell has no separate Stop control; only a script job's own Stop control ends that job.
- **Workspace**: each engagement has a Docker-managed workspace volume mounted at `/workspace`. Files and subfolders created there survive container replacement and app restarts without a Mac folder mount. Live shell processes and foreground programs do not survive an app restart; the shell starts again in `/workspace` with the saved files.
- **Recovery**: if the shared shell is not running, the dock says so and shows **Start shell**. Script tabs keep **Take**, **Return**, **Interrupt**, **Stop**, and the resizer. Hiding the dock leaves the shell and jobs running. Finished terminal work stays in Activity and on its tab as read-only evidence.

Runtime containers created for an engagement (gateway, shared shell, and script workers) carry the Compose project labels for `dylen-rift`, so they appear in the same Docker group as the Compose stack. Keep `DYLEN_RIFT_COMPOSE_PROJECT` equal to the `name` in `docker-compose.yml` if you rename the project.

Stop beside Send cancels research/testing plan generation or stops the current
run. It leaves the conversation draft intact; an unfinished plan is not saved
or executed.

Every target request shares the engagement's rate. Open **Policy**
to see the current count and period, enter a new pair, and choose **Review change**
for confirmation. **Edit full policy** opens the complete YAML configuration.
No terminal job is needed to view or change the rate. Waiting for the next slot
is normal progress, shown as a queue in the dock and under **Request usage** in
Policy with confirmed/reserved/uncertain budget counts. The managed request budget (`max_auto_requests`, default 50) is
configurable per engagement in `engagement.yaml` and can be extended on
approval; the rate pair itself (`rate_limit` count per second/minute) is
edited through the reviewed policy flow.

DNS uses the system's default DNS servers automatically at app startup. No
public DNS provider or manually entered server IP is required for normal use.
DNS requests still pass through the controlled gateway's scope, rate and
request-count checks. A blocked or failed research step remains unfinished;
choose Continue to review and retry it after addressing the reported cause.

Some tools cannot be paced request-by-request. Those pause with a native
dialog: use the supported alternative, skip, or run once without the rate cap
where scope still allows it. The run states exactly what cannot be counted.
HTTPS to approved targets is inspected inside the controlled containers only;
trust never leaves them, and certificate changes stop before any application
bytes are sent.

Browser WebSocket traffic is not relayed: the controlled browser closes
WebSocket connections with recorded blocked coverage instead of sending them.
Protocol ping/pong/close frames are never counted as requests. Test
WebSocket-dependent flows with the managed script/HTTP path, where each
outgoing application message is paced and counted.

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
