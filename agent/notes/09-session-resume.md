# 09 — Session resume (2026-09-12)

Resume was listed as M2 in `agent/plan.md` and out of scope for M1 (`M1.md`). It
is now implemented, so a restart no longer strands a run.

## Commands

- `/sessions [n]` — recent sessions, newest first: id, engagement, model, started,
  last seen, status. The current session is marked `*`.
- `/resume <#|id>` — switch to a listed session; `/resume` with no argument shows
  the list.

## Mechanism

- `EngagementFlow.run()` checks whether a `sessions` row exists for its id. If yes
  it calls `_resume()`; if no it onboards as before. So resuming needs no flag —
  the existence of the row selects the path.
- `/resume` raises `ResumeRequest(session_id)`, which is re-raised through
  `_read_input`, `_run_session`, and `run()` (never swallowed by the generic
  handlers). `DylenApp._run_flow` catches it, rebinds the runtime via
  `dataclasses.replace(..., session_id=..., blobs=BlobStore(...))`, and starts a
  new `EngagementFlow`. No process restart, no new tables.
- `_restore_engagement()` rebuilds `ScopeDocument` + `ScopeGate` from
  `scope_entries` / `hard_deny_entries`. Stored builtin hard-deny rows are skipped
  because `build_gate` re-adds them.
- `_restore_usage()` seeds the in-memory tracker from summed `usage_records`.
- Model and thinking level come from the session row; the permission preset
  resets to `ask` (the preset is not persisted per session).

## Continuing a run & Universal Continuity

`_resume()` inspects the newest research and testing plans and their exact lifecycle status:

- **Research draft pending review** (`status == "draft"`) → mounts the plan review accordion (`[approve, edit, reject, quit]`); upon approval, executes steps, debriefs, and prompts for testing choices.
- **Research approved with pending steps** (`status == "approved"`) → executes remaining pending steps, debriefs, and prompts for testing choices.
- **Research complete, no testing plan** → presents the Reconnaissance Debrief and prompts testing options (Full WSTG / Custom Slice / Discuss).
- **Testing draft pending review** (`status == "draft"`) → mounts the testing plan review accordion; upon approval, presents testing run options (slice / single / full / custom) and executes the matrix.
- **Testing approved with unresolved tests** → computes remaining tests from `test_outcomes` and prompts to continue testing.
- **Target authorized, no plans yet** → prompts to generate and execute the research reconnaissance plan.

Observations are reconstructed from `plan_steps.result_summary`.
Testing progress and remaining queue are computed deterministically from `test_outcomes`.
Dual-panel activity and conversational history (actions, findings, outcomes, messages) are replayed in full on resume.

## Session created at first input (2026-09-12 update)

Sessions used to be written only after the authorization gate, so an
onboarding-only run left no trace. Now:

- Migration `0004_session_before_engagement` makes `sessions.engagement_id`
  nullable (with an index); a session can exist before its engagement.
- `EngagementFlow._ensure_session_row()` runs at the top of `_read_input()`, so
  the first time the operator is prompted the row is created (engagement NULL,
  current model/thinking). `onboard()` then calls
  `SessionRepository.attach_engagement()` instead of `create()`.
- `SessionRepository.list_recent()` uses an outer join so onboarding-only
  sessions appear (engagement shown as `(onboarding)`). Resuming one is refused
  with a clear message because there is no engagement to restore.
- `/resume` with no argument opens `ListPickerScreen`, a scrollable Textual modal
  (`OptionList`); `/resume <#|id>` remains non-interactive. Modals are reserved
  for commands; ordinary flow choices stay inline.

## Research observations on resume (2026-09-12 update)

The test planner read only the in-memory `research_observations` list, so a
resumed session that regenerated the testing plan was told reconnaissance had
never run (background: "no reconnaissance observations were collected"). It now
calls `_research_observations()`, which falls back to rebuilding them from the
persisted research plan's step results.

Step results are stored up to `OBSERVATION_SAVE_LIMIT` (100 000 chars) in
`plan_steps.result_summary` (a `Text` column). The previous 500-character cap
silently discarded most reconnaissance output and defeated reconstruction. The
dispatcher now builds two views of one output: `Observation.summary` (capped at
`OBSERVATION_PROMPT_LIMIT`, 4 000) for the prompt and console, and
`Observation.persisted` (capped at 100 000) for the session record;
`_step_observations` re-applies the 4 000 bound when rebuilding a model turn so a
resumed run does not pay to send the full record. Raw stdout/stderr remain in the
evidence blobs (up to 1 MB).

## Limitations

- The onboarding *conversation* is not persisted (only its result, the engagement
  and scope), so resume re-enters at the plan/execution stage, not mid-chat.
- Session file logs stay on the original session's `logs/dylen-pt.log`; evidence
  and audit rows follow the resumed session id.
- `/resume` only offers to continue plans; it never auto-runs anything.
- Step results written before this change are already truncated in the database;
  full output survives only in the evidence blobs.
