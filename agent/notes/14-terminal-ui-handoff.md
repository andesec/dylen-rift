# Terminal UI handoff

## 2026-11-18 shared terminal design review

The operator clarified that the terminal belongs to them throughout. The agent types in the same visible session, shell state persists, and the operator can answer a foreground prompt, interrupt with Ctrl+C, or stop the agent while leaving the foreground process running. The [design plan](../../TODO/shared-terminal-plan.html) records the per-engagement Docker workspace and tabbed terminal design. The [screen mockup](../../TODO/shared-terminal-preview.html) uses the installed xterm.js and Fit addon, with sample output and separate buffers per tab. Inspection of the app found a default action list, a per-job output emulator with keyboard input disabled, and separate forms for commands and replies. Source inspection only. This design review changed no application or runtime code.

## 2026-11-18 command history

The dock selected the first available job and kept it selected as later jobs ran. The [command history plan](../../TODO/terminal-command-history.md) records the new default session view, the existing job controls, and the verification boundary. Unknown job lifecycle events now request a workspace snapshot so output-free jobs can appear. The text conversion preserves lines ending in carriage return and newline, and live command labels use the registered secret sanitizer before truncation. Direct shell input still goes through the existing engagement checks and per-job input confirmation. Source and diff inspection only.

## 2026-11-17 Dylen Rift branding

Repository/install follow-up: user requested renaming the checkout and GitHub repo to `dylen-rift`, then explicitly chose a self-contained macOS install with a bundled backend. Authenticated GitHub CLI confirmed `andesec/dylen-rift`; origin now uses that SSH URL. Built and installed the signed Apple Silicon app in `~/Applications/Dylen Rift.app`, including pinned portable Python 3.13.18, frozen production dependencies, app/resources/migrations and packaged bridge paths. Strict deep signature verification passed before and after installation; the installed interpreter reports 3.13.18. Credentials were copied to the previously absent private `~/.dylen-pt/.env` with mode 600, outside the bundle. Docker/PostgreSQL, sessions and established infrastructure identifiers remain unchanged. No tests, target actions, model calls or installed-app launch; launch remains with the operator because session resume may continue engagement work. Canonical decisions and remaining folder move: `TODO/dylen-rift-rebrand.md`.

In-app follow-up: user requested rounded-square logos after a screenshot showed the square renderer master in sidebar and transcript. Added one shared 22% corner-radius rule covering sidebar, transcript avatars and both startup screens. Existing image sizes and artwork are unchanged. Inspected the image call sites and CSS selectors; no automated/browser checks or app restart.

User approved Dylen Rift and the standalone manta with its long internal lightning split. Updated app labels, native menus/bundle metadata, renderer logo imports, assistant identity and product documentation. Kept established backend paths/identifiers and explicitly retained Electron's existing settings directory. Canonical files and boundaries: `TODO/dylen-rift-rebrand.md`.

The user's Dock screenshot exposed an export error: the first Rift native icon was a full opaque square, unlike the previous padded transparent icon. Corrected native PNG/ICNS/ICO exports with the existing 824px squircle contour centered in a transparent 1024px canvas; the approved source artwork remains intact. Inspected image sizes, alpha values and rounded appearance composited on gray. Source/image inspection only; no automated checks, packaged launch or engagement restart. App relaunch is needed to load the corrected Dock icon; live appearance remains unverified.

## 2026-11-17 runtime/scope follow-up

The blocked-run screenshot exposed missing system DNS discovery and incorrect research completion/step summaries. The user directed use of system DNS. Source fixes, plain-language interactive wildcard choices and scope approval details are recorded in `TODO/scope-and-runtime-recovery.md` and note 09. Restarted to load these and the earlier Stop backend changes; no engagement was rerun or scope silently expanded. Source/startup-log and read-only macOS DNS inspections only; no automated checks or target traffic.

## 2026-11-17 vertical decision options

User requested decision options 1–4 in a vertical list. Changed the shared decision-options CSS to one full-width option per row, with wrapping labels and fixed shortcut alignment. Choice order, keyboard handling, and approval behavior are unchanged. Inspected the sole component using these selectors; no automated or visual checks run.

## 2026-11-17 Policy presentation and terminal access

User rejected the diagnostic layout in Policy and explicitly requested a Terminal toggle beside Policy. `RateLimitControl.tsx` now presents one sentence-like count/period form, a primary Review change action, and collapsed request usage. Removed routine ready/no-exception messages and duplicate remaining-budget text; active exceptions, paused state, unavailable accounting, and review failures remain visible. Rate CSS is separate from terminal selectors. `TitleBar.tsx` now exposes Terminal beside Policy, backed by the existing dock state; opening refreshes its snapshot and hiding does not stop a job. Updated HOWTO and canonical `TODO/stop-and-rate-settings.md`. Inspected source and existing dev-server output only; no automated/browser checks, model calls, backend restart, or live rate changes.

