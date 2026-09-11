# Application model template

The research deliverable. Fill what reconnaissance observed, mark hypotheses, and
list unknowns explicitly. The test plan is derived from this document.

## 1. Engagement

- Name / operator:
- Primary target (scheme, host, port):
- In-scope entries (kinds/values):
- Exclusions:
- Rate limit:

## 2. Assets

| Asset | Kind | Addresses | Notes |
|---|---|---|---|
| e.g. app.example.com | domain/url | A/AAAA, CDN? | fronted by X |

## 3. Infrastructure / edge

- Hosting: origin / CDN / WAF (vendor, evidence)
- Reverse proxy and caching (evidence: headers, `Age`, `CF-Cache-Status`)
- TLS: issuer, SANs, validity, weak config observed?
- Redirect behaviour (HTTP→HTTPS, canonical host, trailing slash)

## 4. Technology

| Layer | Finding | Confidence | Evidence |
|---|---|---|---|
| Web server | | observed/hypothesis | `Server:` |
| Language/framework | | | cookie, headers, error page |
| Frontend | | | asset paths, meta |
| Database | | | error text |
| Third-party | | | script srcs |

## 5. Entry points

| Method | Path | Parameters | Auth required | Notes |
|---|---|---|---|---|
| GET | / | q, page | no | search |
| POST | /rest/user/login | email, password (JSON) | no | session/JWT |
| GET | /api/v1/users/{id} | id (path) | yes | object access |

Include: query parameters, body fields, cookies, headers the app keys off,
path segments, file names.

## 6. Authentication & session

- Mechanism: cookie / JWT / both (evidence)
- Session cookie: name, flags (HttpOnly/Secure/SameSite), format
- JWT: present? claims seen, `alg` observed (decode only)
- Login success/failure signals (status, body, redirect, token)
- Registration/reset endpoints
- Roles observed and how they are represented (claim, field, page access)

## 7. Data objects & identifiers

| Object | Identifier | Where exposed | Predictable? |
|---|---|---|---|
| user | numeric id | /api/v1/users/{id} | sequential |

These become IDOR/BOLA candidates in the test plan.

## 8. Trust boundaries

- External input → server (forms, params, headers, files)
- Server → backend (API tiers, databases)
- Server → external (outbound fetches, webhooks, SSO) — SSRF candidates
- Client → server trust (hidden fields, client-side checks)

## 9. Observations vs hypotheses vs unknowns

- **Observed:** facts with evidence (command + output).
- **Hypothesis:** inferences to confirm in testing (state the test that would
  confirm).
- **Unknown:** gaps; list the step that would close them, or mark as skipped.

## 10. Recommended next tests (hand-off)

Short list mapping model findings to likely test areas, e.g.:

- Login JSON endpoint present → auth bypass / SQLi / default creds.
- Numeric object ids → IDOR/BOLA.
- Verbose errors → injection + info disclosure.
- JWT in cookie → JWT algorithm/claim tests.
