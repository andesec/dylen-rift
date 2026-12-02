# Desktop Architecture Cleanup & Live Reliability Plan

Date: 2026-12-02  
Status: Proposed — approved to hand to Grok for sequential implementation

## Goal

Complete the transition of **Dylen Rift** into a clean, maintainable **Desktop-only** architecture and fix the remaining live-session reliability and status-accuracy bugs, without weakening ScopeGate, native OS approval dialogs (`trusted_decision_request`), audit logging, or secret redaction:

1. **Retire the legacy Textual TUI & strip Rich from the backend** (~2,200+ lines removed).
2. **Split `app/flow.py` (~3,700 lines) into focused, cohesive modules** (`app/reporting.py`, `app/presentation.py`, `app/session_replay.py`).
3. **Fix live session reliability & status accuracy** (1-click backend restart & stale-prompt cleanup on `engine_exit`/`CONFIG_ERROR`, fix `_refresh_status()` wiping coverage to `"cov —"`, live usage updates mid-matrix, clean session-switch terminal state, and valid ARIA on the TitleBar `Tools` menu).

---

## Decisions & Outcome Ledger

| # | Decision | Status | Implemented | Verified |
|---|---|---|---|---|
| D1 | Preserve ScopeGate, permission engine, audit logging, redaction, and native OS approval dialogs (`trusted_decision_request`) untouched | Agreed | — | — |
| D2 | Delete legacy Textual TUI files (`app/ui/{app,screens,composer,choice,palette,theme}.py`), remove `textual` and `rich` dependencies, boot Desktop bridge directly in `app/__main__.py`, and strip Rich renderables & `hasattr(self.ui, ...)` branches from `app/flow.py` and `app/ui/desktop_bridge.py` | Implemented in code | Yes | Not yet |
| D3 | Extract reporting (`app/reporting.py`), Markdown/plan presentation (`app/presentation.py`), and audit/legacy replay (`app/session_replay.py`) out of `app/flow.py` | Implemented in code | Yes | Not yet |
| D4 | Add recoverable `engine_exit` / `CONFIG_ERROR` handling with stale pending-state cleanup and a 1-click "Restart engine" action in `desktop/src/main/pythonBridge.ts` and `desktop/src/renderer/src/App.tsx` | Implemented in code | Yes | Not yet |
| D5 | Fix `_refresh_status()` wiping `status.coverage` back to `"cov —"`, update live `usage` after each framework test in `app/agent/executor.py`, reset `terminalOpen` and `announcedTerminalHandoffs` on `session_resumed`, and fix ARIA on `TitleBar.tsx` `Tools` menu | Implemented in code | Yes | Not yet |

---

## Item 1: Retire Textual TUI & Strip Rich from the Backend

### Proposed Behavior
1. **Delete legacy Textual TUI modules:**
   - Remove `app/ui/app.py`, `app/ui/screens.py`, `app/ui/composer.py`, `app/ui/choice.py`, `app/ui/palette.py`, `app/ui/theme.py`.
2. **Simplify `app/__main__.py`:**
   - Always boot `run_desktop_flow(runtime)` directly (emit JSON error events on `ConfigError` / `DatabaseUnavailableError` without branching on `--desktop` vs Textual).
3. **Strip Rich and dual-UI branching from `app/ui/base.py`, `app/ui/desktop_bridge.py`, and `app/flow.py`:**
   - Update `app/ui/base.py` so the `UI` protocol reflects the Desktop surface (plain text/Markdown `write`, `emit`, `request_trusted_action_decision`, `request_trusted_policy_decision`).
   - Remove `from rich...`, `_serialize_renderable()`, and `self.markdown_tables = True` from `app/ui/desktop_bridge.py`; accept strings directly in `write()`.
   - Remove `from rich...`, `from app.ui import palette`, `from app.ui.choice import select_option`, `_present_structured`, `_uses_markdown_tables`, `_resume_panel`, `_scope_panel`, `_usage_table`, `_help_table`, and all `hasattr(self.ui, ...)` checks from `app/flow.py`.
   - Convert all remaining Rich `Text(...)`, `Panel(...)`, and `Table(...)` outputs in `app/flow.py` (including `/sessions`, `/permissions`, `/report`, and status/warning/error notices) to clean strings or GFM Markdown via `self.ui.write(...)` / `self.ui.write_markdown(...)`.
   - Update `app/flow.py` `render_status()` summary line to pass `summary` directly to `self.ui.write_markdown(summary)` instead of `_md_cell(summary)`.
4. **Clean up project dependencies, Makefile, and docs:**
   - Remove `rich` and `textual` from `pyproject.toml`.
   - Remove `cli` and `tui` targets from `Makefile` (keep `dev`, `run`, `up`, `app`, etc.).
   - Update `README.md`, `AGENTS.md`, and `agent/plan.md` to remove references to the legacy Textual TUI / `make cli` / Rich + Textual stack.

### Expected Files
- Delete: `app/ui/app.py`, `app/ui/screens.py`, `app/ui/composer.py`, `app/ui/choice.py`, `app/ui/palette.py`, `app/ui/theme.py`
- Edit: `app/__main__.py`, `app/ui/base.py`, `app/ui/desktop_bridge.py`, `app/flow.py`, `pyproject.toml`, `Makefile`, `README.md`, `AGENTS.md`, `agent/plan.md`

### Meaningful Failure Paths
- Any leftover import of `rich`, `textual`, or deleted `app.ui.*` modules would break startup immediately; verify via codebase-wide grep after edits.
- Ensure `confirm_authorization` and `collect_scope` in `app/engagement/onboarding.py` still work cleanly when `write=self.ui.write` receives plain strings.

---

## Item 2: Split `app/flow.py` into Focused Modules

