# Dylen Rift

**Dylen Rift** (`app.dylen.rift`) is a local-first, cross-platform desktop autonomous security testing and interactive pentesting workbench that runs authorized security assessments transparently in front of you — and teaches penetration testing as it works.

---

## Dual mission

1. **Glass-Box Autonomous Pentesting Workbench:** Run real end-to-end security assessments — reconnaissance, enumeration, web/API and browser UI testing, network/AD exploitation, multi-subnet pivoting, deterministic proof-of-concept verification, and reporting — with every terminal command, browser click, and HTTP request visible and interruptible.
2. **Learn Penetration Testing As You Go:** Built-in learning tools right inside the production workbench, including a live **3-Mode Autonomy Slider (`Learn` / `Co-Pilot` / `Autonomous`)**, inline command & flag explanations, **Reasoning Cards** mapped to OWASP WSTG and MITRE ATT&CK, and local **Practice Labs** (OWASP Juice Shop, OWASP crAPI, and a multi-subnet Pivot Mini-Lab).

---

## Workbench & architecture overview

Dylen Rift is built as an efficiency-first cross-platform desktop application targeting **Linux, Windows (+ WSL2), macOS (Apple Silicon & Intel), and ChromeOS (Crostini + Remote Runner)** — prioritizing fast streaming, cache efficiency, and responsive multi-pane ergonomics over minimizing disk footprint.

### Core stack direction
- **Desktop shell & trusted control core:** Tauri v2 (Rust backend) + React / TypeScript UI
- **Local storage & knowledge graph:** Embedded SQLite + content-addressed (SHA-256) workspace artifacts
- **Unified execution runtime:** One persistent, OS-isolated runtime supporting **Local Persistent Container** (Docker / Podman / OrbStack / WSL2), **Remote Container Host**, or **Direct Remote SSH Server**
- **Hybrid AI plane:** On-device local models (`llama.cpp`, Ollama, MLX) and cloud frontier APIs with 4-tier byte-immutable prefix caching and outbound secret scrubbing

### Five synchronized workbench surfaces
- **Chat Composer:** Multi-thread strategy chat with thread branching, file/artifact uploads, `/` product skill invocation, `@` live workbench mentions, model/mode controls, and live prompt cache-hit telemetry.
- **Shared Terminal:** Visible built-in multi-tab terminal with raw binary streaming, structured Command Cards (secret-scrubbed in saved history), interactive stream detection, and instant takeover via `Ctrl+C` or **Pause**.
- **Plan & Checklist, Files & Logins, Scope & Rules, Tools & Practice Labs:** Live engagement checklist with real derived progress, isolated `0600` workspace uploads with OpenAPI 3.0/3.1 import, individual tool playbooks and parsers (`subfinder`, `httpx`, `dnsx`, `ffuf`, `nuclei`, `nmap`), and dedicated isolated **OWASP Juice Shop** Practice Lab launching.
- **Live Browser Pane:** Containerized Playwright/Chromium live view with seamless **Take Browser Control / Hand Back** for MFA and complex login flows.
- **HTTP Inspector & Repeater:** Embedded MITM HTTP/WebSocket proxy with per-engagement ephemeral CA, request editing/diffing, and optional upstream forwarding to Burp Suite or Caido.
- **Attack & Pivot Graph:** Interactive map of discovered hosts, endpoints, credentials, sessions, and active pivot routes (`ligolo-ng` / `chisel`).

---

## Security-first design

Security boundaries are enforced deterministically in compiled backend code — never delegated solely to LLM prompts:

- **Fail-closed Scope Policy:** Default-deny target validation with DNS-rebinding protection; out-of-scope requests are blocked automatically.
- **Progressive Permission Gate:** Risk-tiered approvals (`Allow Once`, `Allow in This Engagement`, `Allow Always (In-Scope)`, `Edit / Deny`) with instant revocation.
- **Strict Per-Engagement Isolation:** OS-level workspace, UID, browser profile, and memory isolation prevent cross-engagement leakage.
- **Keychain Vault & Secret Scrubber:** API keys, SSH keys, and target credentials stay in the OS keychain (never plaintext on disk) and are deterministically redacted before logs or cloud LLM calls, with a per-engagement **Strict On-Device AI Only** lock.
- **Stateless Deterministic PoC Verifier:** Separates confirmed findings (backed by reproducible oracles and SHA-256 evidence artifacts) from unverified hypotheses.

