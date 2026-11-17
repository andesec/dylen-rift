# 09 — Session resume (2026-09-12)

## 2026-11-17 — Scope clarity, system DNS and failed research completion

User reported a native scope prompt for the bare domain of an authorized wildcard, then a run of blocked steps ending with “Reconnaissance complete.” Logs show gateway startup failed because no DNS resolvers were configured. Readiness checked Docker/images only; unfinished research filters omitted blocked/error outcomes; the step summary inferred command/TLS failures without an exit code. macOS `scutil --dns` confirms system default DNS is configured. The user explicitly directed use of system settings rather than manually selecting resolver IPs.

Implemented: system default DNS discovery at bootstrap (native macOS default resolver configuration, `/etc/resolv.conf` elsewhere; existing explicit override still takes precedence and detected values are not persisted); readiness and typed setup-error messages; reuse of the existing step-status mapper; shared completed-step criteria for retry/completion/resume; preservation of safe startup summaries; deterministic interactive wildcard choice before authorization; and a native scope prompt naming the outside target and the saved change. Existing scopes/imports, exclusions, permission gates, exact-action hashes, managed DNS pacing/accounting and audit behavior remain intact. No automatic retries or additional stop rules were added.

Canonical plan and verification boundaries: `TODO/scope-and-runtime-recovery.md`. Performed source inspection and read-only macOS DNS configuration inspection. Restarted via `make dev` under the earlier restart authorization: Electron/Python launched, startup reports `env_ready=True`, and no DNS discovery error was logged. No automated/browser tests, lint/type/format checks, model calls, target requests or engagement reruns. Gateway target traffic remains unverified. Discovery currently uses default resolver addresses, not supplemental per-domain VPN routing; local-only/stub addresses remain subject to the existing container-compatible resolver validation. Windows automatic DNS discovery is not implemented by this Unix configuration path.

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

## Desktop UI review (2026-09-21)

UI-only pass in `desktop/src/renderer/src/`; no engine or transport changes.
The shell now has collapsible navigation, engagement search, an aligned transcript
and composer, and an activity panel available from the header. The Essential
palette uses warm neutral surfaces and a restrained green accent in both modes.
Plan, activity, decisions, and model settings share semantic theme colors.

Removed inert history/voice controls and the hardcoded profile. The composer
command control and sidebar Help prepare editable commands, rather than silently
submitting them. Permission labels track the selected preset; reasoning uses a
keyboard-accessible select. Copy feedback waits for clipboard success. Typing or
pressing Enter outside a focused choice no longer accepts a default approval.

Coverage previously presented hardcoded sample counts as real results. It now
renders only `status.coverage`, explains that detailed coverage is unavailable,
and offers a `/status` draft. Plan and coverage display state clears when a new
engagement starts or a session-resumed event arrives, preventing old results from
appearing under the new engagement. No new per-test data contract was added.

Verification: renderer code and diff inspection only, per repository rules.
No build, typecheck, lint, automated tests, or browser checks were run.

Branding correction requested by the user: use the existing
`assets/logo/ocean-light.png` and the exact title “Dylen Pen Tester”; no invented
wordmark or subtitle. UI text uses regular weight, with hierarchy provided by
size, spacing, and color rather than bold labels.

Follow-up UI preferences: reasoning uses a native stepped range slider (drag,
arrow keys, and labeled level buttons), not a select. Remove the composer footer
hints. Activity, copy, and permission controls use icons with tooltips and
accessible names; model names and reasoning values remain readable.

### Confirmed desktop direction (2026-09-21)

The user confirmed the following before implementation:

| Area | Confirmed behavior |
|---|---|
| Conversation | Subtle chat bubbles, user right / agent left, avatars, role labels, timestamps; system notices separated |
| Model picker | Short model-name list with a checkmark, opened from the model name in the separate effort panel |
| Thinking | Display incoming chunks immediately; stay open after thinking ends and collapse when the response arrives |
| Profile footer | Neutral user icon and “You”; no invented identity or account actions |
| Visual language | Compact tinted surfaces and separators, regular-weight text, existing logo, Phosphor icons exclusively |

