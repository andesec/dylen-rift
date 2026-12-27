# Dylen Rift — System Architecture

## 4-Plane Ownership Model

1. **Presentation Plane (`ui/`)** — React 19 + TypeScript + Vite desktop UI styled with solid-`rgb()` Dylen Orbit theme tokens and Phosphor icons. Holds zero direct host OS, credential, or target-network privileges; communicates exclusively through typed Tauri v2 IPC commands and raw binary channels (`Channel<InvokeResponseBody>` → JS `ArrayBuffer`).
2. **Trusted Control Core (`crates/app-tauri`, `core-domain`, `core-storage`, `core-security`, `core-skills`)** — Enforces deterministic fail-closed Scope Policy, progressive Permission Gates (including the unbypassable Destructive-Action Ceiling), Keychain Vault secret sealing, Secret Scrubber redaction, SQLite transactional persistence, and skill/OpenAPI parsing.
3. **Execution Runtime (`crates/rift-runner` inside local Docker / Podman / OrbStack / WSL2 containers)** — Runs tools, PTY shells, and Practice Labs strictly inside isolated containers backed by a Named Volume (`dylen-rift-workspaces`) so POSIX `0711`/`0700` per-engagement UID permissions hold across macOS, Linux, and Windows.
4. **Hybrid AI Plane (upcoming)** — Planned local and cloud model integration layered on top of the same deterministic control and execution planes.

## Runtime & Transport Model

- **Attached stdio RPC (`serve-stdio`):** Control operations (`EnsureWorkspace`, `ApplyScopePolicy`, `RunFirewallSelfTest`, `WriteWorkspaceFile`, `ReadWorkspaceFile`, `DeleteWorkspaceFile`, `CheckToolVersions`, `RemoveScopePolicy`, `RemoveWorkspace`) travel over a length-prefixed binary `bollard` `create_exec` / `start_exec` stdio pipe, avoiding cross-VM Unix socket failures on macOS and Windows.
- **Dedicated PTY session streams (`pty-session`):** Each **Shared Terminal** tab opens its own attached `bollard` exec running `rift-runner pty-session` so high-throughput terminal bursts never stall control RPCs. Output frames use 1-byte tags:
  - `0x01`: raw coalesced PTY bytes (~16 ms tick) sent through `InvokeResponseBody::Raw` straight to `@xterm/xterm` (pooled `@xterm/addon-webgl` strictly on the visible active tab).
  - `0x02`: structured UTF-8 JSON `PtyEvent` (`ready`, `cwd_changed`, `block_started`, `block_output_chunk`, `block_finished`, `interactive_changed`, `paused_changed`, `snapshot`, `exited`).
- **Shadow grid & command cards:** `rift-runner` maintains a headless `alacritty_terminal` 2D grid alongside an `OSC 133` / `OSC 7` scanner and interactive-mode detector (`alt_screen`, foreground process group changes, prompt return timeout). Every persisted command block passes through `BaseSecretScrubber` before SQLite insertion.

## Hard Security & Isolation Invariants

- **Per-engagement isolation:**
  - **Shared Persistent Container** (default): `/workspaces` mode `0711`, per-engagement `eng_<slug>` Linux user and `0700` directory, terminal shells dropped to `eng_<slug>` via `setpriv`, and per-UID `nftables` `meta skuid` egress filtering.
  - **Dedicated Container**: one container per engagement (`meta skuid != 0`), providing independent network/PID isolation.
  - **Practice Labs (OWASP Juice Shop):** Always run in a **Dedicated Container** attached only to an isolated per-lab Docker network (`rift-lab-juice-<slug>`), with preview bound strictly to `127.0.0.1:<ephemeral_port>`.
- **Fail-closed DNS & egress firewall:** `nftables` (`table inet rift_scope_<slug>`) redirects engagement UDP/53 queries via `redirect to :<dns_port>` to `rift-runner`'s RFC 1035 forwarder. Domains must match **Scope & Rules**, resolved private/loopback/metadata IPs are rejected unless explicitly scoped (anti-DNS-rebinding), and port-pinned `IP:port` lab rules stay port-restricted in `nftables` instead of entering broad IP sets.
- **Permission Gate & edited-command re-check:** Tier 2+ tools require explicit approval via the universal **Permission Gate Dock**; Tier 3 / destructive actions are locked strictly to **Allow once**. Any edited command is re-parsed and checked against `ScopeEnforcer` before dispatch.
- **Secrets handling:** A single 32-byte master key in the OS key store (macOS Keychain, Windows Credential Manager, or the Linux Secret Service) seals a local ChaCha20-Poly1305 vault. Credentials are never placed in CLI arguments or SQLite plaintext; tool runs inject auth headers via an ephemeral `0600` `.tmp/auth_<id>.env` file sourced and unlinked before the command runs. Only Linux may fall back, to an Argon2id passphrase or a `0600` random keyfile, and **Settings** says so. The vault file records which key store sealed it, exists only while a login is saved, and is unlocked at most once per launch.
- **License boundary:** Commercial-compatible in-process Rust/JS dependencies only (`deny.toml`). Third-party copyleft/NPSL CLI tools (`nmap`, etc.) run strictly as unmodified external binaries inside the locally built container recipe.

## Data Storage & Idempotency

- Local SQLite database (`app.dylen.rift/dylen-rift.sqlite3`) stores engagements, settings, grants, scrubbed audit entries, vault metadata, assets (`assets_fts` FTS5 index), checklist steps, terminal session/block history, and Practice Lab records.
- Large uploads land inside `/workspaces/eng_<slug>/uploads/` (`0600`) with SHA-256 digests recorded in `assets`.
- Tool output parsers (`subfinder`, `httpx`, `dnsx`, `ffuf`, `nuclei`, `nmap`) and the OpenAPI 3.0/3.1 importer upsert `Asset` rows inside single atomic transactions keyed by `(engagement_id, kind, name)` so reruns remain idempotent and `Ctrl+C` truncation never corrupts stored state.