---

## Running Dylen Rift locally

### Prerequisites

- **Rust toolchain** (`rustup` / `cargo` 1.85+)
- **Node.js & npm** (Node 20+)
- **Local container engine** (for running isolated workspaces, scoped terminals, tools, and Practice Labs): **Docker Desktop**, **OrbStack** (macOS), **Podman**, or **Docker Engine / WSL2**
- **Linux desktop packages** (Linux / ChromeOS Crostini only): Tauri v2 WebKitGTK system libraries (`libwebkit2gtk-4.1-dev`, `libayatana-appindicator3-dev`, `librsvg2-dev`, `libssl-dev`, `pkg-config`)

### Quick start

```bash
# 1. Install frontend packages and fetch Rust crates (one-time)
make setup

# 2. Launch Dylen Rift in hot-reload dev mode (Vite HMR + native desktop window)
make dev
```

Or run the standalone native app directly without a dev server:

```bash
make run
```

### Common `make` targets

| Command | What it does |
| :--- | :--- |
| `make setup` | Installs UI packages (`ui/`) and fetches Rust workspace crates |
| `make dev` | Launches Dylen Rift with live UI hot reload (Vite + native desktop window) |
| `make run` | Builds `ui/dist` and launches the native desktop binary directly |
| `make check` | Runs TypeScript check, Rust workspace check, and UI/doc hygiene checks |
| `make test` | Runs focused AI, security, storage, skills, and runner tests |
| `make build` | Builds the production UI bundle and release Rust workspace binaries |
| `make bundle` | Packages native installers via `cargo-tauri` (`.app`/`.dmg`, `.deb`/`.AppImage`, `.msi`/`.exe`) |
| `make toolbox-image` | Optionally pre-builds the local `dylen-rift-toolbox:phase1` container image (also built automatically on first engagement or lab start) |

### First-run walkthrough

1. Start Docker Desktop, OrbStack, or Podman before launching.
2. Open **Practice labs** and click **Launch lab** on **OWASP Juice Shop** for a safe, isolated local target (or click **New engagement** to configure your own authorized scope).
3. On first start, Dylen Rift builds its local multi-arch container toolbox image natively on your machine (one-time build), runs a fail-closed firewall self-test, and opens **Plan & checklist** alongside the built-in **Shared Terminal**.

---

## Authorized use only

Dylen Rift is an offensive security workbench. Use it **only against systems you own or have explicit written authorization to test** (or inside the bundled local Practice Labs). Never weaken or bypass scope enforcement, permission gates, or engagement isolation.

---

## Licensing

Dylen Rift is **source-available** (not OSI open source) — see [`LICENSE`](LICENSE):
- **Free uses (strictly limited):** Personal individual use (local edits only), classroom educational use at accredited schools, and independent individual public research (not on behalf of any organization).
- **No redistribution or standalone forks:** Redistributing, mirroring, or publishing modified versions/builds is prohibited (GitHub forks are permitted solely to submit Pull Requests upstream).
- **Paid commercial license required:** Commercial use, app integration, code reuse, and any use by organizations — including companies, governments, charities, non-profits, and research organizations.
- **AI training & Anthropic exclusion:** AI training/scraping and third-party Anthropic/Claude use are prohibited (with an explicit Copyright Holder carve-out so the author remains free to use any development tooling to build Dylen Rift).

*(The current `LICENSE` file is a working draft to be finalized with legal counsel before public commercial release.)*

---

## Contributing

Pull requests for bug fixes, improvements, and new features are welcome, provided they fit the project's direction and are clearly described (what the change does, why it makes sense, and how you verified it). Before contributing, check [`AGENTS.md`](AGENTS.md) and [`docs/vocabulary.md`](docs/vocabulary.md) for project conventions and safety boundaries.

---

## Project status & documentation

Dylen Rift is in active early development.

- **User guides:** [Chat](docs/guides/chat.md), [AI connections](docs/guides/ai-connections.md)
- **Domain & UI vocabulary:** [`docs/vocabulary.md`](docs/vocabulary.md)
- **Project index:** [`project-index.md`](project-index.md)
- **System architecture:** [`docs/architecture.md`](docs/architecture.md)
- **UI map:** [`docs/ui-map.md`](docs/ui-map.md)
- **Agent & contributor rules:** [`AGENTS.md`](AGENTS.md)
- **License:** [`LICENSE`](LICENSE)
