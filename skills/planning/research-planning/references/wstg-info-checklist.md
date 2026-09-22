# WSTG Information Gathering — technique and signal map

Source: OWASP WSTG v4.2, section 4.1 (`WSTG-INFO-01`…`10`). For each item: the
question, how to answer it read-only, what counts as a signal, and which tests it
seeds.

## WSTG-INFO-01 — Search-engine discovery / information leakage

- **Question:** What has the organisation exposed in public indexes and code
  hosting (docs, old hosts, dumps, keys)?
- **Method (out of band):** search engines, code search, paste sites. Note that
  this is largely OSINT and may be out of tool scope; record it as deferred if it
  cannot be done within scope.
- **Signal:** old hosts, API docs, leaked keys, staging URLs, error messages.
- **Seeds:** any discovered in-scope host becomes an asset to model; leaked
  secrets are immediate high-severity info-disclosure seeds.

## WSTG-INFO-02 — Fingerprint web server

- **Question:** Which web server/version and reverse proxy sit in front?
- **Method:** `curl -sSI` twice (normal + bogus path); read `Server`, `Via`,
  `X-Powered-By`; compare 404/500 templates; optional TLS cert.
- **Signal:** product/version strings, cache headers (`Age`, `Cache-Control`, `X-Cache`), default error pages.
- **Seeds:** known-CVE version tests, path normalisation, WAF/caching behaviour.

## WSTG-INFO-03 — Review webserver metafiles

- **Question:** What do `robots.txt`, `sitemap.xml`, `security.txt` disclose?
- **Method:** fetch each (`curl -sS <url>/robots.txt`); read `Disallow`, sitemap URLs, contact/keys.
- **Signal:** hidden paths, admin areas, staging hosts.
- **Seeds:** forced browsing and access-control tests on the disclosed paths.

## WSTG-INFO-04 — Enumerate applications on the webserver

- **Question:** Which applications/vhosts are reachable on this host/port?
- **Method:** observe redirects, default pages, differing `Server`/cert SANs;
  note virtual-host hints. Do not brute-force hostnames.
- **Signal:** multiple distinct apps (different titles/frameworks) on one edge.
- **Seeds:** per-application test plans; auth mapping.

## WSTG-INFO-05 — Review webpage content for information leakage

- **Question:** Do HTML/JS/comments leak sensitive details?
- **Method:** fetch pages and JS (`curl -sS -L <url>`); grep for comments, emails, keys, internal
  hostnames, `TODO`, version strings, debug flags.
- **Signal:** any of the above; developer emails; internal paths.
- **Seeds:** info-disclosure findings; extra entry points from JS.

## WSTG-INFO-06 — Identify application entry points

- **Question:** What concrete requests exist (method, path, params, content
  type)?
- **Method:** parse forms, links, JS `fetch`/XHR, API specs; record each input.
- **Signal:** a catalogue of endpoints and parameters.
- **Seeds:** essentially the entire test plan — injection, authz, authn.

## WSTG-INFO-07 — Map execution paths

- **Question:** How do key features flow through the app (login, checkout,
  reset)?
- **Method:** follow redirects (`curl -sSIL`), trace state transitions and token
  issuance; note multi-step flows.
- **Signal:** ordered steps, tokens per step, CSRF per step.
- **Seeds:** workflow circumvention, CSRF, session handling, business logic.

## WSTG-INFO-08 — Fingerprint web application framework

- **Question:** Which framework (and version if visible)?
- **Method:** cookie names (`Set-Cookie`), asset paths, generator meta, distinctive error
  pages, headers.
- **Signal:** framework identity and version hints.
- **Seeds:** framework-specific issues (e.g. debug endpoints, deserialization).

## WSTG-INFO-09 — Fingerprint web application

- **Question:** Which product/application is it (not just framework)?
- **Method:** titles, unique assets, product-specific paths, favicon hash.
- **Signal:** product identity and likely version.
- **Seeds:** known-vulnerability research for that product; default creds.

## WSTG-INFO-10 — Map application architecture

- **Question:** What tiers/components are involved, within scope?
- **Method:** distinct in-scope hosts/ports, API tiers, object storage, SSO,
  third-party services, cloud hints (`x-vercel-id`, `cf-ray`, `x-amz-cf-id`, `x-nf-request-id`, `CSP connect-src`, `Alt-Svc`).
- **Signal:** a component diagram and trust boundaries.
- **Seeds:** SSRF (server-side fetches), access control across tiers, cloud
  storage exposure (`WSTG-CONF-10/11`).

## Cross-cutting rules

- **Observation vs hypothesis.** Record the evidence for every finding; mark
  inferences as hypotheses with the test that would confirm them.
- **Economy.** Prefer the request that answers several rows (headers answer
  `WSTG-INFO-02`/`08`/`09`). Recon is question-driven, not checklist-driven.
- **Read-only.** No auth attempts, payloads, or brute force. Those are testing.
- **Scope.** Only touch authorized targets; do not pivot to out-of-scope SANs or
  CT hosts.
