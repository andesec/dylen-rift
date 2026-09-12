# dylen-pt — Plan v2 (Conversational & Collaborative AI Pentesting)

> Derived from `agent/plan.md`, incorporating review decisions (`notes/07-comment-decisions.md`), market grounding (`notes/00-grounding-market.md`, `notes/04-direction.md`), the dual-panel Coach vs. Agent architecture, the unified sequenced event queue with incremental prefix caching, and specialized tool output handling.

---

## Goal

A locally running, console-based penetration testing suite that **performs an authentic penetration test alongside the operator as a collaborative AI partner**, and **teaches methodology through continuous discussion and guidance as it works**.

---

## Product Priorities

1. **Pentesting** — the primary product. It must actually and thoroughly pentest (reconnaissance, vulnerability analysis, exploitation, evidence gathering).
2. **Conversational Collaboration & Teaching** — second. An interactive partnership where the operator and AI can discuss findings, steer the investigation, refine plans, and move fluidly back and forth across phases.
3. **Trust, Evidence, & Reporting** — the foundation that makes findings credible, safe, reproducible, and actionable.

Everything below serves this order.

---

## The Core Distinction: The Discuss Specialist vs. The Agent

A world-class pentesting experience requires an intelligent separation between **strategy/dialogue** and **tactical execution**:

```
┌──────────────────────────────────────────────┬──────────────────────────────────────────────┐
│                  THE AGENT                   │                 THE DISCUSS                  │
│       (The Tool / Execution Engine)          │    (Lead Pentester / Security Specialist)    │
├──────────────────────────────────────────────┼──────────────────────────────────────────────┤
│ • Executes approved plans (shell, HTTP, nmap)│ • Conversation partner, mentor, & strategist │
│ • Enforces fail-closed ScopeGate & safety    │ • Drives onboarding, scoping, & plan debate  │
│ • Runs through WSTG catalog tests in a loop  │ • Answers operator questions in real-time    │
│ • Emits structured execution cards & evidence│ • Explains rationale, attack vectors, & CVEs │
│ • Reports deterministic outcomes (pass/fail) │ • Distinguishes questions from instructions  │
│ • Occupies the Left Panel (50% default width)│ • Occupies the Right Panel (50% default width│
└──────────────────────────────────────────────┴──────────────────────────────────────────────┘
```

---

## The Two-Panel Workspace UI & Interaction Flow

The terminal layout evolves dynamically based on the engagement lifecycle:

### Phase 1: Focused Onboarding & Scoping (Single Panel)
- **View**: A single, clean conversational view centered on dialogue with the **Discuss Specialist**.
- **Activity**: Target gathering, scope confirmation, rules of engagement, and collaborative discussion of the initial research plan.
- **Tone**: Warm, collaborative, and professional.

### Phase 2: Live Execution & Real-Time Mentorship (Two Panels — 50/50 Resizable)
Once the research plan is approved and active execution begins, the UI transitions dynamically into an equal **50% / 50% split layout** with a **resizable divider**:

