# Dylen Rift — Project Index

Repository locator mapping workspace crates, sidecar modules, tool playbooks, container recipes, and desktop UI surfaces.

## Rust workspace (`Cargo.toml`)

| Crate | Path | Purpose |
| :--- | :--- | :--- |
| `core-domain` | `crates/core-domain/` | Pure typed domain models (`Engagement`, `ScopePolicy`, `CapabilityTier`, `PermissionGrant`, `Asset`, `PlanCheck`, `Finding`, `TerminalSessionRecord`, `TerminalCommandBlock`, `PracticeLabRecord`, RPC & PTY framing). |
| `core-storage` | `crates/core-storage/` | Embedded SQLite (`rusqlite`, WAL mode, `foreign_keys = ON`), idempotent versioned schema (`migrations.rs`), atomic CRUD, FTS5 asset search, and content-addressed artifact paths. |
| `core-security` | `crates/core-security/` | Hard deterministic safety spine: fail-closed `ScopeEnforcer` (anti-DNS-rebinding, exclusions, testing hours), `PermissionGate` (Destructive-Action Ceiling), `EncryptedVault` (ChaCha20-Poly1305 + OS keychain master key / fallback), and `BaseSecretScrubber`. |
| `core-skills` | `crates/core-skills/` | Modular `skills/` manifest/playbook loader (`SkillRegistry`), POSIX-safe command builder, target extractor, structured JSON/JSONL/XML output parsers, OpenAPI 3.0/3.1 JSON+YAML importer, and preset checklist templates. |
| `rift-runner` | `crates/rift-runner/` | Linux container sidecar daemon (`init`, `serve-stdio` RPC, `pty-session` PTY streaming): per-engagement POSIX UID (`0711`/`0700`) workspaces, RFC 1035 scoped UDP DNS forwarder, `nftables` egress firewall & self-test, `portable-pty` + `alacritty_terminal` shadow grid + `OSC 133`/`OSC 7` command block scanner, and tool version probes. |
| `app-tauri` | `crates/app-tauri/` | Tauri v2 desktop backend: `AppState`, raw binary `Channel<InvokeResponseBody>` streaming (`ipc_stream.rs`), cross-platform Docker/Podman discovery & `LocalContainerBackend`, isolated OWASP Juice Shop Practice Lab orchestration, and typed IPC commands under `src/commands/`. |

### `crates/app-tauri/src/commands/`
- `settings.rs` — App theme/mode/container defaults, vault status, container runtime discovery.
- `engagements.rs` — Engagement CRUD, starting checklist seeding, live scope sync, Practice Lab isolation lock, atomic deletion.
- `security.rs` — Scope Policy tester, vault credential CRUD, grants/revocation, Permission Gate queue & edited-command scope re-check, scrubbed audit entries.
- `runtime.rs` — Container provisioning, status checks, fail-closed firewall self-test.
- `terminal.rs` — Multi-tab `PtyManager`, raw-byte forwarding, `Pause`/`Resume`/`Interrupt`, secret-scrubbed command block persistence, automatic asset ingestion.
- `labs.rs` — Dedicated OWASP Juice Shop Practice Lab launch, reset, metadata, and strict localhost browser launcher.
- `tools.rs` — Tool inventory & container binary version checks, playbook lookup, scope/gate preparation.
- `plan.rs` — Living Plan & Checklist CRUD, notes, and 1-click scoped tool execution.
- `assets.rs` — Asset inventory/counts, isolated `0600` workspace uploads over runner RPC, and OpenAPI 3.0/3.1 import.

## Product Skills (`skills/`)
Each folder contains `skill.toml` (tier, target kind, rate flag, structured output format, parser mapping) and `SKILL.md` (neutral methodology reference):
- `skills/subfinder/`
- `skills/httpx/`
- `skills/dnsx/`
- `skills/ffuf/`
- `skills/nuclei/`
- `skills/nmap/`

## Container recipes (`containers/`)
- `containers/toolbox-base/Dockerfile` — 3-stage local multi-arch (`linux/amd64`, `linux/arm64`) build compiling `rift-runner` (via `runner-workspace.toml` and the root `Cargo.lock`) and pinned MIT Go discovery/check tools alongside upstream Debian packages (`nmap`, `nftables`, `iproute2`, etc.).
- `containers/labs/juice-shop/README.md` — Dedicated isolated network & localhost-only preview rules for OWASP Juice Shop.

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
  - `features/scope/ScopeRulesView.tsx`
  - `features/terminal/TerminalPane.tsx`
  - `features/settings/SettingsView.tsx`
