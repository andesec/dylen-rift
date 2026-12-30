# Dylen Rift — Project Index

Repository locator mapping workspace crates, sidecar modules, tool playbooks, container recipes, and desktop UI surfaces.

## Rust workspace (`Cargo.toml`)

| Crate | Path | Purpose |
| :--- | :--- | :--- |
| `core-ai` | `crates/core-ai/` | Model access: server model lists (`catalog.rs`), sending and retries (`send.rs`), the three request formats (`chat_completions.rs`, `messages.rs`, `responses.rs`), stream reading (`sse.rs`), the last check before sending (`guard.rs`), and addresses, keys and errors (`http.rs`). |
| `core-orchestrator` | `crates/core-orchestrator/` | The agent: its loop (`engine.rs`), what it can do (`actions.rs`), putting a thread together and summarizing it (`history.rs`), read-only lookups and mentions (`lookups.rs`), and AI call records (`records.rs`). What is hidden from models in an engagement (`privacy.rs`), and single requests of the agent: putting them together and telling what they do (`requests.rs`). The Queue that decides what runs, and when (`queue.rs`). |
| `core-domain` | `crates/core-domain/` | Pure typed domain models (`Engagement`, `ScopePolicy`, `CapabilityTier`, `PermissionGrant`, `Asset`, `PlanCheck`, `Finding`, `TerminalSessionRecord`, `TerminalCommandBlock`, `PracticeLabRecord`, `QueueItem`, `TestingHours`, RPC, PTY & run framing). |
| `core-storage` | `crates/core-storage/` | Embedded SQLite (`rusqlite`, WAL mode, `foreign_keys = ON`), idempotent versioned schema (`migrations.rs`), atomic CRUD, FTS5 asset search, and content-addressed artifact paths. |
| `core-security` | `crates/core-security/` | Hard deterministic safety spine: fail-closed `ScopeEnforcer` (anti-DNS-rebinding, exclusions), `PermissionGate` (what may run without asking, Destructive-Action Ceiling), `EncryptedVault` (ChaCha20-Poly1305 + OS keychain master key / fallback), `BaseSecretScrubber` for logs and transcripts, `OutboundScrubber` (stable stand-ins for everything a model reads), and `PersonalData` (`personal.rs`, with the field names in `personal_fields.json`). |
| `core-skills` | `crates/core-skills/` | Modular `skills/` manifest/playbook loader (`SkillRegistry`), command builder with checked options, target extractor, result files read into assets (`parsers.rs`) and what a run means (`reading.rs`), OpenAPI 3.0/3.1 JSON+YAML importer, and preset checklist templates. |
| `rift-runner` | `crates/rift-runner/` | Linux container sidecar daemon (`init`, `serve-stdio` RPC, `pty-session` shells, `run-command` for one tool run in `run.rs`): per-engagement POSIX UID (`0711`/`0700`) workspaces, RFC 1035 scoped UDP DNS forwarder, `nftables` egress firewall that follows testing hours & self-test, `portable-pty` + `alacritty_terminal` shadow grid + `OSC 133`/`OSC 7` command block scanner, and tool version probes. The Gateway is in `gateway/`: web requests (`http.rs`), encryption (`tls.rs`), targets that stop answering (`health.rs`), ports (`ports.rs`, with `find_ports.rs` for Nmap) and requests from the editor (`exact.rs`). |
| `app-tauri` | `crates/app-tauri/` | Tauri v2 desktop backend: `AppState`, raw binary `Channel<InvokeResponseBody>` streaming (`ipc_stream.rs`), cross-platform Docker/Podman discovery & `LocalContainerBackend`, isolated OWASP Juice Shop Practice Lab orchestration, and typed IPC commands under `src/commands/`. |

### `crates/app-tauri/src/commands/`
- `ai.rs` — AI connections: save after loading models, reload, remove, chosen models, default model, the user's own model facts; AI activity.
- `chat.rs` — Threads, sending, retry, stop, fork, running answers and their `chat-event`s, file reading through the container, unlocking logins, opening links.
- `settings.rs` — App theme/mode/container defaults, vault status, container runtime discovery.
- `engagements.rs` — Engagement CRUD, starting checklist seeding, live scope sync, Practice Lab isolation lock, atomic deletion.
- `queue.rs` — The Queue: view, approvals, stop, order, pauses, and the Runs tab.
- `security.rs` — Scope Policy tester, vault credential CRUD, grants/revocation, scrubbed audit entries.
- `runtime.rs` — Container provisioning, status checks, fail-closed firewall self-test.
- `terminal.rs` — Multi-tab `PtyManager`, raw-byte forwarding, secret-scrubbed command block persistence.
- `labs.rs` — Dedicated OWASP Juice Shop Practice Lab launch, reset, metadata, and strict localhost browser launcher.
- `tools.rs` — Tool inventory & container binary version checks, playbook lookup, putting a tool into the Queue.
- `plan.rs` — Living Plan & Checklist CRUD, notes, and 1-click scoped tool execution.
- `web.rs` — HTTP: listing, reading, comparing and clearing traffic. `send.rs` — sending what was written in the editor. `../web.rs` — keeps what passes the Gateway. `../runtime/gateway.rs` — the core's end of the Gateway, and who uses which of its doors.
- `../runs.rs` — Carries out what the Queue starts and shows it in the Runs tab. `../alerts.rs` — desktop alerts.
- `assets.rs` — Asset inventory/counts, isolated `0600` workspace uploads over runner RPC, and OpenAPI 3.0/3.1 import.

