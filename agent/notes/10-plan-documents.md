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