## 2026-11-17 operator report: missing Stop and coupled rate settings

The operator reports no Stop while planning and an empty rate panel embedded below an empty terminal. Source inspection confirmed the composer dropped its existing Stop callback, planning did not set execution state or observe Stop while awaiting its model result, and `openRateSettings` opened the terminal dock. Rate data was initially requested before engagement setup and not refreshed on setup or settings-open.

The user chose **Rates inside Policy + Stop**. Implemented the composer Stop binding and cancellable research/testing planner await, moved the existing rate editor and native-reviewed action into Policy, removed terminal rate UI/header rate entry, and refreshed snapshots on session/policy changes and Policy-open. Policy retains full YAML editing. Snapshot publication checks session and policy identity after I/O; snapshot reads no longer require a terminal/dispatcher. Updated HOWTO guidance. Canonical decisions, files, failure-path inspection and verification boundaries: `TODO/stop-and-rate-settings.md`. Source review only, including the React checklist; no tests, formatting/lint/type checks, browser checks, model calls or live cancellations/rate changes. Backend restart pending; the current engagement was not intentionally stopped.

Date: 2026-11-14. Renderer presentation only. This is not feature acceptance and not a claim that pacing, isolation, or native approval is enforced.

Updated 2026-11-15 (Terra completion pass, same checkout): Sol's contract now supplies `command`, `queue`, and `pendingException` (see note 13 C10). This pass wires all three into presentation without touching Sol-owned files. No Sol files, Python, Electron main/preload, dependencies, plans, or docs were edited. No builds, typechecks, tests, or visual checks were run.

Updated 2026-11-15 after reading [13-terminal-runtime-handoff.md](13-terminal-runtime-handoff.md). Sol's status is **BLOCKED_AT_GATE**, not `READY_FOR_UI`. The missing prerequisite is current Item 1 proof: rebuild both runtime images and rerun the changed disposable fixture. The earlier `tests/test_runtime_isolation.py` pass is historical and does not cover the rewritten production path. No further renderer integration was made to look past that gate.

## Changed files (Terra pass 2026-11-15)

- `desktop/src/renderer/src/components/TerminalDock.tsx` — job selector shows `Action #id · state · command…`; evidence chip `Evidence #id` beside the owner label; `policy_apply` waiting banner; footer queue line; passes `queue`/`pendingException` into `RateLimitControl`.
- `desktop/src/renderer/src/components/RateLimitControl.tsx` — budget adds Confirmed/Reserved/Uncertain rows plus Queue row; exception section renders the live grant (destinations, protocols, ports, waived controls, paused-traffic note) or "No rate exception is active."
- `desktop/src/renderer/src/components/AgentPanel.tsx` — activity cards render `Evidence #id` when the observation carries one.
- `desktop/src/renderer/src/App.tsx` — header rate tooltip appends queue counts and live-exception flag. Controller subscription and event plumbing untouched; no second subscription or reducer.
- `agent/notes/14-terminal-ui-handoff.md` — this note.

`ChatView.tsx`, `MarkdownContent.tsx`, and `themes.css` were inspected and left unchanged. Discuss already keeps composer focus unless a draft is applied, and the dock never calls focus. Theme colors are read from the existing RGB tokens. Sol-owned files, including `types.ts`, `useTerminalWorkspace.ts`, Electron main/preload, Python, and the dependency manifests, were not edited.

## Bindings used

One `useTerminalWorkspace()` instance in `App.tsx`. The existing `onEngineEvent` path still calls `handleEngineEvent` before the other event switch. Components do not subscribe to `window.dylen` and do not reduce engine events.

View fields used: `readiness` (`state`, `message`, `recoverable`, `verified`), `suspended`, `rate` (`count`, `per`, `label`), `budget` (`state`, `limit`, `used`, `sent`, `confirmed`, `reserved`, `uncertain`, `remaining`, `label`), `jobs` (incl. `command`, `evidenceId`, `screenStateAvailable`, `plainTextFallback`), `secretRefs`, `queue` (`queued`, `active`), `pendingException` (destinations, protocols, ports, waived controls), `waiting`, `error`.

Actions used: `submit`, `stageInput`, `resize`, `takeControl`, `returnToAgent`, `interrupt`, `stop`, `refresh`, `reviewRate`, `subscribeOutput`, `subscribeSnapshot`.

`reviewException` is not called. The view carries a live grant, not a request draft, so the UI has no valid request payload to send and does not invent one; the active grant is displayed read-only.

xterm.js (`@xterm/xterm` 6.0.0 and `@xterm/addon-fit` 0.11.0, already declared by Sol) is view-only. `disableStdin` stays on. Frames and serialized snapshots are written in order. Fit dimensions are clamped to 20–400 columns and 5–200 rows and sent through `resize` only while the job is not final. Listeners and the terminal are disposed on job change and unmount. Opening or refreshing a screen does not replay typed input.