```
┌──────────────────────────────────────────────┬──────────────────────────────────────────────┐
│            AGENT PANEL (50% default)         │          DISCUSS PANEL (50% default)         │
├──────────────────────────────────────────────┼──────────────────────────────────────────────┤
│ ● WSTG-INFO-02: Fingerprint Web Server       │ ✦ Discuss Analysis & Thought                 │
│   $ curl -sI https://target.internal --max-10│                                              │
│   ● [ok] Status 200 OK                       │ We noticed an Nginx 1.18.0 header returned   │
│     Server: nginx/1.18.0                     │ with PHP-FPM powered backend.                │
│     X-Powered-By: PHP/8.1.2                  │                                              │
│                                              │ While the agent continues checking metafiles │
│ ● WSTG-INFO-03: Review Webserver Metafiles   │ on the left, what would you like to          │
│   $ curl -s https://target.internal/robots   │ prioritize next?                             │
│   ● [ok] Disallow: /admin, /api/v1/internal  │                                              │
│ -------------------------------------------- │ > User: what is info-03?                     │
│ Framework Matrix: [INFO: 4/10] [CONF: 0/12]  │ ✦ WSTG-INFO-03 checks robots, sitemap, and   │
│ [Active: testing /admin for auth bypass...]  │   security.txt for exposed paths.            │
└──────────────────────────────────────────────┴──────────────────────────────────────────────┘
│ > Composer: Type a message or question for the Coach, or /help for shortcuts...             │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

- **50% / 50% Resizable Layout**:
  - Balanced width gives both the execution logs and the strategic discussion equal breathing room.
  - **Resizable**: The split divider can be dragged or adjusted via keyboard shortcuts (`Ctrl+[` / `Ctrl+]` to expand/shrink, or `Ctrl+O` to cycle split ratios like 50/50, 70/30, 30/70, or maximize).

### 1. The Coach as Proxy & Dialogue Engine
- **Unified Bottom Composer**: The keyboard focus remains at the bottom composer. All messages submitted by the operator are directed to the **Coach**.
- **Coach as Proxy**: The Coach acts as the intelligent bridge between the human operator and the Agent:
  - Translates technical output and narrates requirements in user-friendly terms.
  - Takes user guidance (*"retry with cookie auth=1"*, *"focus on /admin"*) and translates it into structured instructions for the Agent.
  - Keeps discussions and strategic decisions cleanly separated from low-level execution logs.
- **Plan Reviews in the Coach Panel**: Plan presentations, reviews, and approvals (`[Approve]`, `[Edit]`, `[Reject]`) happen inside the Coach panel.
- **Agent Approvals & Composer Gating**:
  - When the Agent requires authorization for a specific action (e.g. ScopeGate check, sensitive command), interactive buttons appear (or a dedicated prompt in the Agent panel).
  - While the Agent is awaiting a pending approval, the normal composer is temporarily disabled to prevent conflicting commands until the operator resolves the choice.

### 2. Thought Streaming directly in the Coach Panel
- The model's reasoning tokens (`<thinking>`) stream directly into the **Coach Panel** in real time.
- As the model reasons, the operator sees its thought process immediately on the right.
- Once reasoning completes, the structured turn output is rendered into the appropriate panels:
  - Explanations, rationale, and conversational answers render in the **Coach Panel**.
  - Tool execution cards, shell steps, stdout/stderr, and matrix outcome chips render in the **Agent Panel**.

---

## Offensive Tool Output Handling: Category-Based Strategy

Offensive security tools have vastly different output characteristics. Treating all tools with a single naive approach causes UI freezing or critical information loss. We define five distinct output categories:

```
┌──────────────────────────────────────┬──────────────────────────────────────────────────────────┐
│ Tool Category                        │ Handling & Rendering Strategy in Agent Panel             │
├──────────────────────────────────────┼──────────────────────────────────────────────────────────┤
│ Category A: Single-Shot Inspection   │ Full formatted output in execution card. Syntax-         │
│ (curl -I, whois, dig, openssl)       │ highlighted HTTP headers, DNS records, TLS details.     │
├──────────────────────────────────────┼──────────────────────────────────────────────────────────┤
│ Category B: Network & Port Scanners  │ Live progress spinner during execution; structured port/ │
│ (nmap, masscan)                      │ service summary table on completion; raw XML to disk.    │
├──────────────────────────────────────┼──────────────────────────────────────────────────────────┤
│ Category C: High-Volume Fuzzers      │ Throttle bulk output. Only stream "Hits" (200/301/403);  │
│ (ffuf, dirsearch, gobuster)          │ live progress bar; raw stream piped directly to blob log.│
├──────────────────────────────────────┼──────────────────────────────────────────────────────────┤
│ Category D: Browser Automation       │ Step-by-step action cards (navigate, fill, click);       │
│ (Playwright, Chromium)               │ network traffic captured; screenshot thumbnails linked.  │
├──────────────────────────────────────┼──────────────────────────────────────────────────────────┤
│ Category E: Exploitation & PoCs      │ Payload variation diffs; confirmed vulnerabilities spawn │
│ (sqlmap, auth bypass scripts)        │ prominent Finding Cards with evidence hashes & WSTG refs.│
└──────────────────────────────────────┴──────────────────────────────────────────────────────────┘
```

1. **Category A: Deterministic Single-Shot Tools (`curl -I`, `whois`, `dig`, `openssl`)**:
   - Short duration, high signal-to-noise ratio (10–50 lines).
   - Rendered in full inside the Agent card with syntax highlighting.
2. **Category B: Structured Network & Port Scanners (`nmap`, `masscan`)**:
   - Long running (15s to 3m).
   - Show a compact status spinner during execution. When finished, parse the XML into a structured table of open ports, services, and versions. Raw output is saved to the session blob store.
3. **Category C: High-Volume Fuzzers (`ffuf`, `dirsearch`, `gobuster`)**:
   - Extremely noisy (10,000+ requests, megabytes of 404 text).
   - **Throttled Stream**: Only "Hits" (interesting HTTP status codes like 200, 301, 401, 403, or unusual body lengths) are emitted as micro-cards in the Agent panel.
   - Display a compact progress bar: `[====================>  ] 14,230 / 20,000 reqs · 6 hits found`.
   - The full raw stdout stream is piped directly to a content-addressed log file on disk to prevent terminal memory overflow.
4. **Category D: Browser Automation (`Playwright`)**:
   - Action cards describe browser interactions (`Navigated to /login`, `Filled #username`, `Clicked #submit`).
   - Network requests are recorded in the background, and DOM snapshots or screenshots are saved as evidence blobs.