Renderer finding: the `write` handler merged every consecutive agent write and
OR-ed their Markdown flags. Plain-text scope output after a Markdown response was
therefore parsed as Markdown, including indented headings. Writes now retain
individual formatting; only an empty thinking entry receives its following
response. This preserves plain output without inventing a scope parser.

Thinking already arrives through `thinking_chunk` events. The live text was hidden
inside a closed `details` element; it is now visible. After `thinking_end`, the
empty response entry stays expanded until its `write` event supplies the response.
This fixes renderer visibility; upstream stream delivery timing was not inspected
or verified. New/resumed sessions and engine exit clear live thinking display state.

Phosphor replaces Lucide in the desktop dependencies and every renderer icon import.
The effort control uses a native range input over a tinted track with stop dots,
without textual stop labels or model descriptions. No backend files were changed.
Code inspection only; no build, typecheck, lint, or browser/automated tests were run.

### Follow-up: explicit continuation and compact conversation (2026-09-21)

The latest request authorizes the narrow engine/bridge changes needed to prevent
automatic work on opening history, improve message tone, and fix the reported
usage foreign-key failure. This supersedes the earlier UI-only scope for these
specific issues.

| Area | Requested behavior implemented |
|---|---|
| Welcome | Keep the welcome area above the initial greeting until the first user message |
| Greeting and tone | One Markdown greeting; shared system prompt requests warm, respectful, concise, candid replies |
| Message metadata | Logo without a visible speaker label; small HH:mm time beneath avatar; copy outside bubble on hover/focus |
| History | Restore stored content, then wait for a message or Continue before any lifecycle branch runs |
| Panels | Wider conversation, draggable/keyboard-adjustable separator, header control to swap sides; stacked layout on narrow windows |
| Themes | Remove the partial Essential green override; preserve the five original palettes and bind Tailwind colors to theme tokens |

Evidence and fixes:
- `_onboard_chat` emitted four separate writes. It now emits one coherent message
  at the source, preserving separate formatting for unrelated scope/output writes.
- `_resume` automatically entered draft-plan and completed-research debrief paths.
  A user-input gate now precedes all continuation branches; scope and permission
  checks remain in their existing execution paths.
- Desktop session selection emitted `session_resumed` before stopping the old
  flow. When no prompt existed, it launched `_handle_resume` as a detached task,
  leaving the active flow running. The bridge now cancels and awaits the old flow
  and tracked side operations before publishing the switch. Stale response IDs
  cannot answer a different prompt. Scope/history shortcuts prepare drafts.
- `EngagementFlow.run` retained `engagement`, scope, dispatcher, permission state,
  usage, and blob routing when changing session IDs. `_ensure_session_row` treated
  the old engagement as evidence that the new row existed, issuing an UPDATE
  against an absent row. The next onboarding usage INSERT then violated the FK.
  Session initialization and switching now share a full state reset, and row
  creation is governed by the current session's recorded existence. Existing
  incomplete sessions are marked as persisted before reporting missing onboarding.
- Onboarding usage is already recorded per model call. Removed the additional
  cumulative write at authorization, which duplicated those records.
- Theme mixing came from partial palette overrides in `index.css`, static
  Tailwind colors, and hardcoded page-body colors. Palette values now come from
  `themes.css`; the existing saved `essential` alias also selects `focus` in the UI.

Verification: inspected lifecycle order, cancellation and rapid-switch handling,
stale prompt IDs, new/existing session row creation, theme bindings, component
props, and pointer/keyboard resizing. No build, typecheck, lint, automated tests,
browser tests, or live model calls were run. Engine/prompt changes require a
desktop restart. Provider streaming cadence remains unverified; the renderer
displays each received thinking chunk and collapses it once the response arrives.

### Inline plan review (2026-09-22)

Removed the separate “Methodology & plan” desktop destination. `plan_mount`
events now add an expanded, collapsible Markdown plan to the conversation, next
to the existing review controls. `plan_collapse` and `plan_expand` update that
inline document, so approval state no longer points the operator at a hidden
view. The unused plan page, plan-only state, types, and styles were removed.

Verification: renderer event flow and diff inspection only, per repository
rules. No build, typecheck, lint, automated tests, or browser checks were run.

### Ordered desktop conversation replay (2026-09-22)

