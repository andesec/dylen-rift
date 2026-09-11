# Test playbook — how an expert tests each class

This is a method reference, not a checklist. For each class it gives the *why*
(the bug's root cause), where it lives in the application model, the smells that
suggest it, how to confirm it cheaply, how to avoid a false positive, and what
it looks like in different stacks. Read the class you are about to plan; do not
run them in order.

The universal loop, repeated for every class:

> **Baseline → change one variable → observe → decide → record.**
> Know your confirm and clear conditions before you send the request.

Boundaries that never move: in-scope targets only, non-destructive, minimal
proof, no brute force, no data exfiltration. Confirmation, not exploitation.

---

## 1. Authentication and identity

### Why it breaks

Authentication fails when the server trusts something the client controls, when
a check happens on the client or at the wrong layer, when an alternative path
bypasses the check, or when credential verification itself is injectable.
Identity flaws are the highest-value class because they unlock everything else.

### Auth schema bypass — the reasoning

Do not think "can I log in as admin?". Think "**where is the authentication
check, and is there a path that skips it?**" Enumerate the ways in:

- **Direct request to post-auth functionality.** Protected pages/APIs often rely
  on a redirect or a client-side guard rather than a server check. Request the
  target directly with no credentials: `curl -i <url>/admin`, `/api/v1/me`,
  `/dashboard`. A 200 with data is a finding; a 302 to login is a clean result.
- **Forced browsing to alternate routes.** `/admin`, `/admin/`, `/Admin`,
  `/admin..;/`, `/admin%2f`, `/.admin`, `/api/admin`. Path normalisation
  differences between the proxy and the app are a classic bypass.
- **Parameter/role manipulation.** `?admin=true`, `role=admin`, a hidden
  `isAdmin` field, a JWT claim, or a cookie value. If the model shows a role
  parameter, test it.
- **Method tampering.** A route protected for `POST` may not be for `GET` (or
  vice versa): `curl -X GET`. WSTG-INPV-03.
- **Step skipping.** Multi-step auth (password then MFA, or a two-request login)
  where the second step can be called directly. Capture the flow and request the
  final step without the earlier one.
- **Case/whitespace/type games.** `admin ` (trailing space), `Admin`, array/JSON
  type confusion (`{"user":["admin"]}`), or a different content type.

Confirm: the request returns protected content or a session/token it should not.
Clear: the server consistently rejects without credentials and has no alternate
path. False positive: a 200 that is a generic login page or a soft-404 — always
check the body, not the status.

### Credential verification is injectable

Login is an input that usually reaches a datastore. Baseline a failed login,
then change exactly one field:

- SQL: `' OR 1=1--`, `admin'--`, `' OR '1'='1` — one attempt each, JSON or form
  encoded to match the app. (See SQLi below.)
- NoSQL: for JSON/Mongo apps, `{"user":"admin","pass":{"$ne":null}}` or
  `{"$gt":""}` — type confusion where the password is expected to be a string.
- Confirm: a successful-auth artifact (cookie/JWT) appears. Clear: identical
  failure. False positive: a reflected error message is not a bypass.

### Default and weak credentials — discipline

Check the product fingerprint against one documented default pair, once.
Single attempt, never a list, never automation. This is a validity test, not a
brute force. WSTG-ATHN-02.

### Password reset / change

The intuition: reset flows are state machines with their own authz, and they
often trust the identity input.

- Does the reset token look predictable (sequential id, short, base64 of email)?
- Can you request a reset for another user and does the response differ (user
  enumeration) or reveal the token?
- Can the "change password" step be called without the current password or with
  a forged identity field?
- Host-header injection into the reset link is common: supply a different
  `Host:` and see if the emailed/returned link changes. WSTG-ATHN-09.

### MFA bypass

Think: is MFA enforced in one flow but not another (API vs UI)? Can the MFA step
be skipped by going straight to the post-MFA route? Is the "remember this
device" cookie forgeable or reusable? WSTG-ATHN-11.

### Account enumeration

Compare responses to valid vs invalid usernames: status, body, timing, reset
behaviour, registration. A difference confirms enumeration. WSTG-IDNT-04.

---

## 2. Session management

### Why it breaks

Sessions are bearer tokens: whoever holds it is the user. Breaks come from weak
binding (not tied to the user/context), weak entropy, missing attributes, or the
token leaking through another channel.

### Cookies — what to read

`Set-Cookie: name=value; HttpOnly; Secure; SameSite=Strict; Domain=; Path=
Max-Age`. A session cookie without `HttpOnly` is XSS-exploitable; without
`Secure` it can leak on plaintext; a too-broad `Domain` shares it with siblings;
a long `Max-Age` extends the window. WSTG-SESS-02.

### Fixation

The tell: a session identifier is issued *before* authentication and *kept*
after login. The test: note the pre-login cookie, authenticate, and see if it
changed. Unchanged → fixation. WSTG-SESS-03.

### Entropy and structure

Collect several tokens (a few, not thousands) and reason about structure:
sequential, timestamp-based, base64(name), predictable. If it looks derived,
test the derivation; if random, move on. WSTG-SESS-01.

### Logout and timeout

Logout must invalidate server-side, not just delete the client cookie: logout,
then replay the old cookie. Timeout must exist: an old token should eventually
fail. WSTG-SESS-06/07.

### JWT — decode, reason, and test within bounds

JWTs are `header.payload.signature` (base64url). Decode the first two; never
echo the token.

- **`alg: none`** — if the server accepts an unsigned token, that is a bypass.
  Test once against the target's own endpoint.
- **Algorithm confusion** — server expects RS256 but accepts HS256 signed with
  the public key. Only pursue against the in-scope target and only to confirm.
- **Weak secret** — offline cracking is out of scope; note the claim and move on.
- **Claim tampering** — change `role`/`sub`/`id` and see if unverified claims are
  trusted. Confirm by the artefact changing server-side.
- **`kid`/`jku` injection** — only if the model shows those headers.
WSTG-SESS-10.

### CSRF

A state-changing request that succeeds with only the ambient cookie and no
unpredictable token. Confirm: the action's effect is observable (profile change,
email change) from a request lacking the CSRF token. Same-site cookie policies
may mitigate; check `SameSite`. WSTG-SESS-05.

