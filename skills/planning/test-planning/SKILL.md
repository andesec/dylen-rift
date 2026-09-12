---
name: test-planning
description: >-
  Turn the application model from research into a prioritized, evidence-producing
  testing plan for an authorized web engagement. Use after research, whenever a
  testing plan must be generated or revised, or when deciding what to test next
  given observed endpoints, parameters, technology, roles, and behaviour. Covers
  threat modelling from the model, test design (baseline, single-variable probes,
  confirmation criteria, false-positive discipline), per-class playbooks, coverage
  accounting, and finding/severity requirements, mapped to OWASP WSTG.
license: MIT
allowed-tools: shell
metadata:
  framework: OWASP-WSTG
  phase: testing
  version: v4.2
  sources:
    - https://owasp.org/www-project-web-security-testing-guide/v42/
    - https://portswigger.net/web-security/all-topics
  wstg_refs:
    - WSTG-CONF
    - WSTG-IDNT
    - WSTG-ATHN
    - WSTG-ATHZ
    - WSTG-SESS
    - WSTG-INPV
    - WSTG-ERRH
    - WSTG-CRYP
    - WSTG-BUSL
    - WSTG-CLNT
    - WSTG-APIT
---

# Test planning

## Purpose

Convert the application model into a small, prioritized set of **decisive tests**
that confirm or clear the most likely weaknesses, each producing evidence. A test
plan is a set of experiments, not a vulnerability list: for every step you should
be able to say *what hypothesis it tests, what result would confirm it, and what
result would clear it.*

This skill plans. Exploitation beyond minimal proof is out of scope, and every
step still passes through ScopeGate and permissions.

## Input

Use the [application model](../research-planning/references/application-model-template.md):
assets, technology, entry points (method/path/params/auth), auth/session, data
objects and identifiers, trust boundaries, observations/hypotheses/unknowns.

If the model is thin, say so and plan the cheapest tests that would sharpen it —
but do not skip testing entirely; return a small high-value plan and mark the
rest as deferred coverage.

## From model to tests (threat modelling)

For each meaningful element of the model, ask the three threat questions:

1. **Can I influence this?** (input reaches the server / a downstream system)
2. **Can I reach this without the intended authorization?** (object/path/role)
3. **Can I make the server do something it should not?** (trust boundary)

Map every "yes" to a test class and a confirmation signal:

| Model element | Threat question | Candidate tests |
|---|---|---|
| Login endpoint (JSON) | influence / bypass | SQLi auth bypass, default creds, lockout observation |
| Numeric object id | reach without authz | IDOR/BOLA, forced browsing |
| Verbose error | influence | injection class the error suggests, info disclosure |
| JWT / session cookie | forge/replay | JWT alg/claims, cookie flags, fixation |
| Outbound URL parameter | server-side fetch | SSRF (in-scope only) |
| File upload / path param | traversal / execution | path traversal, LFI, upload handling |
| Reflected parameter | client-side sink | reflected XSS, HTML injection |

The full mapping is in
[`references/signal-to-test-matrix.md`](references/signal-to-test-matrix.md); the
per-class method — root cause, smells, confirmation, false positives, stack
tells — is in [`references/test-playbook.md`](references/test-playbook.md); and
the judgment that separates a tester from a scanner is in
[`references/pentester-craft.md`](references/pentester-craft.md).

## Test design principles

Every test step follows the same discipline:

1. **Baseline first.** Capture a normal request/response (status, length,
   headers, body) so a change is meaningful.
2. **Change one variable.** Flip a single parameter/header/method. If several
   things change, you cannot attribute the result.
3. **Define confirmation and disconfirmation.** Before running, know what would
   prove the issue and what would clear it.
4. **Prefer the cheapest decisive signal.** An error string or boolean beats a
   timing attack; a timing attack beats blind extraction.
5. **Minimal proof.** Once confirmed, stop. One version string, one boolean, one
   token presence is enough. Do not exfiltrate data.
6. **Record evidence.** The exact request and the observable response; that is
   what a finding cites.
7. **Guard against false positives.** A 500 may be a bug, not injection; a
   reflected string may be inert. Require at least one independent signal for a
   claim, and say when confidence is low.

## Prioritization

Rank by **impact × likelihood × exposure from the model**.

1. **Authentication** (WSTG-ATHN, IDNT, SESS) — fastest path to impact.
2. **Injection** (WSTG-INPV) — high impact where input reaches a backend.
3. **Authorization** (WSTG-ATHZ) — broken access control is critical and common.
4. **Misconfiguration & exposure** (WSTG-CONF, ERRH) — verbose errors, backups,
   methods, headers, admin interfaces.
5. **Client-side** (WSTG-CLNT) — XSS, open redirect, CORS, clickjacking.
6. **SSRF / server-side** (WSTG-INPV-19) — where a fetch takes your URL.
7. **API / GraphQL** (WSTG-APIT) — object-level authz, introspection.
8. **Business logic** (WSTG-BUSL) — parameter tampering, workflow bypass.

Bias toward elements the model marked high-confidence and high-exposure.

## Coverage and the false-negative problem

- Plan to cover the classes the model makes plausible; explicitly mark classes
  that are **not applicable** or **deferred** rather than ignoring them.
- Distinguish outcomes in the plan: expected `tested_finding`, `tested_clean`,
  `skipped`, `blocked`, `error`. A test that cannot run is a coverage result, not
  silence.
- Prefer breadth on high-likelihood classes before depth on one.

## Escalation boundary (non-negotiable)

- Confirm, do not exploit. No data dumps, no shells, no persistence, no lateral
  movement.
- No DoS, no brute force, no mass fuzzing; a handful of principled attempts.
- Respect rate limits and scope literally.
- Do not plan steps needing credentials the operator has not provided; ask.

## Output contract

The plan is a **commitment document**, not a list of chosen tests. The work list
is the materialised OWASP WSTG document held by the harness; the plan frames how
it is executed. Fill the document fields: `title`, `summary`, `objective`,
`background`, `methodology` (name and version the frameworks), `assumptions`,
`out_of_scope` (exclusions and deferred classes, with reasons), and `references`
(stable, versioned URLs). State `tiers_in_scope` (critical → high → medium → low;
default all four).

Do **not** enumerate tests, vulnerabilities, commands, or CWE identifiers — that
is precisely the failure mode this design removes. Execution resolves every
in-scope framework test as pass / fail / na / skipped / blocked / error with notes
and evidence; findings are recorded where evidence confirms them.

## Quality bar

- Every step is grounded in a model element, not a generic checklist.
- Every step has a clear confirm/clear outcome and produces evidence.
- No exploitation, no extraction, no destructive or high-noise actions.
- Findings will be defensible from the recorded request/response.

## Anti-patterns

- A WSTG checklist run indiscriminately against a target that clearly lacks the
  relevant surface.
- Fuzzing hundreds of payloads to "see what happens".
- Treating a 500 or a reflected marker as a confirmed vulnerability.
- Planning data extraction "to prove impact".
- Ignoring coverage: untested classes silently omitted.

## Sources

- OWASP WSTG v4.2 — testing sections 4.2–4.12.
- PortSwigger Web Security Academy topic material.
- Per-class method: [`references/test-playbook.md`](references/test-playbook.md).
- Model→test reasoning: [`references/signal-to-test-matrix.md`](references/signal-to-test-matrix.md).
- Judgment and instinct: [`references/pentester-craft.md`](references/pentester-craft.md).
- Findings/severity: [`references/findings-and-severity.md`](references/findings-and-severity.md).
