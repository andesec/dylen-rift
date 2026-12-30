# Dylen Rift — Vocabulary & Domain Glossary

Canonical terms for **Dylen Rift** (`app.dylen.rift`). Agents and contributors use these exact words in replies, plans, docs, and user-facing copy so everyone means the same thing by each term.

> This is a living glossary — Dylen Rift is in active early development, so add or update terms here in the same change whenever a feature, surface, or concept is introduced or renamed.

## Core product & workflow

| Term | Meaning |
| :--- | :--- |
| **Engagement** | One authorized security assessment against a defined target scope, with its own isolated workspace, permissions, threads, knowledge graph, and findings. Never shares data or learning with another engagement. |
| **Scope & Rules** (`Scope Policy`) | The deterministic, fail-closed boundary enforced in the backend defining allowed domains/CIDRs, excluded paths, rate limits, and testing hours. Out-of-scope actions are blocked automatically. |
| **Workspace** | The OS-isolated per-engagement directory holding uploaded artifacts, browser profiles, tool outputs, and temporary files. Other engagements cannot list or access it. |
| **Target** | An authorized host, subnet, domain, web app, API, or repository inside the active Engagement's Scope Policy. |
| **Hypothesis** | A candidate security weakness or attack path being investigated. Stays distinct from a confirmed finding until verified. |
| **Finding** | A security issue discovered during an engagement. Clearly labeled by verification status in the UI: **Confirmed** (verified by an independent deterministic PoC check) vs. **Needs check** (unverified hypothesis). |
| **PoC Verifier** | The stateless, isolated verification check that replays a candidate proof-of-concept (HTTP replay, browser execution, canary/OOB callback) to confirm a finding without inheriting the executor's reasoning bias. |
| **Evidence Artifact** | An immutable, content-addressed (SHA-256) proof file (HTTP request/response pair, terminal transcript, browser screenshot/DOM capture, or code trace) linked to a Finding. Use "evidence" only for actual proof records, not routine execution logs. |
| **Knowledge Graph** | The structured, queryable map of discovered assets (hosts, subnets, ports, endpoints, credentials, sessions, tunnels, source files), relationships, hypotheses, and findings for an engagement. |
| **Practice Lab** | A local, safe, legally authorized vulnerable environment (such as OWASP Juice Shop, OWASP crAPI, or a multi-subnet Pivot Mini-Lab) used for onboarding and hands-on learning. |

## Autonomy & permissions

| Term | Meaning |
| :--- | :--- |
| **Autonomy Mode** | Live user-controlled setting choosing how actively Dylen Rift acts: **Learn** (Socratic mentor with progressive hints; user drives or approves each step), **Co-Pilot** (automates routine recon/parsing and stages key actions collaboratively), or **Autonomous** (runs the full assessment loop within Scope Policy and Permission Gate rules). |
| **Capability Tier** | Risk classification for in-scope actions: **Tier 0** (passive/local analysis), **Tier 1** (safe in-scope discovery), **Tier 2** (active fuzzing & intrusive scanning), **Tier 3** (exploitation, credential spraying, payload upload, and pivot tunneling). |
| **Permission Gate** | The inline approval prompt shown when an in-scope action needs user authorization. Choices: **Allow Once**, **Allow in This Engagement**, **Allow Always (In-Scope)**, or **Edit / Deny**. |
| **Active Grants** | The inspectable list of currently approved session and global permissions, revocable at any time. |
| **Glass-Box Transparency** | Core product principle: every command, HTTP request, and browser action runs visibly in the workbench (never hidden in opaque background processes), and the user can inspect, pause, or take control at any moment. |

## Workbench surfaces & UI

