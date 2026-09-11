# Findings, evidence, and severity

A finding is an argument. It must convince a skeptical engineer that the issue is
real, reproducible, and worth fixing — using the smallest proof that establishes
impact.

## Anatomy of a finding

- **Title** — specific and class-named: "Authentication bypass via SQL injection
  in `POST /rest/user/login`", not "SQL injection".
- **Severity** — from real impact, not from the class name (rubric below).
- **Target** — the exact endpoint/asset.
- **Description** — what the issue is, and **the exact request and the observable
  response that prove it**. Include the baseline and the malicious variant so the
  difference is explicit.
- **Impact** — what an attacker gains, in business terms (account takeover,
  access to other users' data, admin actions, code execution). Tie it to the
  proof: do not claim more than you demonstrated.
- **Remediation** — the fix at the root cause (parameterise the query, enforce
  the authorization check server-side, verify token signatures, normalise paths),
  not a symptom patch.
- **References** — WSTG id(s), CWE, and any framework/product advisory.
- **Confidence** — confirmed (reproduced with an independent signal) or
  needs-further-validation (state what is missing, e.g. browser execution).

## Evidence rules

- The finding cites the recorded observation: command, output, timestamps, and
  the evidence blob. No finding without evidence.
- Reproducible with the same scope and inputs. If it needs a one-off state, say
  how to recreate that state.
- Minimal: one boolean, one version string, one token's presence. Never dump
  data beyond the proof.
- Redact secrets in the narrative; raw captures stay in evidence storage.
- One issue per finding. Chains may reference each other but each link is its own
  defensible finding.

## Severity rubric

Severity reflects **impact** given the demonstrated proof, tempered by
exploitability and exposure.

| Severity | Meaning | Typical confirmed examples |
|---|---|---|
| Critical | Direct, broad compromise or mass data access | Auth bypass to admin; RCE; SQLi returning other users' data at scale |
| High | Serious access or integrity loss, limited breadth | IDOR exposing another user's PII; privilege escalation; stored XSS on a sensitive page |
| Medium | Meaningful but constrained impact | Reflected XSS requiring interaction; CSRF on a sensitive action; SSRF with limited reach |
| Low | Weak impact or defence-in-depth | Missing security headers; verbose errors without secrets; cookie flags |
| Info | Observation, no direct impact | Version disclosure, technology fingerprint |

Adjust with context:

- **Exposure:** internet-facing and unauthenticated raises it; internal and
  authenticated lowers it.
- **Exploitability:** no preconditions raises it; needs a rare state or heavy
  user interaction lowers it.
- **Data sensitivity:** credentials/PII/PCI raises it; public data lowers it.
- **Chains:** a low issue that enables a high one is reported with the chain's
  impact, clearly attributed.

Do not inflate: an open redirect is not account takeover; a missing header is not
a breach. A well-calibrated medium is more credible than an inflated critical.

## Common calibration mistakes

- Calling every injection "critical" without demonstrating data access.
- Calling reflected XSS critical when it is self-XSS or requires a privileged
  victim to paste a payload.
- Ignoring preconditions in the impact statement.
- Reporting a scanner's output without independent confirmation.
- Bundling several unrelated issues into one finding, or splitting one issue into
  several to pad the count.

## Writing for the reader

The audience is a busy engineer who will fix it and a reviewer who will check the
claim. Lead with the proof; keep the prose tight; make the reproduction steps
literal and ordered; state uncertainty plainly. If the fix is subtle, name the
root cause so the patch lands in the right place.
