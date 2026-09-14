# Findings, evidence, and severity

A finding is an argument. It must convince a skeptical engineer that the issue is
real, reproducible, and worth fixing — using the smallest proof that establishes
impact.

## Anatomy of a finding

- **Title** — specific and class-named: "Authentication bypass via SQL injection
  in `POST /rest/user/login`", not "SQL injection".
- **Severity** — grounded in the **CVSS v4.0 specification** (`critical`, `high`, `medium`, `low`, `info`). Evaluated dynamically from technical exploitability and impact, not inherited from target asset criticality.
- **CVSS Vector** — the exact `CVSS:4.0/...` vector string capturing Base metrics (`AV/AC/AT/PR/UI/VC/VI/VA/SC/SI/SA`).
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

## Severity calibration with CVSS v4.0

Severity reflects **technical exploitability and impact** given the demonstrated proof,
evaluated using the FIRST CVSS v4.0 standard.

| Qualitative Tier | CVSS v4.0 Score | Impact & Exploitability Profile | Typical Confirmed Examples |
|---|---|---|---|
| **Critical** | `9.0 – 10.0` | Direct, unauthenticated broad compromise, RCE, or mass data access | Unauthenticated auth bypass to admin; RCE (`10.0`); SQLi exfiltrating entire DB (`9.3`) |
| **High** | `7.0 – 8.9` | Serious access/integrity loss, high impact with low privileges | IDOR exposing other users' PII (`7.1`); privilege escalation (`8.7`); stored XSS on admin (`7.1`) |
| **Medium** | `4.0 – 6.9` | Constrained impact or requiring user interaction/preconditions | Reflected XSS (`5.1`); CSRF on sensitive actions (`5.1`); SSRF with limited reach |
| **Low** | `0.1 – 3.9` | Weak impact, defense-in-depth gaps, or low information leakage | Missing security headers (`2.6`); verbose errors without secrets; cookie security flags |
| **Info / None** | `0.0` | Informational observation with no exploitable impact | Version disclosures, technology fingerprinting, public security.txt |

### Target Asset Criticality vs Finding Severity

- **Target Asset Criticality** (from engagement scope: `critical`, `high`, `medium`, `low`):
  Defines the business criticality of the host/environment (e.g. production core vs dev sandbox).
  In CVSS v4.0, this maps to the Environmental Security Requirements (`CR`, `IR`, `AR`).
- **Finding Severity**:
  Evaluated dynamically per vulnerability based on the technical vector. A low-impact finding
  on a critical host remains a Low severity finding; an RCE on a low-criticality test server
  is still intrinsically a Critical finding.

Do not inflate: an open redirect is not account takeover; a missing header is not
a breach. A well-calibrated medium is more credible than an inflated critical.

## Common calibration mistakes

- **Inflating defense-in-depth gaps into medium/high vulns**: Calling `unsafe-inline` in CSP or a missing `X-Frame-Options` header a Medium or High vulnerability without proving an exploitable injection or clickjacking vector. These are hardening weaknesses (`Low` or `Info`).
- **Treating public client configs as vulnerabilities**: Reporting public Firebase API keys, Supabase anon keys, or Algolia search keys as security findings. These are public by design; a finding only exists if backend Security Rules allow unauthorized database access.
- **Calling reflected XSS critical** when it is self-XSS or requires an impossible set of preconditions.
- **Calling every injection "critical"** without demonstrating actual data access or control.
- **Ignoring preconditions in the impact statement.**
- **Reporting a scanner's output without independent confirmation.**
- **Bundling several unrelated issues into one finding**, or splitting one issue into several to pad the count.


## Writing for the reader

The audience is a busy engineer who will fix it and a reviewer who will check the
claim. Lead with the proof; keep the prose tight; make the reproduction steps
literal and ordered; state uncertainty plainly. If the fix is subtle, name the
root cause so the patch lands in the right place.