| Term | Meaning |
| :--- | :--- |
| **Workbench** | The main desktop window uniting the five synchronized testing surfaces. |
| **Chat Composer** | Primary conversational control surface supporting multi-thread engagements, **Fork Thread**, file/artifact uploads, `/` product skill invocation, `@` live workbench mentions (`@terminal`, `@browser`, `@http:<id>`, `@finding:<id>`), model/mode selectors, and the live **Cache Hit** indicator. |
| **Shared Terminal** | Built-in visible multi-tab terminal shared between the user and the agent, with the **Runs** tab, the user's own shell tabs, and structured **Command Cards** (`Human`, `Agent` or a tool's name). |
| **Queue** | What runs now and next in an engagement, whoever asked for it. Runs go one after the other, unless the user chooses **Run alongside**. |
| **Run alongside** | Starts a run that waits beside the one that goes on. Together they stay within the speed limit. |
| **Speed limit** | Requests per second for everything in an engagement together: tools, commands, shells and single requests. What comes too early waits; nothing is dropped. |
| **Gateway** | The one way out of an engagement's container. Every connection of a tool, command or shell is led there by the firewall, checked against the scope, and recorded. Say "Gateway", not "proxy". |
| **On hold (target)** | A run that was frozen because its target stopped answering three times in a row. Rift says why, and goes on by itself when the target is back. |
| **Runs** | The tab of the Shared Terminal where the Queue runs tools and commands, live. **Runs 2** and so on appear for what runs alongside. Not a shell. |
| **Pause agent** | The agent takes no new step; what runs goes on. **Stop** in Chat also ends what it is running. |
| **On hold** | A scan that was frozen because testing hours ended. It goes on when the user says so. |
| **Nothing found / Couldn't check / Incomplete** | How a run ended. "Couldn't check" and "Incomplete" say nothing about what the target has. Never mix them up with "Nothing found". |
| **Files & Logins** | Engagement workspace view with **Logins** (local-only Vault credential reveal), **Files** (isolated `0600` uploads and OpenAPI 3.0/3.1 route import), and **Discovered** hosts, endpoints, and services. |
| **Plan & Checklist** | Living engagement methodology checklist with real derived progress, manual status overrides (`Done`, `Skip`, `Dead end`), notes, and 1-click scoped tool execution linked to saved terminal output. |
| **Tools** | Per-tool registry listing installed CLI binaries, live container versions, individual permission tiers, optional saved-login injection, 1-click **Run**, and slide-over methodology playbooks. |
| **Flag Dissector** | Inline command and flag explainer showing what each CLI flag does, its noise/OPSEC impact, and stealthier alternatives. |
| **Reasoning Card** | Structured "Why this step?" explanation linking an action to its observed signal, hypothesis, ruled-out dead ends, and framework references (OWASP WSTG, MITRE ATT&CK). |
| **Live Browser Pane** | Embedded interactive Chromium view driven via Playwright/CDP for UI and client-side testing, with **Take Browser Control** / **Hand Back to Agent** for MFA or manual login. |
| **HTTP** | The view beside the Shared Terminal that lists every web request with its answer. One can be changed, sent again and compared. Formerly "HTTP Inspector & Repeater". |
| **Request / Answer** | What was sent, and what came back. Say "answer", not "response". A single request of the agent **looks around**, **tests something**, **changes something** or **deletes something**, which decides whether it asks. |
| **Blocked by scope / Outside testing hours / Not sent / No answer** | How a request ended without an answer: stopped by the scope, stopped by the testing hours, not readable for certain and therefore not sent, or sent without anything coming back. Never shown as a made-up status code. |
| **Compare** | Two answers side by side, with what differs marked. |
| **Clear traffic** | Removes the saved requests of an engagement, or of one run. |
| **Attack & Pivot Graph** | Live visual map of discovered hosts, endpoints, credentials, sessions, and active pivot routes that cross-filters the other workbench panes. |
| **Guides** | Dedicated documentation and methodology reference screen kept separate from active testing surfaces to preserve low cognitive load. |

## Execution, security & privacy

