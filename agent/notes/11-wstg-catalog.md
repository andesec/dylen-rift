# WSTG catalog materialised (2026-09-12)

## Decision

The testing plan no longer declares specific vulnerabilities or even a curated
list of tests. It is a commitment document: the plan states scope, tiers, budget,
and methodology, and commits to executing **every in-scope WSTG test**. The
published WSTG is the work list, materialised in the database.

## Why

A finite list of named issues makes the run stop when it is exhausted. A
practitioner's working artifact is the WSTG checklist — every test ID with a
Pass/Fail/N-A status and notes; "an auditable matrix of pass/fail/N-A per ID is
what a client pays for." Tiers (critical → high → medium → low) prioritise the
document; they do not limit it.

## Source and generation

- Upstream: `https://github.com/OWASP/wstg`, git tag `v4.2` (stable).
- `scripts/build_wstg_catalog.py` reads `checklist/checklist.json` (authoritative
  id/name/category/objectives/reference) and the per-test Markdown bodies, and
  writes `app/frameworks/data/wstg_v42.json`. The upstream checklist duplicates
  `WSTG-INPV-13`; the generator de-duplicates by id. Output: 97 tests with full
  procedure bodies (~800 KB), committed so the runtime needs no upstream fetch.
- Tier is a per-test prioritisation default in the generator (potential impact,
  not finding severity): 9 critical, ~50 high, ~27 medium, ~12 low. It is data,
  editable in one table, and findings are still rated per finding.

## Storage

- `framework_tests` (migration `0005`): reference data, unique on
  `(framework, version, test_ref)`, carries `tier`, `url` (versioned `/v42/`
  link), and the full `procedure`.
- `test_outcomes`: one row per `(session_id, test_ref)` with `status`
  (`pending`/`pass`/`fail`/`na`/`skipped`/`blocked`/`error`), `notes`, and
  `evidence_id` — the pass/fail/N-A matrix.
- `app/frameworks/catalog.py` seeds the catalog idempotently during startup.

## Execution

- `TestingPlan` is a commitment document: framework/version, `tiers_in_scope`,
  and the narrative fields. It has no steps.
- `run_test_matrix` (executor) walks `framework_tests` tier by tier
  (critical → high → medium → low), skipping tests already resolved, and for each
  runs a fresh per-test loop. A test concludes through `record_test`
  (pass/na/skipped/blocked/error, notes required) or `record_finding` (fail); no
  conclusion inside the turn budget is recorded `skipped` with a reason.
- `record_finding` with a `test_ref` marks that test `fail`; `record_test` writes
  the outcome directly. Shell actions save evidence but no longer auto-write a
  bogus `tested_clean` coverage row.
- Resume is driven by `test_outcomes`; `/status` renders the per-tier
  pass/fail/N-A matrix from the catalog plus outcomes.

## 2026-09-24 — Catalog selection during planning

Test planning now supplies the catalog named by the latest testing plan, or the
framework and version declared by the bundled catalog before the first plan.
The generated plan must name that exact version; it no longer silently defaults
to `4.2`. The current checkout bundles WSTG v4.2 only, so another version must
be seeded before it can be selected.