The previous resume path did not persist the user-facing conversation. It rebuilt
the screen in category order from plans, actions, findings, and raw LLM audit
payloads. The audit parser then classified the onboarding task prompt as an
operator message and returned the first free-form response part, which could be
model thinking. Replayed operator messages also went through the assistant write
event, so their direction and avatar were wrong.

Desktop user messages, Discuss writes, and plan mount/collapse/expand events are
now redacted and appended in emission order to the existing session
`transcript.jsonl`. Resume replays those UI events in order. Completed thoughts
are stored once with the visible response or plan and return in the same collapsed
accordion; individual streaming chunks are not persisted. Existing sessions
without ordered UI events use a strict legacy parser that extracts only
`Operator message` / `User message`
content and structured `say` fields, ignores thinking parts, and emits operator
messages through a dedicated user event. That first safe legacy reconstruction
becomes the ordered transcript for subsequent resumes.

Draft research or testing plans are rendered from their persisted JSON before
the Continue gate, and repeated mounts of the same plan update the existing
inline card rather than duplicating it. Rich terminal panels are unwrapped at
the desktop boundary so invisible box rows and padding do not create oversized
scope messages.

Verification: inspected event ordering, replay suppression, legacy extraction,
plan deduplication, user directionality, secret redaction, and malformed
transcript handling. `git diff --check` passed. No build, typecheck, lint,
automated tests, browser tests, or live model calls were run.

### Generated content rendering (2026-09-22)

The shared desktop Markdown renderer now supports GitHub-flavored Markdown
tables and renders fenced Mermaid blocks as themed diagrams. Research and testing
plan documents include a compact plan-flow diagram. Plans continue to render in
the Discuss transcript, with their completed thoughts in a nested accordion.
# 2026-09-23 — Collaborative workspace session state

The session row now stores Professional/Learning experience, the current investigation snapshot, and the engagement discovery-policy version. The desktop model and reasoning controls update the session row, so a resumed session restores its own selections. The selected model remains the saved global default; reasoning effort is session-specific, leaving Medium as the built-in default for new sessions. The engagement workspace lives under `~/.dylen-pt/engagements/<engagement-id>/workspace/`; saved files persist across sessions of that engagement, while script discussion answers replay from the session transcript. Script runs require fresh approval bound to the exact source hash. Bubblewrap may provide a read-only offline sandbox when available, but isolation is not guaranteed; script network traffic is not ScopeGate-controlled or counted in the managed request budget and must be disclosed.

## 2026-09-24 — Continue after an execution failure

In session `ses_99155156cae4be0bf2ff63bf93697c0a`, research execution failed immediately after plan approval. The running desktop engine did not restart after the executor code fix: its log has the original startup and failure, followed by a later Discuss model call for the operator's `continue` message. The database still had an approved research plan with seven pending steps and no action rows. The failure path had entered `command_loop()`, whose `_to_command_loop()` marked the phase `done`; the command loop then sent the plain `continue` message to Discuss rather than inspecting the saved plan. The model consequently described the engagement as complete.

The flow now routes exact `continue` requests from the command loop, live messages, and `/continue` to a shared continuation handler. That handler reads the latest approved research plan, asks for explicit continuation, then runs its pending steps through the existing gated executor; it also retains paused-testing behavior. The command-loop phase stays `research` while approved research steps remain pending. The existing fresh-session resume gate is unchanged. Verification was by code-path and session-state inspection; no automated or browser tests or live target actions were run.

## 2026-09-24 — Learning choice, blocked research, and Activity links

An experience selected before the first session row is now carried into session creation and engagement attachment; a selection made during desktop startup is retained through restore. Research steps denied by scope, policy, or permissions remain incomplete. Continue asks before retrying those steps and keeps completed steps intact in the progress view.

The desktop transcript now stores compact step results with action IDs so selecting a Discuss result locates and briefly highlights its Activity card. Action results show plain text by default; the output editor opens on request. Older ordered transcripts without action IDs stay readable, and an older Activity result missing its command receives the command from its saved action during replay.

The bounded `dig +short +time=5 +tries=1 A|AAAA <approved URL host>` path uses the engagement discovery policy and ScopeGate together, then the normal permission rules. Existing validated policy files gain an explicit DNS allowance when loaded unless they already state a value. DNS and HTTP share the automatic discovery request budget, pacing, and concurrency limit. Other shell commands retain their existing approval behavior.