## Supported UI states

- Dock hidden until a preparing, running, or stopping job is first seen, or until the operator opens a job or the rate settings. Hiding the dock does not stop the job.
- Job selector lists `Action #id`, the supplied state, and the supplied command label. Completed, failed, timed out, interrupted, blocked, error, and canceled jobs are read-only. Finalized jobs show their `Evidence #id` on the dock and on activity cards.
- Owner text is “Agent has input” or “You have input”. Take control, Return to agent, Interrupt, and Stop stay visible. They are enabled only for a live job while `waiting` is `idle`.
- Operator input is a separate form. Text and a secret reference are mutually exclusive. Secret choices come only from `secretRefs`. Submit calls `stageInput`. The dock says that ownership is not approval.
- “Run a command” calls `submit` with the entered command, purpose, and whole-second timeout. It is labeled as review, not as a started job.
- Waiting copy follows `request`, `native_decision`, and `policy_apply`. `error` is shown as supplied.
- Readiness other than `ready` shows `readiness.state` and `readiness.message`. A recoverable status can request `refresh`. `verified` is shown as “Verification reported” or “Verification not reported”. The word “Enforced” is not used.
- `suspended` shows “Target actions paused”.
- Rate settings show `rate.label` or “No engagement rate has been reported.” Budget label, limit, used, sent, and remaining are the supplied numbers. Review sends the count string and period unchanged.
- Header chip uses `rate.label` when present, otherwise “Rate unavailable”, plus the suspended flag, the readiness state, or the verified flag.
- Activity “Open terminal” appears only when that card’s `actionId` is on a current job. It selects the job and opens the dock without moving focus.
- Empty snapshot, missing job, truncated output, and empty secret-reference list each have their own sentence. No sample output or demo counts are rendered.

Local presentation state is dock height, selected job, rate panel open, command-form open, and the input/rate drafts. Status banners are collapsed into one priority line (error, then readiness, then waiting, then paused/final-state); the budget breakdown sits behind a disclosure element. All backend-supplied values remain rendered.

## Accessibility and focus

Controls are text buttons with titles that say why a control is unavailable. The screen has a region label per action. The job list, rate fields, and input kind are labeled. The dock resizer is a horizontal separator and responds to arrow keys. xterm screen-reader mode is on. The dock restores the previously focused element after the terminal opens, so a Discuss draft keeps focus.

## Checks

Performed: source inspection of the spec sections 5, 6, 8, and 11, the controller, the shared types, `App.tsx` event wiring, and the current activity/header layout.

Performed 2026-11-15: `npm run build:electron` passes and `tsc --noEmit` is clean on the latest tree (covers all Terra components above).

Not performed: lint, format, automated tests, browser or visual checks, and any live session or target traffic. Layout, focus, and xterm fitting are unverified.

## Gate and contract gaps (updated 2026-11-15)

All previously unrendered supplied fields are now rendered with no stand-in values: `budget.confirmed`/`reserved`/`uncertain`, `queue`, live `pendingException` (or an explicit "none active" sentence), `command` in the job selector, and `evidenceId` on the dock and activity cards. The `screenStateAvailable === false` path already shows the plain-text fallback and never writes a checkpoint into xterm.

Deliberately not built (would invent authority): a renderer-side exception *request* submitter. The view carries a live grant, not a request draft, so the three exception choices remain a native-confirmed flow — the UI displays the active grant and notes that normal pacing resumes afterwards. If a future contract adds a pending request payload (command/hash, destinations, timeout), Terra can render the three choices against it. DNS/setup split counters still ride on the budget fields; per-request DNS/setup splits are not in the view.

Activity cards that never receive `actionId` still cannot offer Open terminal. The UI presents no unavailable transports as available.

## User-guide wording for Sol

The terminal opens under Discuss and Activity when a command is running, and it does not take the cursor out of the conversation. Hide terminal only hides the panel. Stop and Interrupt are separate. Take control lets you stage a line or a secret reference; Return to agent gives input back. Either way, the app asks for a separate confirmation before anything is sent. On an activity card, Open terminal jumps to that action. The rate in the header opens the rate editor. Type the count and period you want and choose Review rate; the app asks before it changes the engagement. “Verification reported” only repeats the runtime’s own flag. A finished command stays visible and cannot take new input.

## 2026-11-17 folder rename completed

Moved the main checkout to `/Users/nd/dev/andesec/dylen-rift`, repaired its existing linked worktree and confirmed Git status was identical across the move. Fetch/push origin is `git@github.com:andesec/dylen-rift.git`. Ignored local Python launchers use the new absolute path. The signed, self-contained `~/Applications/Dylen Rift.app` is installed independently of the checkout. Reopen the renamed directory in Codex. Installation/signature/interpreter checks succeeded; app launch and engagement behavior remain unverified, with no target/model activity performed.
