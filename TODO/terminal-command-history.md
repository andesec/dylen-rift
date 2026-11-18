# Terminal command history

18 November 2026

| Decision | Change |
|---|---|
| Show the command sequence | Default the dock to the active session's retained command output sorted by action order. Follow new output while the reader is at the bottom. |
| Inspect one command | Keep the job picker, Activity links, and manual handoff selection for the individual terminal screen and controls. |
| Terminal access | Preserve the existing authorization, command and input review, and ownership paths. |

Expected files are `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/components/TerminalDock.tsx`, `desktop/src/renderer/src/index.css`, `desktop/src/main/terminalState.ts` and its tracked JavaScript counterpart, `HOWTO.md`, and the [terminal handoff](../agent/notes/14-terminal-ui-handoff.md). `desktop/src/renderer/src/hooks/useTerminalWorkspace.ts` requests snapshots for silent jobs. `app/runtime/execution.py` sanitizes the display label before serializing the snapshot using the existing registered-value redaction moved from `app/tools/dispatch.py` to `app/security/redaction.py`.

Inspect session changes, manual handoff, finished jobs, scrolling away from live output, and plain-text conversion for carriage returns. Existing output retention applies. Source and diff inspection only.

| Outcome | Source review |
|---|---|
| Command history | The dock starts with retained jobs for the active session and sorts them by action ID. Manual selection and a live handoff open the individual job. |
| Output | The same text conversion handles snapshots and streamed frames. A terminating carriage return preserves the preceding text. Unknown lifecycle events request a snapshot even when the job produces no output. |
| Boundaries | Display command labels redact registered values before truncation. Command authorization and process input confirmation use their existing paths. The desktop and live sessions were not run. |