## 2026-09-24 — Desktop input and startup restoration

The Discuss composer had stopped destructuring its send and choice callbacks, so Enter and the send button raised a renderer error, while approval/select controls had no handler. The desktop catalog was requested at startup by the bridge, main window, and renderer, each time scanning session files; catalog responses also overwrote the selected session ID, while New engagement cleared the visible conversation before the engine switched.

The composer now receives the send and choice callbacks. Desktop startup waits for the renderer's ready signal and lists resumable database sessions immediately. It no longer scans session directories or transcripts for entries that cannot be resumed. Main and renderer no longer issue duplicate startup catalog requests; repeated ready signals from React Strict Mode are idempotent, while a renderer reload requests a fresh catalog. Catalog updates do not replace an active session ID, and a new-session request leaves the current view intact until the engine confirms the switch. The desktop records the last selected session and restores it on launch when it has an authorized engagement; on first use it selects the most recently used authorized session. The experience switch uses an accent-tinted selected state. Policy, Help, and Review status buttons invoke dedicated engine actions without placing slash commands in Discuss; Policy is disabled until an engagement is loaded, and the welcome command button opens the command menu.

## 2026-09-25 — Startup splash screen and session loading performance

The desktop application previously mounted its full conversation and control shell immediately with empty default state, leaving the user with an apparent blank onboarding screen for ~10 seconds until the engine completed startup and switched to the restored session. Furthermore, engine startup ran full Alembic migration checks, parsed the 800 KB WSTG catalog on every launch, and resumed prior sessions via serial, unparallelized database roundtrips.

Desktop startup now mounts a loading splash screen with the logo, title, and spinner while `isInitializing` is active. Engine startup emits `session_resumed` immediately upon renderer ready signal so the session ID is bound before catalogs arrive. Once the restored session or onboarding flow is ready, `session_ready` dismisses the splash screen, presenting a fully loaded workspace without intermediate flickering or remount jumps. Engine boot performance is optimized: `DylenApp` (Textual) is imported lazily only in terminal mode; `init_db()` checks whether `alembic_version` is already at the target head revision before invoking `command.upgrade()`; `seed_framework_tests()` uses a lightweight count check before loading and parsing the catalog JSON; and `EngagementFlow._resume()` parallelizes independent storage queries (plans, actions, outcomes, findings, evidence, LLM calls, usage, touch) using `asyncio.gather()`.

## 2026-11-14 — Database startup recovery

A database bootstrap failure was shown twice in the desktop conversation, including the engine's stderr traceback. The desktop now shows one recovery screen with separate Docker and custom-database guidance and a retry that starts a new engine process. Engine exit events are retained until the renderer is ready and deduplicated by process generation; unrelated engine exits use a generic disconnect message. Database bootstrap tracebacks go to the session log instead of the terminal. The terminal message now also covers migration failures. Vite resolves the checked-in JavaScript bridge before its TypeScript counterpart, so both copies must stay in sync. Verification was by code-path inspection; no automated or browser tests were run.

## 2026-11-14 — Request-rate enforcement investigation

The managed request pacer grants a slot before subsequent asynchronous accounting and the actual HTTP or browser send. Bounded DNS commands use the same pacer; other shell network commands and script-internal traffic do not. The shell runner removes proxy environment variables, HTTPX uses `trust_env=False`, and Chromium may run in a separate container or as a local fallback. A proxy environment variable alone therefore cannot enforce a shared request limit. The current script runner starts a subprocess directly; despite the earlier note about optional Bubblewrap, this code path does not use it or provide network isolation.

