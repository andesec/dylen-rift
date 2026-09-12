---
name: research-planning
description: >-
  Build the application model for an authorized web engagement through phased,
  non-destructive reconnaissance, and turn it into a concrete research plan of
  shell steps. Use at the start of every engagement, before any testing, and
  whenever the target surface, technology, entry points, or trust boundaries are
  not yet understood well enough to write a relevant test plan. Covers
  reachability, addressing and infrastructure, technology fingerprinting,
  application surface and entry-point discovery, authentication/session mapping,
  and architecture/trust-boundary analysis, aligned to OWASP WSTG Information
  Gathering (WSTG-INFO).
license: MIT
allowed-tools: shell
metadata:
  framework: OWASP-WSTG
  phase: research
  version: v4.2
  sources:
    - https://owasp.org/www-project-web-security-testing-guide/v42/
    - https://portswigger.net/web-security/all-topics
  wstg_refs:
    - WSTG-INFO-01
    - WSTG-INFO-02
    - WSTG-INFO-03
    - WSTG-INFO-04
    - WSTG-INFO-05
    - WSTG-INFO-06
    - WSTG-INFO-07
    - WSTG-INFO-08
    - WSTG-INFO-09
    - WSTG-INFO-10
---

# Research planning (reconnaissance)

## Purpose

Reconnaissance is not a port list or a directory brute-force. Its job is to
produce an **application model**: a structured understanding of what the target
*is*, what it exposes, how it authenticates, and where its trust boundaries lie.
The test plan is then derived from that model, so reconnaissance quality sets the
ceiling for testing quality.

This skill is read-only. It discovers; it never exploits. The moment a step
starts probing for a vulnerability, it belongs in testing, not here.

**Outcome:** a prioritized research plan (4–8 steps) whose results fill the
[application model template](references/application-model-template.md) closely
enough that a competent tester can choose tests with confidence.

## Mindset

- **Model, don't enumerate.** A single request that reveals the framework beats
  fifty requests that reveal fifty 404s. Prefer the request that changes your
  understanding.
- **Observe, hypothesise, verify.** Every claim is either "observed" or
  "hypothesis". Carry both forward explicitly; the test plan will confirm or
  clear them.
- **Follow the data.** The richest leads are where user input flows: forms,
  query parameters, JSON bodies, headers, cookies, path segments, file names.
- **Respect the boundary.** Scope is absolute. Do not "just resolve" an
  out-of-scope host, even passively, if the engagement excludes it.

## Phases

Run phases in order, but stop early once the model is complete enough to plan
testing. Each phase names its artifact and its WSTG-INFO refs.

### P0 — Reachability (WSTG-INFO-02, WSTG-INFO-04)

Confirm the primary target responds, on which scheme/port, and where redirects
land. This is always step one: if it fails, no test plan is built.

- Observe: status code, effective URL, `Server` header, TLS presence.
- Hypotheses: is it up? is it fronted by a proxy? does it force HTTPS?

### P1 — Addressing & infrastructure (WSTG-INFO-02, WSTG-INFO-10)

Resolve the host and characterise the edge.

- Observe: A/AAAA/CNAME records; whether addresses belong to a CDN/WAF or an
  origin; the TLS certificate's issuer and SANs (siblings, shared infra).
- Hypotheses: origin exposure, hosting model, other in-scope hostnames.
- Do not pivot to SAN names that are out of scope.

### P2 — Technology fingerprint (WSTG-INFO-02, WSTG-INFO-08, WSTG-INFO-09)

Identify server, framework, language, and any version hints.

- Observe: headers (`Server`, `Via`, `X-Powered-By`, `X-Generator`), cookie
  names and formats, error-page structure, asset paths and cache headers,
  favicon and default pages.
- Hypotheses: framework and version → which vulnerability classes are likely.
- Record confidence: "Express (connect.sid cookie, X-Powered-By)" is stronger
  than "looks like Node".

### P3 — Application surface & entry points (WSTG-INFO-03, WSTG-INFO-05, WSTG-INFO-06)

Map the actual endpoints and inputs.

- Observe: metafiles (`robots.txt`, `sitemap.xml`, `security.txt`), homepage
  HTML, forms (method, action, field names, enctype), links, inline and external
  JS, `fetch`/XHR URLs, WebSocket endpoints, API specs (`/openapi.json`,
  `/swagger.json`, `/graphql`).
- Hypotheses: which endpoints take which parameters; where input reaches the
  server; client-rendered vs server-rendered.
- This phase feeds the test plan most directly. Be exhaustive about **inputs**
  and economical about **paths**.

