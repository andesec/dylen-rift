# Sol 6.2 terminal handoff — incomplete draft

The requested feature is one live engagement shell shared by the operator and the agent. The operator explicitly rejected substituting live output from independent jobs. This draft covers part of the feature and is not ready to hand off as the complete implementation prompt. The [canonical plan](shared-terminal-plan.html) records the requirement and its acceptance examples.

Work in `/Users/nd/dev/andesec/dylen-rift`. Replace the current bottom terminal dock with a working, tabbed xterm.js terminal for the operator. Surface the existing authorized agent commands and their real output as they happen. The operator should be able to see a command that is still running, answer an interactive program, interrupt it, and run their own commands.

This handoff covers operator interaction, live visibility into existing agent actions, and engagement workspace persistence. Keep agent execution on its existing authorized action path. A new channel that lets the pentesting agent independently drive an interactive shell is outside this handoff. Be precise about this boundary when reporting what shipped.

## Start in the current checkout

Read the applicable `AGENTS.md`, the relevant sections of `agent/plan.md`, and `agent/notes/14-terminal-ui-handoff.md`. Read `TODO/shared-terminal-plan.html` for the product decisions and open its source alongside `TODO/shared-terminal-preview.html` for the visual reference. The preview uses sample output. Its hardcoded tabs, prompts, sample path, traffic lights, and window title are specific to the mockup.

Inspect `git status --short` and the relevant working-tree diffs first. The checkout already contains edits to the terminal, agent, runtime, and docs. Preserve that work. Keep this task separate from the older rate-control and release plans.

Start the investigation at `desktop/src/renderer/src/components/TerminalDock.tsx`, its mount in `App.tsx`, and `hooks/useTerminalWorkspace.ts`. Today the default screen is an action list, the per-job xterm disables stdin, and independent forms handle commands and replies. Follow the existing desktop bridge and terminal runtime only as needed to establish how input, output, approvals, workspace files, and process lifetime work. A renderer-only change cannot deliver a persistent shell. Record the expected files and any material conflict with the agreed behavior before editing.

## Required behavior

1. **Replace the existing surface in place.** Keep the resizable bottom dock beneath Discuss and Activity, its existing show/hide entry point, and Activity links into terminal output. Use a compact strip of session tabs and a dark terminal screen. Omit the plus button, speaker labels, action cards, command form, and duplicate window chrome. Keep development status in the handoff.
2. **Use the installed xterm.js and Fit addon.** Let xterm render the actual process stream and handle selection, scrollback, focus, keyboard events, and fitting. Let the shell or foreground program supply the prompt, echo, line editing, history, and completion. Do not implement a browser command parser, synthesize a prompt, animate fake typing, or reconstruct a running terminal from a finished observation. An already-authorized agent command must be visible while it runs, including a command that produces no output for a while.
3. **Make operator input work at the cursor.** A shell prompt accepts the operator’s next command. A waiting program accepts their reply in that program. Ctrl+C in the focused terminal interrupts the foreground process. Stop agent stops the agent and leaves that process available to the operator. Ordinary typing requires no ownership-transfer ceremony. Preserve required authorization, native decisions, audit attribution, and secret handling. If the current input contract makes a requested interaction impossible under those rules, identify the exact conflict and bring that decision back to the user.
4. **Preserve session identity.** Tabs identify actual terminal sessions. Keep each session’s working directory, live program, partially typed line, and scrollback when switching tabs or hiding the dock. Opening the dock in response to activity must preserve focus in Discuss. Reconnect to a surviving session without duplicating output or resending input of uncertain delivery. If the process exited, show that fact. Starting a fresh shell and restoring saved files is different from reattaching to a running process.
5. **Persist the engagement’s working files.** Run inside the engagement Docker environment. Create the engagement’s own folder in the Rift workspace and start its terminal there. Reopening that engagement must recover its saved files and subfolders even after the worker container is replaced. Other engagements’ files stay isolated. A Mac folder mount is optional. A Docker-managed volume is the plan’s proposed storage choice. Inspect existing workspace and export handling first so existing engagement files remain available and concurrent edits are preserved.

## Acceptance and handoff

Use the following harmless local scenarios as acceptance criteria. Follow repository rules on which checks may be run. A mockup, source inspection, or successful build alone cannot establish live terminal behavior.

| Scenario | Observable result |
|---|---|
| Watch an existing authorized command that prints, pauses, then prints again | The command and first line appear before the process exits. The second line appears once. |
| Change into a subfolder, then run `pwd` | The next command sees the new directory. Switching tabs and returning preserves it. |
| Answer a local program waiting for text | The response reaches that program once. Ctrl+C returns control to the shell. In a separate run, Stop agent leaves the program waiting and able to accept an answer. |
| Hide the dock during output, reopen it, then reconnect | The live session remains identifiable. Scrollback is ordered, unsent input is preserved, and input already sent is never replayed. |
| Save a nested file, replace the disposable worker, and reopen the engagement | The same engagement recovers the file. A different engagement cannot read it. |
| Exercise a denied action, a disconnected session, and sensitive input | The denial remains enforced, the disconnect is visible, and secrets stay out of retained output and logs. |

Update `HOWTO.md` for shipped behavior and the terminal handoff note for implementation and verification. Review the final diff. Report what works through the normal desktop entry point, what you inspected, what you actually ran, and what remains unverified. Leave the user’s active engagement and installed app alone unless explicitly authorized to use them.