## Product Skills (`skills/`)
Each folder contains `skill.toml` (tier, target kind, arguments, options with their allowed values, result format) and `SKILL.md` (when to use it, how to read its results, what fools testers):
- `skills/subfinder/`
- `skills/httpx/`
- `skills/dnsx/`
- `skills/ffuf/`
- `skills/nuclei/`
- `skills/nmap/`
- `skills/api-testing/` — a way of testing, without a tool (`kind = "method"`)

## Container recipes (`containers/`)
- `containers/toolbox-base/Dockerfile` — 3-stage local multi-arch (`linux/amd64`, `linux/arm64`) build compiling `rift-runner` (via `runner-workspace.toml` and the root `Cargo.lock`) and pinned MIT Go discovery/check tools alongside upstream Debian packages (`nmap`, `nftables`, `iproute2`, etc.), Nuclei templates and word lists. The image is named after a hash of what it is built from.
- `containers/labs/juice-shop/README.md` — Dedicated isolated network & localhost-only preview rules for OWASP Juice Shop.

## Prompts (`prompts/`)
- `system.md` (who the model is and what it can do), `lookups.json` and `actions.json` (what the model can read and do, as it sees them), `no_lookups.md` (added for models without tools), `summary.md` (shortening a long chat). Compiled into `core-orchestrator`.

## Development scripts
- `scripts/run-macos.sh` — Signs and starts development builds on macOS, so the Keychain asks once instead of after every rebuild. Used by Cargo through `.cargo/config.toml`.
- `crates/app-tauri/tests/live_container.rs` — Tries container, firewall, tools and testing hours for real, on a lab of its own. Only runs when asked for.

## User guides (`docs/guides/`)
- `http.md` — Reading, changing, sending and comparing requests, and what the Gateway means for programs.
- `agent-and-queue.md` — What the agent does and asks, the Queue, pausing, testing hours, results and logins.
- `chat.md` — Asking, attaching, what a cloud model sees, long chats, and cost.
- `ai-connections.md` — Adding connections, where models run, waiting for limits, moved servers, and keys.

## Desktop UI (`ui/src/`)
- Entry & shell: `main.tsx`, `App.tsx`, `components/BrandMark.tsx`, `components/PermissionGateDock.tsx`
- Shared pieces (listed in `docs/ui-map.md`): `components/IconButton.tsx`, `Segmented.tsx`, `Fold.tsx`, `StateIcon.tsx`, `MenuButton.tsx`, `TargetList.tsx`, `TooltipLayer.tsx`; menu and tooltip positioning in `lib/placeNear.ts`, sliding highlight in `lib/useSlidingMark.ts`
- IPC & types: `lib/api.ts`, `lib/types.ts`
- Window chrome & system appearance hooks: `lib/windowChrome.ts`
- Styles: `styles/tokens.css` (7 Dylen Orbit solid-`rgb()` themes × Dark/Light, plus Monochrome), `styles/workbench.css`
- Features:
  - `features/onboarding/WelcomeView.tsx`
  - `features/setup/NewEngagementView.tsx`
  - `features/labs/PracticeLabsView.tsx`
  - `features/plan/PlanChecklistView.tsx`
  - `features/assets/FilesLoginsView.tsx`
  - `features/tools/ToolsView.tsx`
  - `features/scope/ScopeRulesView.tsx`, `RuleRows.tsx`
  - `features/terminal/TerminalPane.tsx`
  - `features/chat/ChatView.tsx`, `Composer.tsx`, `ChatTurns.tsx`, `ModelMenu.tsx`, `Markdown.tsx`; drafts, queue and running answers in `chatStore.ts`
  - `features/queue/QueueButton.tsx`, `HoursBanner.tsx`; all queues in `queueStore.ts`
  - `features/activity/AiActivityView.tsx`
  - `features/settings/SettingsView.tsx`, `ConnectionsSection.tsx`