### P4 — Authentication & session mapping (WSTG-IDNT, WSTG-ATHN, WSTG-SESS)

Understand how identity works before testing it.

- Observe: login/registration/reset endpoints and their fields; session cookie
  name, flags, and format; JWT presence and claims; redirect-after-login vs
  redirect-after-failure; logout; password policy hints.
- Hypotheses: session mechanism (cookie/JWT/both), roles and how they are
  represented, whether there is self-registration.

### P5 — Architecture & trust boundaries (WSTG-INFO-10)

Identify the components that matter to testing.

- Observe: separate in-scope hosts/ports, API tiers, object storage URLs,
  third-party scripts/analytics, outbound integrations, SSO/OIDC providers,
  cloud metadata hints.
- Hypotheses: where the application trusts external input, and which components
  are in scope.

### P6 — Synthesise & gap-check

Write the application model. For each section, list what is known, what is a
hypothesis, and what remains unknown. Unknowns become explicit "skipped" or
deferred coverage in the test plan — never silence.

## Decision points

- **Unreachable / connection refused** → stop; report the target and the failure.
- **Redirect to another host** → is the destination in scope? If yes, note it; if
  no, stay on the original and record the redirect.
- **CDN/WAF present** → expect caching and filtering; note it, because it affects
  both test design (toggling) and result interpretation (generic blocks).
- **SPA / heavy client-side** → entry points live in JS and APIs; spend effort on
  `src`s, bundles, sourcemaps (`/*.map`), and API calls. (Browser execution is
  M2; in M1 infer from static JS and API responses.)
- **No authentication surface** → confirm with forced browsing in testing, not
  here.
- **API-first** → look for a spec, versioning, and an auth scheme; treat objects
  and ids as primary test inputs.

## Interpreting what you see

| Observation | Likely meaning | Seeds |
|---|---|---|
| `Set-Cookie: connect.sid` | Express/Node | SSTI, prototype-pollution-style issues |
| `Set-Cookie: JSESSIONID` | Java / servlet | deserialization, EL/SSTI, path issues |
| `Set-Cookie: PHPSESSID` | PHP | LFI/RFI, type-juggling, unserialize |
| `X-Powered-By: Express/PHP/ASP.NET` | framework | version-specific tests |
| `Server: nginx`/`Apache`/`cloudflare` | edge/origin | caching, WAF, path normalisation |
| 401 vs 403 | authn vs authz | auth bypass vs access control |
| 302 to `/login` | protected route | forced browsing, authz |
| Verbose stack trace | debug enabled | injection, info disclosure |
| `access-control-allow-origin` reflected | CORS misconfig | client-side/data exposure |
| Multiple A / CNAME to CDN | fronted app | origin discovery, cache behaviour |
| `GET /graphql` or spec file | API surface | API authz, introspection |
| JWT in a cookie/header | token auth | JWT algorithm/claim tests |

## Deliverable

The plan itself is a **document**, not a bare step list: fill `title`, `summary`,
`objective`, `background`, `methodology` (named frameworks and versions),
`assumptions`, `out_of_scope`, and `references` (stable, versioned URLs), with each
step carrying its WSTG-INFO `refs`.

Its *results* fill the
[application model template](references/application-model-template.md):
assets → technology → entry points (method, path, params, auth) → roles/session →
data objects and identifiers → trust boundaries → known/hypothesis/unknown. The
test plan is generated from this, not from a generic checklist.

## Budget & stopping

- 4–8 steps is usually enough. More requests rarely mean more understanding.
- Respect the rate limit; prefer a single decisive request per question.
- Stop when the model is sufficient to choose tests, not when it is "complete".

## Quality bar

- Every step is read-only and safe on a production engagement.
- Every target is in scope; wildcards are not creatively expanded.
- Commands are literal and resolvable (no variables/substitution/interpreters).
- Each step states the question it answers and the artifact it should produce.
- Conclusions distinguish observation from hypothesis.

## Anti-patterns

- Scanner-first, question-later; directory brute-forcing during recon.
- Reporting a framework as fact from one weak signal without confidence.
- Enumerating paths the app clearly does not have.
- Slipping into authentication attempts, payloads, or fuzzing — that is testing.
- Touching anything outside scope, "for context".

## Sources

- OWASP Web Security Testing Guide v4.2 — Information Gathering (WSTG-INFO-01…10).
- PortSwigger Web Security Academy — recon and server-side topic material.
- Full command playbook: [`references/recon-playbook.md`](references/recon-playbook.md).
- WSTG-INFO quick mapping: [`references/wstg-info-checklist.md`](references/wstg-info-checklist.md).