---

## 3. Authorization and access control

### The mental model

Ask three questions for every object and function: **Who am I? What am I allowed
to do? Where does the server enforce that?** Broken access control is almost
always enforcement at the wrong layer (client, proxy) or no check on one path.

### IDOR / BOLA — the highest-yield test

The tell: an object reference in a path/query/body that looks user-specific
(`/api/users/1042`, `?invoice=8821`). The test: with your own valid session,
request a neighbouring or other-user reference and compare ownership. Confirm:
the response contains another principal's data/effect. False positive: public
objects, or a soft-404 with a generic body. WSTG-ATHZ-04, WSTG-APIT-02.

### Vertical escalation

Test higher-privilege routes with a lower-privilege session; test role
parameters; test whether admin-only *actions* (delete user, change settings) are
gated server-side. WSTG-ATHZ-03.

### Forced browsing / missing function-level checks

Enumerate the admin/management surface lightly (from metafiles, JS, and common
names) and request it unauthenticated and as a low-privilege user. Distinguish
"reachable" from "authorized by design". WSTG-CONF-05, WSTG-ATHZ-02.

### Path normalisation and traversal

Different parsers disagree on `..`, `%2e%2e`, `..;/`, double-encoding. The tell:
a path or file parameter. The test: request a known harmless file outside the
intended root (`../../../../etc/hostname`) and confirm content. Stop there; do
not read secrets. WSTG-ATHZ-01, WSTG-INPV-11.1.

### Mass assignment