A request-aware enforcement point would also need to block bypass traffic and preserve ScopeGate, permissions, pinned target resolution, and redaction. Ordinary HTTPS CONNECT tunnels do not expose individual encrypted HTTP requests to a proxy; TLS interception requires client trust and can be incompatible with certificate pinning. See [mitmproxy's proxy explanation](https://docs.mitmproxy.org/stable/concepts/how-mitmproxy-works/) and [certificate documentation](https://docs.mitmproxy.org/stable/concepts/certificates/). No design or implementation was approved during this investigation; verification was by source inspection and documentation review.

## 2026-11-14 — Terminal and request-control implementation plan

The user requested a written specification following `../dylen-orbit/AGENTS.md`. The canonical plan is [TODO/terminal-and-engagement-rate-control.html](../../TODO/terminal-and-engagement-rate-control.html); it contains the decision ledger, expected files per work item, desktop-scale mockups, typed runtime/terminal contracts, and verification gates. Explicit choices include xterm.js, operator/agent interaction, Docker-only testing execution, one engagement allowance with even pacing, container-only HTTPS inspection, and alternatives plus explicit one-run rate exceptions. Remaining engineering choices are labeled recommendations in the plan. No implementation approval has been given.

Further source inspection found that the current `app/environment.py` includes host package/browser installation helpers, which the controlled-runtime work must account for. The current output stream re-redacts cumulative snapshots; that cannot undo disclosure in an earlier chunk, so the plan includes incremental sanitization before display. A proxy's request hook is not by itself proof of final send pacing; the plan requires validating that boundary in the pinned gateway implementation before integration. This turn changed planning documents only. Verification was document/code inspection; no tests, builds, visual checks, or live model/target calls were run.

## 2026-11-14 — Plan review, revision 2

The same HTML plan now records a disposition for all 35 supplied review points. Inspection confirmed that workspace text/image readers already use `O_NOFOLLOW`, but lack nonblocking opens and regular-file checks. Both execution loops are in `app/agent/executor.py`; the research/testing modules generate plans. No imports/callers of the dormant `computer_use.py` tool or simulated `BrowserScreenView.tsx` were found. HTTPX uses the action's explicit timeout, not its library default. ScopeGate currently returns explicit overrides before hard-deny evaluation and skips hard-deny checks with `approved_once`; revision 2 makes correcting this precedence part of the infrastructure guard work.

The specification now defines Docker-exec control relays, bounded tmpfs staging/exports, native decision challenges, exact rate units, fair queues and client cancellation, watchdog ownership, a block-budget lease migration, managed TCP-connect checks, provenance-gated outcomes and screen-state replay. It rejects raw timeout flushing of possible secrets and does not treat gateway headers as trustworthy evidence. All changes are planning-only; enforcement claims remain gated on authorized verification. No application code, tests, builds or visual checks were changed/run in this revision.

## 2026-11-14 — Manual Sol/Terra handoff prompts

At the user's request, section 11 of the canonical HTML plan now contains exact prompts for GPT 5.6 Sol (all logic/capabilities, including privileged Electron and renderer contracts) and GPT 6.1 Terra (renderer presentation only), plus a return-to-Sol integration prompt. The sequence is Sol READY_FOR_UI handoff → Terra UI handoff → Sol combined review. Shared files have sequential ownership; dependency manifests and authoritative state remain Sol-owned. Future handoff notes are specified as `agent/notes/13-terminal-runtime-handoff.md` and `agent/notes/14-terminal-ui-handoff.md`; no placeholder notes were created. The user will dispatch the work. Only planning documents were edited; no agents, implementation or verification runs were started.

## 2026-11-15 — Runtime continuation status

See the current section at the top of [13-terminal-runtime-handoff.md](13-terminal-runtime-handoff.md) for the authoritative implementation inventory, actual intermediate check results, and remaining work. The user approved conservative pacing (one completed upstream exchange followed by the configured interval). Browser/TCP/export/local mapping/pin and continuation implementations were added, but normal execution remains blocked by missing final acceptance verification. Intermediate gateway checks, a desktop build and image builds passed; later source changes are not covered by those results. No agents, real engagement/target/model calls or browser launches were used. The handoff remains BLOCKED_AT_GATE; this is not a completed feature.

## 2026-11-15 — Completion-process investigation

At the user's request, reviewed both handoffs, the canonical plan and targeted runtime/fixture/controller code. No application changes or checks were run. `ExecutionRuntime.readiness()` requires an image/source-matching `runtime/verification.json` listing every A1–A17 result; normal job, browser and TCP entry points require that readiness. Search of the runtime, fixtures and Makefile found the report consumer but no report-producing workflow. The existing isolation test boots the gateway through its fixture, not the normal production job/browser lifecycle. The missing activation workflow follows the plan's own overbroad release-manifest requirement; it is not solely an implementation omission.

The latest Sol handoff records conservative pacing approval and source additions after intermediate successful checks. The scheduler implements completion-plus-interval pacing, while the main specification still describes the earlier final-handoff contract. `agent/plan.md` and some HTML outcome rows still say browser/TCP/export code is absent, whereas the current handoff distinguishes newly present source from unverified behavior. `terminalState.ts` currently sets allowProposedApi=true and its JavaScript mirror sets false. Gateway code explicitly rejects WebSocket upgrades; Terra's handoff identifies incomplete renderer-contract fields. These are concrete integration/coverage gaps, not grounds to fabricate acceptance results.

Recommended recovery: freeze architecture and reconcile one authoritative remaining-work checklist with the latest approved pacing; distinguish missing code, failing behavior and unrun verification; define a real isolated production-path acceptance/report workflow without bypassing runtime safety; complete one end-to-end production flow before expanding verification to the remaining requested capabilities. The entire requested feature remains the objective. This recommendation does not approve reducing scope, weakening gates, rewriting the architecture or executing additional checks.

## 2026-11-15 — Replacement Sol completion prompt

At the user's request, wrote [TODO/sol-completion-prompt.md](../../TODO/sol-completion-prompt.md) and embedded its exact text in section 12 of the HTML plan. The original Sol assignment is marked historical. The replacement requires a finite completion table, fixes the missing acceptance workflow, prioritizes one real production flow, preserves the full requested scope and safety controls, follows the latest recorded conservative-pacing decision, and limits repeat verification to affected behavior. No application code, checks or agent dispatch were performed.

## 2026-11-15 — Production Stop checkpoint review

Reviewed Sol's latest handoff, `runtime/verification.partial.json`, the worker signal/PTY path and controller cleanup. The report records production_worker TimeoutError and failed fixture cleanup; it grants no acceptance. Source inspection found a concrete signaling-permission mismatch: `_drop_tool_privileges()` changes the tool to UID/GID 10001, while the root supervisor calls `os.killpg`; `_launch_worker()` drops all capabilities and adds only SETUID, SETGID and CHOWN, not CAP_KILL. Linux kill(2) requires matching sender/target user identity or CAP_KILL for these signals. No runtime EPERM trace was captured in this review, so the exact failed-run path remains to be confirmed.

Controller `cleanup()` iterates the authority directory before its try block and is called from multiple lifecycle paths; already-removed directories can raise before its rmdir handling. The collector's finally block awaits cleanup before setting `job.done`, so a cleanup exception prevents the completion notification. Recommended next task is only cross-UID signaling, bounded Stop/descendant termination, single-owner/idempotent cleanup and reliable error-aware finalization, then the affected already-authorized production-worker scenario including budget settlement/canceled evidence. Do not increase the timeout or broaden architecture to hide this failure. Preserve passed sub-step evidence even when the overall scenario fails. No application code or verification runs were changed/performed here.

## 2026-11-15 — Bounded completion pass, stopped before unapproved production check

Note 13 now has the finite C1–C11 completion table. Added `tests/fixtures/runtime_acceptance.py` with a constrained production-worker scenario and partial-report producer; added `app/runtime/verification.py` so readiness derives complete A1–A17 coverage from measured named scenarios instead of accepting label-only reports. Missing scenarios remain unpassed; no report was fabricated. The harness uses production lifecycle/gateway/repository/finalizer methods with temporary Postgres, HOME and internal fixture target networking, without a public readiness bypass.

Source inspection found terminal running/finalization calls incompatible with the required `ActionRepository.finish` arguments. Added `mark_running` (does not set ended_at) and supplied the observed worker start time at finalization. Extracted private activation shared by normal start_job and the fixture; preparation failures now finalize the job's completion event even when cleanup fails. No transport/presentation change or generated-file update was made.

The user explicitly answered the new check request: **“Implement the harness but do not run it.”** Accordingly this pass performed source inspection only: no new tests, compilation, builds, Docker calls, migrations or browser runs. The next required evidence is `LocalAcceptance.production_worker()`; it is unrun and no completion row was claimed closed. Stop at that boundary rather than proceed with dependent protocols/browser/UI. See note 13 for the exact command, remaining scenario implementations and the one verification authorization needed to resume.
