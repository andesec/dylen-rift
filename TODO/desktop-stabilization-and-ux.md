# Desktop Stabilization, Desktop-First Alignment & Learning UX Plan

Date: 2026-12-02  
Status: Proposed — awaiting approval to implement

## Goal

Make **Dylen Rift** immediately reliable and pleasant to use as a **Desktop pentesting and learning app** by executing three focused, high-leverage changes without weakening ScopeGate, native OS approval boundaries, audit logging, or secret redaction:

1. **Fix live crashes and chat lag** in the active run loop.
2. **Commit officially to Desktop-first** (docs, single source of truth for models, and clean Markdown tables instead of squished Rich ASCII output in Desktop chat).
3. **Declutter the Desktop workspace around the learning loop** (quiet background terminal dock, compact secondary tools menu, and Learning mode as the default for new sessions).

---

## Decisions & Outcome Ledger

| # | Decision | Status | Implemented | Verified |
|---|---|---|---|---|
| D1 | Keep native OS approval dialogs (`trusted_decision_request`) untouched as the main-process security boundary | Agreed | — | — |
| D2 | Fix `_render_matrix()` `NameError`, `drive_terminal_job()` crash, thinking stream O(n²) IPC flood, and expanded-by-default `Thoughts` blocks | Implemented in code; live behavior unverified | Yes | Not yet |
| D3 | Declare Desktop (Electron + React) as the primary surface in `README.md`, `AGENTS.md`, and `agent/plan.md`; mark Textual TUI as legacy/secondary | Implemented in code; live behavior unverified | Yes | Not yet |
| D4 | Make `app/providers/catalog.py` the single source of truth for model metadata and reasoning ladders; remove duplicate catalogs in `desktop_bridge.py` and `App.tsx` | Implemented in code; live behavior unverified | Yes | Not yet |
| D5 | Render `/status`, `/usage`, `/scope`, `/help`, and `/calls` as clean Markdown in Desktop mode instead of 120-column Rich ASCII tables | Implemented in code; live behavior unverified | Yes | Not yet |
| D6 | Stop auto-opening `TerminalDock` on routine live jobs (auto-open only on genuine `manualHandoff`); group `Policy`, `Terminal`, and `Files` under a compact TitleBar menu; default new sessions to `experience = "learning"` | Implemented in code; live behavior unverified | Yes | Not yet |

---

## Change 1: Fix Live Crashes & Chat Lag

### Proposed Behavior
1. **Fix `/status` matrix crash (`app/flow.py`):**
   - In `_render_matrix()`, unpack `framework, version, catalog = await self._testing_framework_catalog()` instead of `_, _, catalog` so `Framework matrix — {framework} v{version}` no longer raises `NameError`.
2. **Fix terminal continuation crash (`app/agent/executor.py`):**
   - In `drive_terminal_job()`, replace `result.messages` with `sanitize_history(result.all_messages()) or []` and fix the `record_usage()` call to `await record_usage(deps.repositories, deps.session_id, result.usage)` matching `app/agent/deps.py`.
3. **Throttle reasoning stream IPC (`app/ui/desktop_bridge.py`):**
   - In `DesktopUI.append_thinking()`, accumulate chunks in memory and emit a redacted `thinking_chunk` snapshot at most once every `100ms` (with a final flush in `end_thinking()`), eliminating per-token O(n²) string joins, regex redaction passes, and React state re-renders.
4. **Default completed `Thoughts` blocks to collapsed (`desktop/src/renderer/src/components/ChatView.tsx`):**
   - Change `const thinkingOpen = openThinkingMap[message.id] ?? true;` to `const thinkingOpen = openThinkingMap[message.id] ?? !message.text;` so reasoning stays visible while streaming/pending and collapses automatically once the reply arrives (matching the existing code comment).

### Expected Files
- `app/flow.py`
- `app/agent/executor.py`
- `app/ui/desktop_bridge.py`
- `desktop/src/renderer/src/components/ChatView.tsx`

### Meaningful Failure Paths
- If a thinking stream finishes within `< 100ms`, `end_thinking()` must flush the final redacted snapshot before emitting `thinking_end` so short thoughts are never dropped.
- If `drive_terminal_job()` encounters a genuine provider/network error, it should still log the error and hand off cleanly to the operator without masking the failure.

---

## Change 2: Commit to Desktop-First & Single Source of Truth

