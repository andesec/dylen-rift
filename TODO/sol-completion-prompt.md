Finish the existing Dylen PT terminal/rate-control implementation. Do not restart it, redesign the architecture, or expand the feature. This replaces your earlier open-ended implementation/handoff instructions for this completion pass; existing safety requirements remain.

Repository: /Users/nd/dev/andesec/dylen-pt

Read AGENTS.md, the current sections of agent/notes/13-terminal-runtime-handoff.md and 14-terminal-ui-handoff.md, and section 12 of TODO/terminal-and-engagement-rate-control.html. Inspect current code before deciding something is missing. Preserve all existing work, including Terra's. No subagents, other chats, reset, stash, commit, push or deployment.

Use the already-approved conservative pacing: one upstream exchange at a time, then the configured interval. Do not return to the superseded concurrent/final-send design. This is an implementation instruction; do not ask for blanket permission to begin again.

FIRST: replace your broad remaining-work narrative with one finite completion table in note 13. Each row must name a required behavior, its current code location, whether code is missing, behavior is failing, or verification is unrun, and its exact completion evidence. Include the missing acceptance-report workflow, real worker lifecycle, browser/TCP/exports, required protocol coverage, local-target/trust flow, evidence/accounting, renderer-contract gaps and source/generated-file consistency. Already completed work stays completed unless a concrete defect invalidates it. Do not add optional improvements.

THEN CLOSE THE TABLE IN THIS ORDER:

1. Complete the acceptance workflow. The runtime currently consumes verification.json without a report-producing workflow. Use the existing disposable fixture as the starting point for a constrained local harness that exercises the actual production runtime and records real results. Keep normal target execution fail-closed. Do not hand-write passing labels, bypass scope/isolation, or treat the gateway-only fixture as proof of the real worker/browser paths.
2. Close one complete production flow: approved command/script, actual worker, scoped HTTPS through the shared pacer, live terminal output, approved input, stop/cancellation, and persisted result/evidence. Use only separately authorized isolated verification. Make this flow work before adding more infrastructure.
3. Complete the remaining required rows using the existing architecture. Previously agreed exclusions, such as arbitrary raw scanning, remain excluded. Do not silently defer required WebSocket/DNS mediation or replace it with a completed label. Fix the missing renderer data contract; preserve Terra's presentation. Report any remaining UI-only change precisely for me to hand back to Terra.
4. Synchronize source/generated files and current documentation, then freeze changes for the final verification batch. Subsequent edits must fix an observed failure or a named incomplete row, not introduce another design improvement.

Reuse verification permissions already granted in this chat; do not ask for them again. For genuinely additional checks, ask once for a concrete bounded batch, naming the commands and disposable resources. No live targets, real engagements, credentials or model calls. Run only checks relevant to changed behavior. After a failure, fix its cause and rerun the affected checks; repeat broader checks only when the change invalidates their evidence. Never fabricate acceptance or conceal unverified paths.

Update the completion table as rows close. Give short progress reports stating rows closed, rows remaining and the current blocker. Do not repeatedly re-audit completed subsystems or use “more verification needed” without naming the missing check.

Finish only when the requested capabilities and their required evidence are complete. If a hard blocker prevents that, stop with the exact code boundary or failed check, what remains usable/unusable, and the one decision or authorization needed. Do not produce another generic BLOCKED_AT_GATE handoff or continue expanding the system around the blocker.
