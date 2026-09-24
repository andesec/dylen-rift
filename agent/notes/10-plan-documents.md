# Plan documents (research + testing)

Date: 2026-09-12

## Problem

The testing plan was a terse step list (`test_planner.md` asked for "4–10 steps"
with a one-line `summary`) and the `TestingPlan` schema had nowhere to put
narrative or references. It did not read as a professional deliverable.

Separately, approved actions showed only the first line of their result
(`_observation_text` truncated to the `command:` line), so the operator never saw
the command output even though it was captured and fed back to the model.

## Decision

`ResearchPlan` and `TestingPlan` share a `PlanDocument` base
(`app/agent/schemas.py`): `title`, `summary`, `objective`, `background`,
`methodology`, `assumptions`, `out_of_scope`, `references`. Sources are
`PlanReference` (label + stable, versioned URL).

> Superseded for testing by `11-wstg-catalog.md`: `TestingPlan` no longer carries
> steps at all. Only `ResearchPlan` has `steps: list[PlanStep]`.

The plan is rendered for review as a Markdown document
(`_plan_document` in `app/flow.py`), not a panel. The executor still receives a
compact `render_plan_summary`.

Action observations now render in full (command, status, captured output) via
`_observation_text` in `app/agent/executor.py`.

## 2026-09-23 — Adaptive action and evidence updates

Research steps may contain a typed `http_url`/`http_method` action or a reviewed shell command. Typed HTTP discovery is bounded by the copied engagement policy and an exact ScopeGate origin; transport connects to the vetted resolved IP. The executor also supports engagement-local `write_file`, `read_file`, and reviewed `run_script` actions for small analysis scripts. Script approvals bind to the exact source hash; network traffic inside a script is not ScopeGate-controlled or guaranteed isolated. A tested-clean outcome or finding must cite an explicit evidence ID in the current session. The live conversation shows compact, evidence-linked results; raw output remains in Activity. The full plan document and methodology fields remain available in the YAML editor and rendered view.

## 2026-09-23 — Activity presentation boundary

The action dispatcher now returns separate command and output fields with each observation. The executor sends the observation through one UI method without applying Rich styling. Desktop persists and replays that structured event; its Activity component controls cards, expansion, code highlighting, wrapping, and colors. The terminal UI styles the same observation locally. Session resume reconstructs older action rows and their retained evidence through the same UI method instead of composing Rich panels in the flow; reconstructed rows are transient so they do not duplicate on each resume.

Approval presentation also uses one UI method. The flow sends purpose, target, command, and verdict once; desktop renders its decision area and terminal renders its own card. The flow no longer emits a separate desktop event and Rich approval panel for the same decision.

## 2026-09-24 — Research execution fails immediately after approval

Session `ses_99155156cae4be0bf2ff63bf93697c0a` logged an `AttributeError` at `app/agent/executor.py:109` on the first research step. `execute_plan()` reads `step.command` while `step` is an ORM `app.storage.models.PlanStep`, which stores its typed action in `action_json` and has no `command` attribute. The model-facing `app.agent.schemas.PlanStep` does have `command`; `shell_step_rows()` converts that into the stored action. The invalid read was added with the investigation snapshot's `current_action` update and occurs before `action_from_json()` or dispatch.

Database inspection found one approved research plan with seven pending steps and zero actions for that session. Approval persisted successfully, but no research action ran. Continuing that plan will enter the same executor path until it reads the stored action representation. No code fix or automated test was made during this investigation.

The follow-up repair in `app/agent/executor.py` parses `action_json` before publishing the current action. It uses the validated shell command or HTTP method and URL, redacted for the persisted investigation snapshot. Other validated action kinds use their kind label. The existing invalid-action error path remains in place. Verification was by inspecting the updated execution and resume paths; no automated or browser tests were run.

## 2026-09-24 — Browser request gating and stoppable execution

Playwright browser contexts now block service workers so context routing can mediate HTTP and WebSocket requests. Browser results and evidence state that service-worker-backed behavior may differ from normal operation. Chromium disables speculative preconnect and DNS prefetch before navigation. WebSocket destinations pass engagement scope, permission rules, request pacing, and the managed request budget before the browser connects.

Browser operation timeouts exclude time spent waiting for routed network decisions. Stop cancels the active browser page, records partial network observations as evidence, and stops plan execution after persisting the action result. HTTP response-limit extension size is configurable and visible in the engagement YAML preview. The lockfile now includes Playwright 1.61.0.

Editing a research plan in Files creates a new version and carries forward the status and result of unchanged steps. A completed step cannot be removed or changed in that version; its action records remain attached to the retained source-version step.

Verification: inspected the gate, stop, evidence, and policy-preview paths and updated the dependency lock offline. No automated, browser, lint, format, or type checks were run.

## Why these sections

Synthesised from:

- NIST SP 800-115, *Technical Guide to Information Security Testing and
  Assessment* — planning before testing: objectives, authorization, scope,
  constraints, contacts, risk controls; https://csrc.nist.gov/pubs/sp/800/115/final
- PTES — seven-phase model, pre-engagement scope and rules of engagement;
  http://www.pentest-standard.org/
- OWASP WSTG — testing method and per-category test cases, with versioned IDs
  (`WSTG-v42-...`); https://owasp.org/www-project-web-security-testing-guide/
- Commercial SOW/plan templates (Vulnsy, DeepStrike, Cybersecify, StackPractices)
  — objective, in/out of scope, ROE, methodology named by version, evidence,
  deliverables, references.
