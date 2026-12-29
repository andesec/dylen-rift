# Dylen Rift — System Architecture

## 4-Plane Ownership Model

1. **Presentation Plane (`ui/`)** — React 19 + TypeScript + Vite desktop UI styled with solid-`rgb()` Dylen Orbit theme tokens and Phosphor icons. Holds zero direct host OS, credential, or target-network privileges; communicates exclusively through typed Tauri v2 IPC commands and raw binary channels (`Channel<InvokeResponseBody>` → JS `ArrayBuffer`).
2. **Trusted Control Core (`crates/app-tauri`, `core-domain`, `core-storage`, `core-security`, `core-skills`)** — Enforces deterministic fail-closed Scope Policy, progressive Permission Gates (including the unbypassable Destructive-Action Ceiling), Keychain Vault secret sealing, Secret Scrubber redaction, SQLite transactional persistence, and skill/OpenAPI parsing.
3. **Execution Runtime (`crates/rift-runner` inside local Docker / Podman / OrbStack / WSL2 containers)** — Runs tools, PTY shells, and Practice Labs strictly inside isolated containers backed by a Named Volume (`dylen-rift-workspaces`) so POSIX `0711`/`0700` per-engagement UID permissions hold across macOS, Linux, and Windows.
4. **AI Plane (`crates/core-ai`, `crates/core-orchestrator`)** — Reaches the models in the user's **AI connections**. All model traffic leaves from the Rust core on the user's computer, never from the container or the WebView.

## Runtime & Transport Model

- **Attached stdio RPC (`serve-stdio`):** Control operations (`EnsureWorkspace`, `ApplyScopePolicy`, `RunFirewallSelfTest`, `WriteWorkspaceFile`, `ReadWorkspaceFile`, `DeleteWorkspaceFile`, `CheckToolVersions`, `RemoveScopePolicy`, `RemoveWorkspace`) travel over a length-prefixed binary `bollard` `create_exec` / `start_exec` stdio pipe, avoiding cross-VM Unix socket failures on macOS and Windows.
- **One process per run (`run-command`):** Every tool or command from the Queue gets its own `bollard` exec, terminal and process group, with no shell the user could be typing in. The job, including a login's header, is its first message, so a login touches neither a command line nor the disk. Results come back from the file in `$RIFT_OUT`, not from the screen. When the connection ends, the runner ends the group, so nothing outlives Rift. Signals go through a helper running as the engagement's user, because the container has no right to signal other users.
- **Dedicated PTY session streams (`pty-session`):** Each shell tab of the **Shared Terminal** opens its own attached `bollard` exec running `rift-runner pty-session` so high-throughput terminal bursts never stall control RPCs. Output frames use 1-byte tags:
  - `0x01`: raw coalesced PTY bytes (~16 ms tick) sent through `InvokeResponseBody::Raw` straight to `@xterm/xterm` (pooled `@xterm/addon-webgl` strictly on the visible active tab).
  - `0x02`: structured UTF-8 JSON `PtyEvent` (`ready`, `cwd_changed`, `block_started`, `block_output_chunk`, `block_finished`, `interactive_changed`, `snapshot`, `exited`).
- **Shadow grid & command cards:** `rift-runner` maintains a headless `alacritty_terminal` 2D grid alongside an `OSC 133` / `OSC 7` scanner and interactive-mode detector (`alt_screen`, foreground process group changes, prompt return timeout). Every persisted command block passes through `BaseSecretScrubber` before SQLite insertion.

## AI Connections & Model Calls

- **Connections:** Orbit, OpenRouter, another cloud provider, or an own server such as Ollama. `core_ai::list_models` loads what a server offers; a connection is saved only once that worked. A value the server doesn't report (size, price, tools) stays unknown. Reloading keeps chosen models the server no longer lists and marks them unavailable.
- **Where a model runs:** `AiConnection::runs_on_for` decides, never the address, because a server on `localhost` can pass requests to a cloud. Only an own server the user marked as their own device counts as local, and not for models it reports as remote (Ollama cloud models).
- **Formats:** `chat_completions.rs`, `messages.rs` and `responses.rs` each build a request body and decode its stream into one shared `Reply`. Orbit names the format per model; elsewhere the connection's format applies, or the usual one for that provider. A provider's own thinking blocks go back unchanged, and only to the model and address that wrote them.
- **Thinking:** `ReportedModel` keeps what can be chosen (`Thinking`) apart from how to ask for it (`ThinkingStyle`), because providers that share a format still differ, and Orbit passes requests on unchanged. The style follows the rules Orbit uses for its own requests. Nothing is sent about thinking for a model whose abilities are unknown. The level belongs to the thread; the last one chosen is kept per model.
- **Sending:** `core_ai::send` tries again by itself only for limits, lost connections and provider errors, only while nothing has arrived, and at most 3 times. An answer that broke off partway is kept and never asked for again without the user. Stop drops the request.
- **Keys & addresses:** Keys live in the vault under `ai-connection:<id>` with no engagement, so the Secret Scrubber covers them everywhere. Redirects aren't followed, and servers on this computer are reached without the system proxy, so a key only goes to the address the user entered.
- **Errors:** `AiError::message` is written for the user. `AiError::detail` holds the provider's own words, scrubbed and shortened, and goes only to the log.