The tell: JSON bodies that mirror server models, or a `PATCH`/`PUT` with fields
the UI does not expose. Test by adding a plausible privileged field
(`"is_admin": true`, `"role":"admin"`) to an otherwise valid request and observe
whether it takes effect. WSTG-INPV-20.

---

## 4. Injection

### Why it breaks

Injection happens when data crosses into a *different* language (SQL, a shell, a
template, LDAP, XML) without being treated as data. The root cause is string
concatenation of untrusted input into an interpreter. The instinct: **find where
input changes meaning when it contains metacharacters.**

### SQL injection — the method

Baseline a normal request, then probe the boundary:

- **Error-based.** Send a single quote / double quote / comment. A syntax error,
  stack trace, or 500 that the benign value did not produce is a strong signal.
  *False positive:* generic 500 from bad input handling; verify by comparing the
  exact error and by a second, different metacharacter.
- **Boolean-based.** Conditions that should be true vs false
  (`' AND 1=1--` vs `' AND 1=2--`) should change the response (length, content,
  status). Consistent divergence across repeats confirms; noisy divergence does
  not.
- **Time-based.** Use only when the response is opaque. A single calibrated wait
  (`' AND SLEEP(5)--` or the dialect equivalent) versus a baseline. *False
  positive:* network jitter — repeat, and compare against an equivalent
  non-sleeping query.
- **Dialect tells.** Error text names the engine (MySQL, PostgreSQL, MSSQL,
  Oracle, SQLite); use dialect-specific functions only to *confirm*, not to
  extract.
- **Auth context.** Login forms, search filters, sort fields, and JSON APIs are
  common sinks. WSTG-INPV-05; MITRE T1190.

### NoSQL injection

JSON APIs with MongoDB-like backends accept objects where strings are expected:
`{"$ne": null}`, `{"$gt": ""}`, or array injection. Confirm by an auth or query
result changing. Type confusion is the tell.

### OS command injection

The tell: an input that plausibly reaches a system call (ping, DNS lookup, file
conversion, image processing). Confirm with a harmless marker, not exfiltration:
`; echo dylen_marker`, `$(...)`, backticks, `%0a`, `| id`. Look for the marker or
a timing change. WSTG-INPV-12.

### Code injection and SSTI

Template engines evaluate `{{7*7}}`, `${7*7}`, `<%= 7*7 %>`. Confirm by the
result (`49`) appearing, which distinguishes evaluation from reflection.
Engine-specific tells (Jinja2, Twig, Freemarker, Velocity) guide the next probe.
WSTG-INPV-11, WSTG-INPV-18.

### Others worth knowing

LDAP (`*)(uid=*`), XPath, XML/XXE (`<!DOCTYPE ... SYSTEM ...>` — confirm by a
callback or file read signal, in scope only), SSI, HTTP parameter pollution,
and Host-header injection into password-reset links. WSTG-INPV-06/07/09/17.

---

## 5. Server-side request forgery (SSRF)

### The instinct

Any parameter that takes a **URL/host** and is fetched by the server: webhooks,
image proxies, PDF generators, import-from-URL, SSO metadata. The trust
boundary question: what can the server reach that you cannot?

Confirm in scope only: point the parameter at an in-scope service you control or
an in-scope internal endpoint and observe the server fetching it. Never target
cloud metadata (169.254.169.254) or third parties — that is out of scope and
destructive. WSTG-INPV-19.

---

## 6. Client-side

### Reflected XSS

Send a marker that only has meaning as markup, e.g. `dylen<b>xss</b>marker`, and
inspect the response **context**: HTML body, attribute, JS string, URL. If it
returns unencoded in an executable context, it is reflected XSS. If it is
encoded or inert, it is not — reflection alone is not XSS. Check CSP for
mitigation but test the bug, not the policy. WSTG-INPV-01.

### Stored XSS

Same as reflected but the marker persists and renders on a later fetch of the
page that displays it. Requires a second request. WSTG-INPV-02.