| Term | Meaning |
| :--- | :--- |
| **Execution Runtime** | The isolated environment where offensive CLI tools, PTY shells, Chromium, VPNs, and tunnels run. Supports three modes behind one interface: **Local Persistent Container**, **Remote Container Host**, and **Direct Remote SSH Server**. |
| **Runner** | The lightweight sidecar daemon inside the execution runtime managing PTYs, per-engagement workspace isolation, browser control, and network tunnels. |
| **Pivot / Tunnel** | Network routing established through a compromised foothold (e.g., kernel TUN via `ligolo-ng` or SOCKS5 via `chisel` / SSH) to reach internal subnets inside scope. |
| **Keychain Vault** | OS-native credential store (with encrypted fallback on headless Linux/Crostini) holding API keys, SSH keys, and target credentials — never plaintext on disk. |
| **Opaque Vault Handle** | A non-secret reference (such as `vault://...`) the AI uses instead of raw credentials; the backend injects the real secret just-in-time at execution. |
| **Secret Scrubber** | Streaming backend redactor that replaces secrets, tokens, cookies, and credentials with deterministic engagement-scoped pseudonyms before writing logs or calling cloud LLMs. |
| **Public lookup sites** | Websites that know subdomains, such as crt.sh. A switch per engagement. They can be asked, but are never a target. |
| **Testing hours** | When testing is allowed each day. Outside them nothing leaves the container, and runs wait. |
| **Local AI only** (`Strict On-Device AI Only`) | Per-engagement privacy lock ensuring zero outbound calls to cloud LLM providers. |

## Skills & AI context

| Term | Meaning |
| :--- | :--- |
| **Product Skill** (`skills/`) | A modular, user-facing pentest tool playbook, or one about a way of testing without a tool of its own such as `api-testing` (`SKILL.md` + metadata/parser), loaded progressively on demand by Dylen Rift during an engagement. |
| **Coding-Agent Skill** (local `.agents/skills/`, when present) | A local workflow guide for coding assistants developing Dylen Rift itself (`discuss-and-plan`, `investigate`, `dylen-rift-dev`, etc.). Never confuse with Product Skills. |
| **AI connection** | A server Rift can use models from, with its address, key and request format: **Orbit**, **OpenRouter**, another cloud provider, or an **own server** such as Ollama. Managed in **Settings**. |
| **Chosen model** | A model ticked in an AI connection, so it is offered in chats. One of them is the default that new chats start with. |
| **Thinking level** | How long a model thinks before it answers, from **Off** to **Max**. Only the levels a model has are offered. Say "thinking", not "reasoning" or "effort". |
| **Own device / Cloud** | Where a model does its work, whatever its address is. Unknown counts as cloud. **Local AI only** allows own-device models only. |
| **Prefix Cache / Cache Hit Rate** | Reuse of the byte-immutable leading prompt tiers (core instructions, fixed tool schemas, sorted skill index, frozen engagement scope, append-only history) to keep latency and token cost low. |
| **Agent** | The model in a chat when it runs tools. It decides what to ask for; Rift decides what may run. |
| **Lookup** | One read-only look by a model into what the engagement has saved. Shown as a line in the chat that opens to the exact text. |
| **Stand-in** | What a model sees instead of a secret or of personal data, such as `[TOKEN_1]` or `[EMAIL_1]`. The same value keeps the same stand-in within an engagement. |
| **Hide personal data from AI** | The switch in **Scope & rules** that replaces names, addresses, phone numbers, and ID, card and health data from targets with stand-ins before a model reads them. On by default. |
| **AI activity** | The list of every AI call in an engagement: purpose, model, tokens, cost and result. Unknown costs stay unknown. |
| **Milestone Compaction** | Discrete checkpoint summarization of older conversation turns once context reaches its budget threshold, avoiding per-turn sliding-window cache busting. |

## Naming & copy hygiene

- **Use plain product words in the UI:** Never surface internal crate/module names, database table names, raw exception strings, `snake_case` keys, or developer plan/checklist status to the user.
- **Distinguish routine steps from proof:** Label normal commands/requests as **steps**, **actions**, or **results**; reserve **evidence** strictly for verified proof artifacts.