## Gateway

- **One way out:** `nftables` redirects every TCP connection of the engagement's user to the Gateway (`rift-runner gateway`), whether or not the program knows about it, and drops everything else except lookups through the scoped DNS service. Only the Gateway's own user (`gw_<slug>`) may reach allowed addresses. The firewall still checks addresses itself, so both have to agree. UDP and ICMP don't get out.
- **Proven at every start:** the self-test opens a connection as the engagement's user to a reserved address and expects the Gateway's greeting. If the Gateway stops, nothing gets out, and `ensure_ready` starts a new one.
- **What it checks:** address, port, `Host` and TLS name, and the path in every spelling a server might accept (`ScopeEnforcer::check_request`, `check_connection`, `check_host_name`). HTTP is read by our own strict parser in `gateway/http.rs`; a request that servers could read in two ways isn't sent. TLS is opened with a per-start CA whose key never leaves the process. Toward targets it speaks OpenSSL, old versions included, and notes a bad certificate or outdated encryption on the exchange (`remark`). Anything that looks like a web request but isn't HTTP/1 is stopped, because it could name any host. A blocked request gets no answer, because a made-up one would end up in a scanner's results.
- **Doors:** each run and shell has its own Linux group, and with it its own port at the Gateway, so a request belongs to the right run even if the program ignores every setting. The firewall keeps a run from using another one's port.
- **Ports:** a redirected connection is accepted before the target has answered, so programs can't tell open ports. The Gateway tries them itself (`rift-runner find-ports`), and Nmap gets the open ones. The scope has to name the host itself: an address that is only reachable because of a name isn't scanned. Trying ports ends with the program that asked, and waits while testing hours are over. Certificates Nmap can't see are added to its results by the Gateway.
- **A target that stops answering:** three failures in a row make the Gateway look into it (`gateway/health.rs`). Requests to that host wait meanwhile, and are dropped when their run is over. What it finds becomes a `Trouble` on the queue item.
- **Not through the Gateway:** calls to AI models. They leave from the core through `core_ai::send`.

## Web Traffic

- **Kept sealed:** exchanges are stored in `http_messages`, with only what the list shows in plain columns. Full address, headers and bodies are sealed with a key per engagement from the vault (`http-traffic:<engagement>`). Large bodies are files named by a keyed hash. Without the key they are kept in memory only.
- **Evidence isn't thinned out:** identical bodies are stored once. Only look-alike 404 and 410 pages of one run lose their body, after the first 20.
- **Never in the way:** when saving can't keep up, bodies are left out before rows, and traffic is never held up.
- **Logins:** in the editor a login is filled in by the core on the way out. The kept request has its name instead of its value, also when a run used the login.

## Queue

- **One way to run something:** `core_orchestrator::Queue` owns every run. The window and the agent can only ask; no command goes back to the window to be run. Scope, approval, testing hours, the pauses and `ensure_ready` are checked again right before the start, and the start is one compare-and-set in the database.
- **One at a time per engagement,** because each tool gets the whole speed limit.
- **On hold:** testing hours and a target that stopped answering freeze a run for different reasons, and it goes on when neither is left. The agent's run ends when the target doesn't come back, so the agent can look into it.
- **Approval belongs to an item and its exact command.** Free commands and Tier 3 can only be allowed once.
- **States survive a restart.** What ran becomes interrupted, what waits stays, and the queue is paused until the user resumes it. `UNIQUE (turn_id, call_id)` keeps an agent's call from running twice.
- **Outcomes:** `core_skills::read_run` tells "nothing found" from "couldn't check", which most tools don't.
- **Testing hours** make runs wait, while scope refuses. A running scan is frozen with its process group; the runner also closes the engagement's firewall by itself.

## Chat