### DOM XSS (static reasoning in M1)

Without a browser, reason from the JS: sources (`location.hash`, `postMessage`,
`document.referrer`) flowing to sinks (`innerHTML`, `eval`, `location`). Flag as
a hypothesis for M2's browser tool; do not claim confirmation without execution.
WSTG-CLNT-01.

### Open redirect

The tell: `redirect`, `next`, `returnUrl`, `continue` parameters. Test with an
absolute off-site URL and confirm the `Location:` header. WSTG-CLNT-04.

### CORS

Send `Origin: https://attacker.invalid` and read `Access-Control-Allow-Origin`.
Reflecting the origin, especially with `Allow-Credentials: true`, is a finding.
WSTG-CLNT-07.

### Clickjacking

Missing `X-Frame-Options` and `frame-ancestors` on a sensitive page. WSTG-CLNT-09.

---

## 7. Misconfiguration and information disclosure

- **Verbose errors / stack traces** — force errors (bad types, long values,
  malformed JSON) and read for internals. Good for later injection and for
  info-disclosure findings. WSTG-ERRH-01/02.
- **Backups and unreferenced files** — `.git/config`, `.env`, `*.bak`, `*.old`,
  `*.swp`, `*.map`, editor/backup artifacts. A handful of targeted requests.
  WSTG-CONF-03/04.
- **Admin interfaces** — from metafiles/JS; check reachability and control.
  WSTG-CONF-05.
- **HTTP methods** — `OPTIONS` to enumerate; try `PUT`/`DELETE`/`TRACE` where a
  write path exists. WSTG-CONF-06.
- **Security headers / cookies** — HSTS, CSP, `X-Content-Type-Options`, cookie
  flags. Low severity alone, context matters. WSTG-CONF-07/12/14.
- **Cloud storage** — S3/GCS/Azure URLs in assets; check listing/permissions
  only if in scope. WSTG-CONF-11.

---

## 8. Cryptography and transport

- **Weak TLS** — obsolete protocols/ciphers via `openssl s_client`; report the
  configuration, not a handshake flood. WSTG-CRYP-01.
- **Sensitive data in transit** — credentials or tokens over plaintext, or
  secrets in URLs/logs. WSTG-CRYP-03.
- **Client storage** — tokens in `localStorage`, secrets in bundles. WSTG-CLNT-12.
- **Padding oracle / weak primitives** — recognise from behaviour and error
  differences; deep testing is advanced and often out of a focused engagement.
  WSTG-CRYP-02/04.

---

## 9. APIs and GraphQL

- **Recon** — a spec (`/openapi.json`, `/swagger.json`) or introspection hands
  you the surface. WSTG-APIT-01.
- **Object-level authz (BOLA)** — the API version of IDOR; test ids across
  methods/versions.
- **Version drift** — `/v1` protected, `/v2` not (or vice versa).
- **Mass assignment** — extra JSON fields accepted.
- **GraphQL** — introspection enabled reveals the schema; test authorization on
  fields/mutations, batching, and aliasing. WSTG-APIT-99.
- **Rate limiting** — observe whether limits exist; do not abuse them.

---

## 10. Business logic

Logic flaws are where the rules of the business can be subverted while each
request looks valid. Look for: client-side validation, price/quantity/total
tampering, negative numbers, workflow step skipping, replay of a one-time
action, coupon/limit bypass, and race conditions (two requests where one should
not be possible). These require understanding the intended flow from the model.
WSTG-BUSL.

---

## References

- OWASP WSTG v4.2 — testing sections 4.2–4.12.
- PortSwigger Web Security Academy — the corresponding topic/labs for each class.
- PayloadsAllTheThings — payload/technique catalog (use sparingly, detection
  first).
- HackTricks — technique walkthroughs.
- OWASP Cheat Sheet Series — defensive context that explains the root cause.
- CWE — for mapping a confirmed issue to a weakness class.