5. **Category E: Exploitation & PoC Verification (`sqlmap`, manual payload probes)**:
   - Output shows payload diffs and server reflection.
   - Upon confirmation of an issue, spawns a prominent **Finding Card** in the Agent panel with severity, WSTG ID, and evidence link, while the Coach synthesizes the impact on the right.

### Future Evolution: Model-Directed Observation Filtering
While the 5 categories handle standard CLI tool patterns, the system is architected to allow the model itself to dictate what it wants to see:
- Action schemas will support an optional `output_filter` spec (e.g. `regex`, `grep`, `tail_lines`, `http_status_codes`).
- The model can state: *"Run this command, but in the observation only return lines matching `r'(token|api_key|error|vulnerable)'`."*
- The harness executes the command, saves the full raw stdout/stderr to the content-addressed blob store on disk for forensic reproducibility, and feeds only the requested extraction back into the prompt context.
- This gives the model explicit control over its token budget and attention focus without losing evidence integrity.

---

## Sequenced Event Queue & Incremental Prefix Caching

To ensure versatility across all operational situations without brittle edge cases or state fragmentation, the engine implements a **Unified Sequenced Event Queue** with **Incremental Cache Prefix Expansion**:

```
                               ┌────────────────────────┐
   User Message / Question ───▶│                        │
                               │  SEQUENCED EVENT QUEUE │──▶ Unified Model Turn ──▶ Dual Output Router
   Tool Execution Result   ───▶│  (Monotonic History)   │                           ├──▶ Coach Panel (50% default)
                               └────────────────────────┘                           └──▶ Agent Panel (50% default)
```

### 1. Unified Monotonic Context & Prefix Cache Affinity
- Instead of maintaining two divergent model contexts (which causes split-brain state and destroys cache affinity), all events flow into a **single, monotonic message history**.
- A stable system prompt prefix (`system.md` + methodology) is anchored at the start.
- Turns are appended monotonically using the provider session key (`x-opencode-session`), guaranteeing consistent cache hits (5–120× cheaper, ultra-low latency).

### 2. Event Sequencing & Turn Concurrency
The event loop pulls from the queue and handles concurrent situations deterministically:

- **Scenario A: Turn Batching (Tool Result Ready + User Question Arrives)**
  - If a tool completes its execution around the same time the user asks the Coach a question, both events are batched into the same model turn.
  - The model receives both the observation and the question, emitting:
    - **`coach`**: Answers the user's question, contextualized by the fresh observation.
    - **`agent`**: Decides the next tactical action or test outcome.
  - The router updates both panels simultaneously.