- **One way out:** `core_ai::send` is the only path to a model. `SendRules` refuses a cloud model when **Local AI only** is on or the saved logins are locked, then `OutboundScrubber` goes over the finished request body. Rules are read again before every try, and turning **Local AI only** on cancels running cloud answers.
- **Stand-ins:** `HMAC(engagement key, secret)` is looked up in `secret_numbers`, so a secret keeps its number across restarts. The key lives in the vault under `ai-privacy:<engagement>` and is wiped with the engagement. Text is scrubbed before it is stored, so chats hold stand-ins only.
- **Agent loop:** `ChatEngine::answer` stores every step before the next begins: the answer (saved about once a second while it arrives), then the results of its lookups and runs together. A turn that asked for something and has no result turn after it was interrupted; going on looks its items up in the Queue instead of asking again. An answer left open by a crash is marked as cut off at the next start and never resent by itself. Messages the user writes meanwhile are added between two steps. `auto_pause_steps` and `auto_pause_spend_usd` pause it.
- **Lookups:** Read-only over stored data. The engagement comes from the thread, never from the model. Secrets are hidden before anything is cut to size, because half a password isn't recognized as one. Results are paged and wrapped in a randomly named tag as untrusted data.
- **Stable prefix:** Instructions and tools, then the engagement as it was when the thread started, then turns as first sent. Scope changes are appended as a note. Only a login saved later or a summary rewrites what was sent, and both drop the thinking blocks that depended on it. Claude requests carry cache marks; OpenAI and OpenRouter get a key per thread, shared with its forks.
- **Summary:** At 75% of the model's context the older part is summarized into `thread_checkpoints`, keeping the last two messages word for word, or the last six steps when one message led to all of it. Checked before every step. The stored turns stay.
- **Call records:** `ai_calls` gets one row per request, retries included, written before sending. It holds numbers and names, never content. Reported and calculated cost are kept apart.
- **Window:** Running answers reach the UI as `chat-event`s, at most one text event per 16 ms. HTML in answers stays text, pictures are never loaded, and links open only on a click.

## Hard Security & Isolation Invariants

- **Per-engagement isolation:**
  - **Shared Persistent Container** (default): `/workspaces` mode `0711`, per-engagement `eng_<slug>` Linux user and `0700` directory, terminal shells dropped to `eng_<slug>` via `setpriv`, and per-UID `nftables` `meta skuid` egress filtering.
  - **Dedicated Container**: one container per engagement (`meta skuid != 0`), providing independent network/PID isolation.
  - **Practice Labs (OWASP Juice Shop):** Always run in a **Dedicated Container** attached only to an isolated per-lab Docker network (`rift-lab-juice-<slug>`), with preview bound strictly to `127.0.0.1:<ephemeral_port>`.
- **Fail-closed DNS & egress firewall:** `nftables` (`table inet rift_scope_<slug>`) redirects engagement UDP/53 queries via `redirect to :<dns_port>` to `rift-runner`'s RFC 1035 forwarder. Domains must match **Scope & Rules**, resolved private/loopback/metadata IPs are rejected unless explicitly scoped (anti-DNS-rebinding), and port-pinned `IP:port` lab rules stay port-restricted in `nftables` instead of entering broad IP sets.
- **Nothing starts in an unchecked container:** shells and runs both go through `LocalContainerBackend::ensure_ready`, which loads the scope and sends a packet that must be stopped. The result counts only for that start of the container, that runner connection and that scope.
- **Toolbox image:** named after a hash of its build files. A container made from another image is replaced; workspaces are in the volume.
- **Permission Gate & edited-command re-check:** Tier 2+ tools require explicit approval via the universal **Permission Gate Dock**; Tier 3 / destructive actions are locked strictly to **Allow once**. Any edited command is re-parsed and checked against `ScopeEnforcer` again.
- **Excluded paths** are checked in commands and options before something starts, and again in every request at the Gateway.
- **Secrets handling:** A single 32-byte master key in the OS key store (macOS Keychain, Windows Credential Manager, or the Linux Secret Service) seals a local ChaCha20-Poly1305 vault. Credentials are never placed in CLI arguments or SQLite plaintext; a run gets a login's header in its environment, and a command with a known secret in it is refused. Only Linux may fall back, to an Argon2id passphrase or a `0600` random keyfile, and **Settings** says so. The vault file records which key store sealed it, exists only while a login or AI key is saved, and is unlocked at most once per launch. After a refusal nothing in the background asks again; only something the user does (`EncryptedVault::ask_again`). A new vault always gets a new key.
- **Development signature (macOS):** Cargo starts the app through `scripts/run-macos.sh`, which signs it with an Apple Development certificate when there is one. macOS ties Keychain access to that identity, so **Always Allow** outlasts a rebuild.
- **License boundary:** Commercial-compatible in-process Rust/JS dependencies only (`deny.toml`). Third-party copyleft/NPSL CLI tools (`nmap`, etc.) run strictly as unmodified external binaries inside the locally built container recipe.

## Data Storage & Idempotency

- Local SQLite database (`app.dylen.rift/dylen-rift.sqlite3`) stores engagements, settings, AI connections and their models (never keys), chat threads, AI call records, grants, scrubbed audit entries, vault metadata, assets (`assets_fts` FTS5 index), checklist steps, terminal session/block history, and Practice Lab records.
- Large uploads land inside `/workspaces/eng_<slug>/uploads/` (`0600`) with SHA-256 digests recorded in `assets`.
- Tool output parsers (`subfinder`, `httpx`, `dnsx`, `ffuf`, `nuclei`, `nmap`) and the OpenAPI 3.0/3.1 importer upsert `Asset` rows inside single atomic transactions keyed by `(engagement_id, kind, name)` so reruns remain idempotent and a stopped run never corrupts stored state.