### Proposed Behavior
1. **Update canonical docs and guardrails (`README.md`, `AGENTS.md`, `agent/plan.md`):**
   - State clearly that Dylen Rift is a **Desktop application (Electron + React frontend over a Python backend)**, with `make dev` launching the desktop app and `make cli` launching the legacy Textual terminal UI.
   - Align the architecture summary and invariants in `AGENTS.md` and `agent/plan.md` with Desktop-first ownership.
2. **Unify the model catalog (`app/providers/catalog.py`, `app/ui/desktop_bridge.py`, `desktop/src/renderer/src/App.tsx`):**
   - Add `display_name: str`, `reasoning_levels: tuple[str, ...]`, and `default_reasoning: str` to `ModelInfo` in `app/providers/catalog.py` (matching the exact supported ladders in `app/providers/thinking.py`).
   - Build `models_list` in `DesktopUI.emit_catalogs()` directly from `MODEL_CATALOG.values()`.
   - Remove the hardcoded 7-model fallback array in `App.tsx` (initialize `models` to `[]` and populate from `models_catalog`).
3. **Render structured commands cleanly in Desktop chat (`app/flow.py`, `app/ui/desktop_bridge.py`):**
   - For `/usage`, `/help`, `/scope`, `/status`, and `/calls`, emit clean GitHub-Flavored Markdown tables/blocks when presenting on the Desktop UI (which already renders GFM via `remark-gfm`) instead of flattening Rich `Table`/`Panel` objects to 120-column ASCII text. Keep Rich renderables intact if the legacy Textual TUI is used.

### Expected Files
- `README.md`
- `AGENTS.md`
- `agent/plan.md`
- `app/providers/catalog.py`
- `app/ui/desktop_bridge.py`
- `app/flow.py`
- `desktop/src/renderer/src/App.tsx`

### Meaningful Failure Paths
- If `App.tsx` renders before `models_catalog` arrives from the backend, `ModelPickerPopover` must gracefully display the current `status.model` string and show an empty/loading state without crashing on undefined model entries.
- Any Markdown table cell rendered from session/target data must escape `|` and newlines and pass through `redact()` so user/target data cannot break table layout or leak secrets.

---

## Change 3: Declutter the Desktop Workspace Around "Run & Learn"

### Proposed Behavior
1. **Keep the Terminal Dock quiet by default (`desktop/src/renderer/src/App.tsx`):**
   - Remove automatic `setTerminalOpen(true)` whenever a routine background job enters `preparing`/`running`.
   - Keep automatic opening **only** when `job.state === 'running' && job.manualHandoff` (when the user genuinely needs to take control), or when the user explicitly opens Terminal / clicks an Activity item's terminal link.
2. **Group secondary tools in the TitleBar (`desktop/src/renderer/src/components/TitleBar.tsx`, `desktop/src/renderer/src/styles/` if needed):**
   - Consolidate `Policy`, `Terminal`, and `Files` into a single compact `Tools` menu button in the TitleBar (keeping accessible labels, keyboard Escape/outside-click close, and active indicators when Terminal is open or Policy is unavailable).
   - Keep primary session controls (`Now`, `Stop`, `Learning / Professional`, and Split View) directly visible.
3. **Default new sessions to Learning mode (`app/flow.py`):**
   - Set `self.experience = "learning"` in `EngagementFlow._reset_session_state()` so new sessions narrate step objectives and expected signals out of the box, while preserving persisted `session.experience` on session resume and allowing instant switching via the TitleBar toggle.

### Expected Files
- `desktop/src/renderer/src/App.tsx`
- `desktop/src/renderer/src/components/TitleBar.tsx`
- `app/flow.py`
- *(If styling for the compact `Tools` dropdown needs a small CSS rule, confirm the exact stylesheet file before editing.)*

### Meaningful Failure Paths
- If a running command hits `manualHandoff` while the user is on the `Coverage` tab, the app must still switch to `chat`, select that job, and open `TerminalDock` so the user never misses a required handoff.
- Resumed sessions created in `professional` mode must keep their stored `professional` setting rather than being overwritten by the new-session `learning` default.

---

## Verification Boundaries

- **Code verification (this pass):** Inspect all edited files for syntax, imports, type consistency, redaction coverage, and edge cases across Python and TypeScript.
- **Not run unless explicitly requested:** `make lint`, `make typecheck`, `make test`, live Electron launches, Docker runtime verification, or live model API calls.
- **What remains for live user verification after implementation:** Launching `make dev`, starting a fresh session against Juice Shop, confirming Learning mode narration, collapsed `Thoughts`, clean `/status` & `/usage` tables, single-catalog model switching, quiet `TerminalDock`, and native OS approval dialogs.