- **Scenario B: Concurrent Q&A During Long-Running Tools**
  - If the Agent is executing a long command (e.g. 30s `nmap` scan or directory fuzz) and the user chats with the Coach:
    - The user message is dispatched to the model with the current context.
    - The model streams thinking and Coach response to the Right Panel immediately.
    - The Q&A is appended to the unified history.
    - When the background tool completes, its result is appended to the history as the next turn, triggering the Agent's next tactical step.
    - Neither blocks the other; cache affinity remains unbroken.

- **Scenario C: Actionable Instructions & Plan Steering**
  - If the user provides a directive (*"retry that with -k"*, *"stop and focus on /admin"*, *"skip to auth tests"*):
    - The model receives the directive.
    - **`coach`**: Confirms intent and explains the pivot (*"Understood. Retrying with SSL verification bypassed..."*).
    - **`agent`**: Emits the modified action or triggers plan adjustment.
    - The execution loop adapts in real time.

---

## Unified Turn Schema & Dual-Stream Output Distribution

The model returns a structured `UnifiedTurn` that routes content to the appropriate panels:

```python
class CoachTurnOutput(BaseModel):
    say: str = Field(description="Conversational narrative, teaching, explanation, or response to user questions.")
    intent: Literal["chat", "instruction_acknowledged", "debrief"] = "chat"

class AgentTurnOutput(BaseModel):
    action: Action = Field(description="Concrete action for the tool layer: ShellAction, RecordTestAction, FindingAction, FinishAction, or None.")
    target_panel_summary: str | None = Field(default=None, description="Short summary for the Agent panel status/cards.")

class UnifiedTurn(BaseModel):
    coach: CoachTurnOutput | None = None
    agent: AgentTurnOutput | None = None
```

- **`AgentSink`**: Consumes `agent` output and updates the Left Panel (tool cards, stdout/stderr, matrix updates).
- **`CoachSink`**: Consumes `coach` output and streams markdown to the Right Panel.

---

## Key Paradigms: What Changed from Plan v1

| Area | Plan v1 (Initial Formulation) | Plan v2 (Conversational & Collaborative) |
|---|---|---|
| **Interaction Model** | Sequential batch pipeline (`onboard → research → test → exit loop`). | **Continuous Conversational Workspace**. The terminal is an ongoing dialogue with the Coach alongside live Agent execution. |
| **UI Layout** | Single flat transcript with numbered option dumps. | **Dynamic Dual-Panel Layout**. Single-pane for onboarding, 50/50 resizable split for live testing. |
| **Mentorship** | Static cards / detached slash command. | **Live Right-Side Coach**. Real-time side-channel Q&A that answers questions without stalling the run. |
| **Intent & Queue**| Single input reader treating non-slash input as errors. | **Sequenced Event Queue**. Batches concurrent events; separates Q&A from instructions while preserving unified context. |
| **Prefix Caching**| Static prefix only. | **Monotonic Incremental Expansion**. Unified history ensures cache hits across both Coach Q&A and Agent steps. |
| **Tool Outputs** | Naive stdout dumping / raw text truncations. | **Categorized Output Strategy** + future Model-Directed Observation Filtering. |
| **Phase Flow** | Rigid, one-way railroad tracks. | **Bidirectional & Iterative**. Operators can move back and forth: recon ⇄ testing ⇄ deep-dive ⇄ debrief. |
| **Plan-First Rule** | Interpreted as rigid execution batches blocking user chat. | **Safety & Visibility Gate**. Plans are required before firing active probes, but are iteratively co-designed with the operator. |

---

## Locked Architectural Decisions

