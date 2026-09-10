# 04 — Direction decision (supersedes the framing in 02/03)

Clarified goal (user, 2026-09-10):
- **Primary:** build a working pentesting suite **to learn pentesting while building it**.
- **Secondary:** monetize it eventually.
- **Not** enterprise-day-1. Open to moving enterprise-ward around **month 3**.

## What this means

The original plan is the **right plan for this goal**. Building the agent, tools, methodology phases, WSTG mapping, `record_finding`, sessions, and teaching is itself the curriculum. My earlier advice to cut `/learn` and over-optimize for a buyer was optimizing for a goal the user doesn't have yet. **Revert that.**

Keep:
- The full architecture and M0–M3 as designed.
- Teaching as **core, not optional** — it is both how the user learns and a real differentiator.
- The methodology/phase engine — mapping to WSTG/PTES is exactly the knowledge to internalize.
- Juice Shop / DVWA / HTB dogfooding.

## The only two things worth baking in early (cheap now, expensive later)

Both also make the user a **better tester**, independent of monetization:

1. **Coverage telemetry in the engagement state.** Record what was tested, what wasn't, and why (hypothesis abandoned, tool error, unreachable, out of scope). This is the #1 industry blind spot (false negatives), it's cheap to add to the state model now, and manually reading it will show the user their own gaps. Retrofitting it later is painful.

2. **Evidence provenance links.** Every finding points to the tool call(s) + observation(s) that produced it (request/response, command, output hash, session/role). The plan already captures evidence; this is just making the link explicit. Improves the report and forces rigorous thinking.

Everything else (open-core tiers, coverage dashboards, team portals, privacy positioning) is a **month-3 decision**, made after the tool is actually useful to the user. Don't build the business before the tool.

## Revised sequencing

| When | Goal | Plan |
|---|---|---|
| Now → ~month 2 | Build it, learn pentesting, dogfood | Original M0–M3 largely as-is; teaching stays in |
| ~month 3 | "This is useful to me — would a solo tester / small firm pay?" | Evaluate wedge from real usage; package reports/coverage/local-privacy; open-core |
| Later | Enterprise direction | Only if the tool earns it and demand is real |

## Why this is a good plan

- **Learning is the real moat.** The research's central gap is human judgment about coverage, scope, and business logic. You cannot buy that from a model — you acquire it by building and testing. This path gives you that.
- **The tool earns the right to be a product.** Monetization decisions made from real dogfooding beat hypothetical ICP analysis.
- **Much of the "monetizable" work is a byproduct** of building it well: reports, evidence, coverage, local-first. You get them for free while learning.

## What I'd de-emphasize for now

- Enterprise positioning, pricing tiers, client portals.
- Provider breadth (OpenCode Go/Zen gold-plating) — keep it small and working.
- Benchmark chasing / matching XBOW scores.
- Autonomous mode (interactive-first is better for learning anyway).
