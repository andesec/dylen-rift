# Product review fixes

Approved 18 November 2026. Source findings and references are in the [product review](../agent/notes/15-product-review.md).

| Issue | Approved behavior and expected files |
|---|---|
| Secret replies | Preserve backend prompt secrecy across both desktop reply routes. Preserve ordinary replies and replay. Leave historical transcripts untouched. `app/ui/desktop_bridge.py` |
| Report accuracy | Use recorded activity and outcomes to describe testing progress. Cite each finding's saved evidence IDs in the Markdown export. `app/flow.py` |
| Resume status | Report outcome counts independently of the resume queue. Preserve stored outcomes and retry behavior. `app/flow.py` |
| Terminal handoff | Surface the existing failure on the affected live job and expose its existing Take control and Stop actions. Keep approval and ownership rules. Autonomous continuation remains unresolved. `app/agent/executor.py`, `app/runtime/execution.py`, `desktop/src/renderer/src/types.ts`, `desktop/src/renderer/src/hooks/useTerminalWorkspace.ts`, `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/components/TerminalDock.tsx` |
| Drafts | Preserve ordinary drafts in memory by session across Conversation and Coverage. Clear on submission. Keep masked inputs local to their prompts. `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/components/ChatView.tsx` |
| Usage | Account for finished calls once in saved and live totals while honoring Pause and Stop. `app/flow.py`, `app/agent/executor.py` |

Review by source inspection and final diff only. Inspect ID-less and explicit desktop replies, scope-only and incomplete reports, terminal ownership and exit races, session and prompt changes, and completed versus interrupted usage. No runtime verification.

## Implementation outcome

| Issue | Source review outcome |
|---|---|
| Secret replies | Both reply routes still resolve the pending request. Only ordinary prompt replies are written to chat history. Older transcripts may contain saved secrets. |
| Report accuracy | Saved outcomes and phase-tagged evidence inform the summary. The finding export lists its evidence IDs and uses the severity field present on the saved finding. |
| Resume status | Session reopen and an empty direct resume queue use the same outcome summary. Queue membership and retry handling follow the existing code. |
| Terminal handoff | Existing failure exits send the live job's handoff status through the terminal channel. Desktop selects the affected job in the active session and shows the existing operator controls. A quiet terminal does not establish that a program is prompting. Autonomous continuation remains unresolved. |
| Drafts | Session-keyed ordinary drafts survive view changes and clear on send. Masked text stays local to the active prompt. |
| Usage | Policy proposal and completed run usage is saved and counted live once. The Pause and Stop paths leave the completed output unapplied. |

## Approved follow-up

| Issue | Change and expected files |
|---|---|
| Table privacy | Render Rich output into an in-memory stream before the desktop bridge redacts and sends it. Preserve the table width, plain-text format, and Electron log handling. `app/ui/desktop_bridge.py` |
| Stop state | Carry the explicit Pause or Stop result across the matrix boundary. Stop takes precedence when both are pending and ends the pass in idle. Keep saved outcomes and keep the remaining queue for a paused pass. `app/agent/executor.py`, `app/flow.py` |
| Coverage counts | Count pass, fail, and not applicable as finished. Keep blocked, error, skipped, and pending distinct in live progress, end-of-pass summaries, resume, and coach context. Preserve execution and retry selection. `app/agent/executor.py`, `app/flow.py` |

Verify the diff and read the affected paths, including nested tables, interruptions before/during/after a check, and saved versus new outcomes. No tests or live verification.

Source review outcome. Rich formatting writes to memory before the existing redaction and send. The matrix preserves Pause and Stop separately, including Stop during the final coverage update. Coverage summaries share one set of finished outcomes and list the other categories separately. Stored outcomes, scope, and execution selection are preserved.