| Decision | Choice | Rationale |
|---|---|---|
| **Stack** | Python 3.12+, `uv`, **PydanticAI**, Rich + Textual, **SQLAlchemy async + Postgres**, **Playwright** | High-concurrency async, robust schemas, solid terminal styling, real browser automation. |
| **Runtime** | **Docker-first** (`docker-compose` runs app, watchable browser with noVNC, and Postgres) | Zero per-OS tool installation pain; isolated environment for offensive tooling. |
| **Core Architecture** | **Dual-Role Collaboration**: Coach (mentor/dialogue) + Agent (executor/tool harness) | Unifies natural language conversation with structured, verifiable plan execution. |
| **Event Model** | **Unified Sequenced Event Queue** with monotonic prefix-cached context | Eliminates split-brain state, maximizes cache affinity, and handles concurrency cleanly. |
| **Output Pipeline** | **5-Tier Output Categorization** + **Model-Directed Filtering** | Prevents UI freezing from high-volume fuzzers while preserving full forensic evidence on disk. |
| **Autonomy** | `interactive` (default, human-in-the-loop) + `auto` (budget-bounded); both **plan-first** | Interactive-first optimizes learning and tactical precision; auto allows bounded unattended runs. |
| **Scope & Safety** | Deterministic, fail-closed **ScopeGate outside the model** | Default deny. Model refusals/hallucinations cannot bypass authorization. Applies to shell, HTTP, and browser. |
| **Permissions** | `ask` / `auto` / `configured` rules engine, separate from autonomy | Operator chooses granularity of execution approval; sensitive/destructive actions always gated. |
| **Providers** | **OpenCode Go primary**; Zen + PydanticAI-native + local secondary; **prefix caching first-class** | High cost-efficiency ($10/mo Go, prompt caching 5–120× cheaper with `x-opencode-session`); operator picks model. |
| **Frameworks** | **OWASP WSTG (v5 dev + v4.2)** + OWASP Top 10/ASVS + **MITRE ATT&CK / ATLAS** | Authoritative industry coverage; machine-readable scenario tracking; ATLAS for AI attack surfaces. |
| **Evidence & Coverage** | `EvidenceRecord` (hashes + blobs) & `CoverageRecord` (WSTG scenario states) | Solves false-negative visibility; separates deterministic observations from model prose; replayable proof. |
| **Storage** | Postgres for relational state; content-addressed (sha256) filesystem for raw captures/blobs | Scalable, resilient querying with efficient immutable blob storage. |

---

## Implementation Milestones (Realigned)

| Milestone | Focus | Key Deliverables |
|---|---|---|
| **M0 — Runtime & Provider Core** | Foundation | uv, Docker Compose, Postgres, OpenCode Go provider routing, prefix caching (`x-opencode-session`), Textual shell, `/model`, `/usage`. |
| **M1 — Conversational Workspace & Dual-Panel UI** | Core Interaction | **Coach & Agent dual-role architecture**, 50/50 resizable dual-panel layout, sequenced event queue, thought streaming, ScopeGate, permission engine. |
| **M2 — Plan-First Recon & WSTG Testing** | Methodology Execution | Guided research planner, guided test planner (WSTG v4.2/v5), categorized tool output engine (inspections, scanners, fuzzers), live Coach commentary, section-based coverage matrix. |
| **M3 — Browser, Skills, & Deep Exploit** | Breadth & Playbooks | Chrome-emulating HTTP, Playwright browser tool, Agent Skills loader (`SKILL.md`), concurrent `/coach` Q&A stream, finding evidence bundles. |
| **M4 — Reporting & Findings Engine** | Deliverables | Professional Markdown/PDF report generation, executive summary, coverage appendix, reproduction bundles. |
| **M5 — Web Surface & Enterprise Hardening** | Scaling | FastAPI event backend, web dashboard / replay surface, team collaboration, stealth hardening. |

---

## Verification & Dogfooding

- **Sequenced Queue Verification**:
  - Simulate Case 1: Fire tool completion + user chat at the same instant; verify single batched turn with responses routed to both panels.
  - Simulate Case 2: Fire user chat during a 5-second sleep tool; verify Coach answers immediately on the right with thought streaming, and tool finishes cleanly on the left.
  - Simulate Case 3: Submit instruction mid-run; verify Coach acknowledges and Agent adapts command.
- **Categorized Output Verification**:
  - Fuzzer test: Run high-volume simulated fuzzer (10,000 lines); assert UI remains responsive at 60fps, only hits appear in Agent panel, and raw log is preserved on disk.
- **Cache Hit Verification**:
  - Assert that consecutive turns with batched events maintain high cache hit ratio via `/usage`.