### Proposed Behavior
Extract three self-contained, cohesive subsystems out of `app/flow.py` while keeping `EngagementFlow` as the single session coordinator and preserving all public signatures and behavior:

1. **`app/presentation.py` (Plan & Markdown formatting):**
   - Move `_md_cell`, `_md_table`, `_scope_kind_label`, `_scope_markdown`, `_usage_rows`, `_usage_markdown`, `_HELP_ROWS`, `_help_markdown`, `_format_test_outcomes`, `_format_step_command`, `_step_tool_name`, `_plan_document`, `_bullet_list`, `_session_label`, `_plan_progress`, and the Markdown builders for `/calls`, `/sessions`, `/permissions`, and `/status` (matrix + coverage).
2. **`app/reporting.py` (Pentest report generation):**
   - Move the Markdown report builder and file-writing logic out of `EngagementFlow._handle_report()` into a pure/focused helper (`build_report_markdown(...)` + `write_report_file(...)`), so `_handle_report()` only gathers repository data, calls `app/reporting.py`, and notifies the UI.
3. **`app/session_replay.py` (Audit extraction & history reconstruction):**
   - Move `_extract_user_message_from_audit`, `_say_from_audit_value`, `_extract_say_from_audit`, and the session history reconstruction helper (`reconstruct_session_history(...)`) out of `app/flow.py`.

### Expected Files
- Create: `app/presentation.py`, `app/reporting.py`, `app/session_replay.py`
- Edit: `app/flow.py`

### Meaningful Failure Paths
- Circular imports between `app/flow.py` and the new modules: keep `app/presentation.py`, `app/reporting.py`, and `app/session_replay.py` free of any import from `app/flow.py` (pass data/dataclasses or `UsageTracker` protocols/fields cleanly).
- Every dynamic value rendered into Markdown tables or reports must continue to pass through `redact()` and pipe/newline escaping.

---

## Item 3: Fix Live Session Reliability & Status Accuracy

### Proposed Behavior
1. **Recoverable backend disconnects & `CONFIG_ERROR` (`desktop/src/main/pythonBridge.ts`, `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/index.css`):**
   - In `PythonBridge`, track `configErrorMessage: string | null` when `parsed.event === 'error' && parsed.data?.code === 'CONFIG_ERROR'` and include `reason: 'CONFIG_ERROR'` + `message` in the emitted `engine_exit` event (matching the existing `DB_UNAVAILABLE` pattern).
   - In `App.tsx`, on `engine_exit`:
     - Always clear stale interactive state (`setPendingPrompt(null)`, `setPendingChoice(null)`, `setApprovalContext(null)`, `setPendingSelectList(null)`, `setPendingEdit(null)`).
     - Track an `engineDisconnected` banner state (with reason/message) and render a clean inline recovery bar with a **"Restart engine"** button calling `window.dylen?.sendToEngine({ type: 'restart_engine', instance_id: rendererInstanceId })` (user-triggered only — never auto-restarting in a loop).
     - Clear `engineDisconnected` when `session_ready` or `session_resumed` arrives.
2. **Fix live coverage wipes & mid-matrix usage updates (`app/flow.py`, `app/agent/executor.py`):**
   - In `app/flow.py` (`EngagementFlow`), cache `self._coverage_summary: str = "cov —"` in `_reset_session_state()`, update it whenever `coverage` is passed to `_refresh_status()` or when `_publish_coverage_matrix()` computes catalog outcomes, and emit `self._coverage_summary` instead of overwriting with `"cov —"` on unrelated refreshes.
   - In `app/agent/executor.py` (`_run_single_test`), after `usage_tracker.record(result.usage)` (when `usage_tracker` has a `summary()` method), call `ui.set_status(usage=usage_tracker.summary())` so token/cache totals update live during multi-test matrix runs.
3. **Clean session-switch state & TitleBar ARIA polish (`desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/components/TitleBar.tsx`, `desktop/src/renderer/src/index.css`):**
   - On `session_resumed` in `App.tsx`, reset `announcedTerminalHandoffs.current.clear()`, `setTerminalOpen(false)`, and `setSelectedTerminalJobId(null)`.
   - In `TitleBar.tsx` and `index.css`, replace `aria-pressed={terminalOpen}` on the `Tools` menu trigger with `data-terminal-open={terminalOpen || undefined}` (`.header-policy[data-terminal-open="true"]`), and change the `Terminal` menu item from `role="menuitem" aria-pressed={terminalOpen}` to `role="menuitemcheckbox" aria-checked={terminalOpen}` (`.tools-menu button[aria-checked="true"]`).

### Expected Files
- `desktop/src/main/pythonBridge.ts`
- `desktop/src/renderer/src/App.tsx`
- `desktop/src/renderer/src/components/TitleBar.tsx`
- `desktop/src/renderer/src/index.css`
- `app/flow.py`
- `app/agent/executor.py`

### Meaningful Failure Paths
- Never auto-restart the backend on `engine_exit` (prevents infinite crash loops on bad config); restart only when the operator clicks **"Restart engine"**.
- `engine_exit` with `DB_UNAVAILABLE` must keep the existing full-screen PostgreSQL recovery view untouched.

---

## Verification Boundaries

- **Code verification:** Static inspection + grep for leftover `rich`/`textual`/`app.ui.*` imports, circular import check, redaction check, and ARIA check.
- **Not run unless explicitly requested:** `make lint`, `make typecheck`, `make test`, live Electron launches, Docker runtime checks, or live model API calls.
- **Live user verification after implementation:** Run `make dev`, confirm clean Desktop startup, test `/status`, `/sessions`, `/permissions`, `/report`, verify live coverage/usage updates during a Juice Shop slice, switch sessions, and confirm `Tools` menu + `engine_exit` recovery.
