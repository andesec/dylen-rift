# Stop and separate engagement rate settings

2026-11-17. Approved: user chose “Rates inside Policy + Stop”. Code implemented; runtime/visual behavior unverified. Backend subsequently restarted during `TODO/scope-and-runtime-recovery.md` to load these changes.

Follow-up approved 2026-11-17: redesign the rate UI as a focused form with collapsed request usage, and add a labeled Terminal toggle directly beside Policy. Add `desktop/src/renderer/src/components/RateLimitControl.tsx` to the expected files below. Keep current rate-review behavior and scope/permission enforcement unchanged. These are renderer changes; do not restart the open engagement.

Follow-up implemented: compact count/period form, primary Review change action, collapsed usage with one remaining count, explicit active exceptions/paused and unavailable-budget states, and a header Terminal toggle using existing dock state. Reviewed component props, callback wiring, CSS layout and small-screen rules; no automated/visual checks or model calls. Runtime visual behavior remains unverified.

## Evidence

- `ChatView.tsx` declares `onStopExecution` but neither destructures it nor renders a Stop control. The header hides Stop while planning because the flow does not publish a running execution state for planning.
- `App.tsx::openRateSettings` opens the terminal dock; `TerminalDock.tsx` owns the rate editor. Rate changes are engagement-wide in `DesktopUI::_rate_policy_message`, not terminal settings.
- The ready event requests a workspace snapshot before an engagement is attached. Target setup does not publish a fresh snapshot, and opening rate settings does not request one. The rate component hides its form when that old snapshot reports no engagement.
- Stop sets a flag; research/testing plan generation does not observe it while awaiting a model result.

## Proposed behavior

| Item | Decision/status |
| --- | --- |
| Stop | Show Stop beside Send while planning/running; connect the existing callback. Planning cancellation must close the active request, clear activity/thinking state, and return to the command loop without saving or executing a partial plan. |
| Rate entry | Approved: Policy opens engagement settings with rate controls. Keep full YAML editing available from that view. No separate rate panel or terminal rate editor. |
| Rate state | Refresh after target/session/policy changes and when opening settings. Show the current engagement rate without requiring a terminal job. |
| Terminal | Keep job-specific controls in the terminal; remove the embedded rate editor and rate-settings toggle. |
| Authority | Retain the existing reviewed rate-change path, exact count/period values, audit logging, and enforcement. |

Expected files: `desktop/src/renderer/src/components/ChatView.tsx`, `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/components/TitleBar.tsx`, `desktop/src/renderer/src/components/TerminalDock.tsx`, `desktop/src/renderer/src/index.css`, `app/flow.py`, `app/ui/desktop_bridge.py`, `HOWTO.md` (update the documented control location), this plan, and `agent/notes/14-terminal-ui-handoff.md`. Reuse `RateLimitControl.tsx` rather than duplicating the editor.

Failure paths to inspect: Stop before a planning stream starts, during streaming, or after completion; session switching during cancellation/refresh; opening rate settings without an authorized engagement; canceling or failing native rate review; closing settings without disturbing a composer draft or terminal job.

Verification boundary: source inspection and targeted reasoning; no tests, browser automation, formatting, linting, typechecking, or model calls. Do not restart an active engagement without the user's instruction.

## Outcome and inspection

| Area | Outcome |
| --- | --- |
| Stop | Composer binds the existing callback; the planner publishes running/idle state, cancels and awaits its task on Stop, ends thinking, and returns False at research/testing planning boundaries so callers return to the command loop without persisting a partial plan. |
| Policy | A native HTML dialog hosts the existing rate editor, confirmation path, error state, and an Edit full policy action; keyboard dismissal/focus behavior uses the dialog API. Closing does not change a composer draft or terminal job. |
| Freshness | Backend snapshots refresh on session/policy context changes and settings-open; read-only snapshots no longer require a dispatcher or terminal job. Older session/policy snapshots do not overwrite the current state. |
| Terminal | Removed rate editor, toggle, and rate display; retained job controls and queue. |
| Review | Inspected callback/prop references, task cancellation and cleanup, planner failure paths, session/policy snapshot lifetime, modal lifecycle, existing native rate review and failure events. One lightweight source review covered the complete requested behavior, including the React skill checklist. |
| Not verified | No automated checks, browser/visual checks, model calls, or live cancellation/rate changes. Backend was subsequently restarted during the system DNS recovery; no engagement was rerun. |
