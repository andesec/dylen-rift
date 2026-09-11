# Signal → test matrix (reasoning from the model)

Use this to turn an observation from the application model into candidate tests.
It is a thinking aid, not a queue: pick the rows the model actually supports, then
apply the test-design loop and the playbook method.

## How to read a signal

For each observed signal, ask: *what does this let an attacker influence, reach,
or trust?* The answer names the test class; the model element names the target.

## Access and identity

| Signal in the model | Why it matters | Test classes |
|---|---|---|
| Ordered/guessable object ids (`/users/1042`) | server may not check ownership | IDOR/BOLA, horizontal authz |
| Role/admin flags in params, cookies, or JWT claims | client-controlled authority | vertical escalation, JWT claim tampering |
| Protected route that only redirects on the client | enforcement may be client-side | forced browsing, auth schema bypass |
| Multiple auth flows (web UI vs API vs mobile) | one may enforce less | weaker-authentication-in-alternative-channel |
| Self-registration open | attacker gains a valid low-priv account | registration abuse, privilege escalation |
| Reset/change-password flow | state machine with its own authz | reset token predictability, host-header injection |
| MFA present | flow may be skippable | MFA bypass |

## Session and token

| Signal | Why | Test classes |
|---|---|---|
| Session cookie without `HttpOnly`/`Secure`/`SameSite` | exposure and CSRF risk | cookie attributes, CSRF, XSS impact |
| Same session id before/after login | fixation | session fixation |
| Token with visible structure (base64, timestamp) | predictability | session schema, entropy |
| JWT (`eyJ...`) | claims trusted without verification | alg none/confusion, claim tampering, kid/jku |
| `SameSite` absent on state-changing routes | CSRF | CSRF |

## Injection surface

| Signal | Why | Test classes |
|---|---|---|
| Verbose DB error / stack trace | input reached an interpreter | SQLi/NoSQLi, code/SSTI, info disclosure |
| Search/filter/sort parameter | assembled into a query | SQLi |
| JSON body mirroring a model | server may bind extra fields | mass assignment, NoSQLi |
| Ping/lookup/convert functionality | input reaches a system call | command injection |
| Template-like field or message preview | server evaluates templates | SSTI |
| XML/JSON import or SOAP endpoint | parser is an attack surface | XXE, XML injection |
| File/path parameter or upload | path traversal / execution | traversal/LFI, upload handling |

## Server-side and client-side

| Signal | Why | Test classes |
|---|---|---|
| Parameter taking a URL/host | server performs the fetch | SSRF (in-scope only) |
| Reflected parameter | output not context-encoded | reflected XSS, HTML injection |
| Persistent user content | stored then rendered | stored XSS |
| `location.hash`/`postMessage` → `innerHTML`/`eval` in JS | client-side sink | DOM XSS (M2 browser confirmation) |
| `redirect`/`next`/`returnUrl` params | redirect target controlled | open redirect |
| `Origin` reflected in ACAO | cross-origin data access | CORS misconfig |
| Sensitive page, no frame protection | UI redressing | clickjacking |

## Configuration and exposure

| Signal | Why | Test classes |
|---|---|---|
| `.git`, `*.bak`, `*.map`, `.env` reachable | source/secrets exposure | backup & unreferenced files |
| Admin path from metafiles/JS | management surface | forced browsing, admin interface |
| Odd `Allow`/`OPTIONS` methods | unhandled verbs | HTTP method testing |
| Missing security headers | defence-in-depth gaps | headers, clickjacking, HSTS |
| Cloud storage URL in assets | bucket permissions | cloud storage exposure |

## API specifics

| Signal | Why | Test classes |
|---|---|---|
| API spec (`/openapi.json`, `/swagger.json`) | full surface, parameter detail | BOLA, mass assignment, version drift |
| `/graphql` responding | schema via introspection | GraphQL authz, introspection, batching |
| Versioned routes (`/v1`, `/v2`) | older/newer enforcement differs | authz across versions |

## Prioritising among signals

Weigh **impact × likelihood × exposure**:

1. Anything that yields another user's data or an admin action (IDOR, auth
   bypass, escalation).
2. Anything that reaches code/data (injection, SSTI, command, SSRF).
3. Anything that exposes source/secrets (backups, `.git`, verbose errors).
4. Client-side and hardening gaps (XSS, headers) — usually lower alone, higher in
   a chain.

When two tests are equal, run the one that is cheaper to confirm and produces
cleaner evidence.

## From signal to a plan step

A good step names the model element, the hypothesis, the confirmation, and the
cheapest command:

> `/rest/user/login` is a JSON login with an `email` field (model: entry point,
> auth). Hypothesis: error-based SQLi. Confirm: dialect error or status/length
> divergence for a quote versus a control. Command: one baseline POST, then the
> same POST with the email value altered.

If you cannot state the confirmation before running it, the step is not ready.
