---
name: authentication
description: >-
  Detect and verify authentication vulnerabilities across web applications and
  APIs using OWASP WSTG methodology. Use when assessing login flows, credential
  transport, account enumeration, brute force and rate limits, remember-me tokens,
  browser cache headers, password policies, password reset, password change,
  alternative auth channels, OAuth 2.0 / OpenID Connect flows, and JWT security.
  Covers auth schema bypass reasoning, credential verification as an injection
  surface, state-machine testing for reset/change flows, MFA bypass, and
  stack-specific authentication patterns.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-ATHN
    - WSTG-ATHN-01
    - WSTG-ATHN-02
    - WSTG-ATHN-03
    - WSTG-ATHN-04
    - WSTG-ATHN-05
    - WSTG-ATHN-06
    - WSTG-ATHN-07
    - WSTG-ATHN-08
    - WSTG-ATHN-09
    - WSTG-ATHN-10
---

# Authentication Testing Methodology

## Why it breaks

Authentication fails when:
- The server **trusts something the client controls** (a role field, a JWT
  claim, a hidden form value, a client-side redirect).
- A check happens **at the wrong layer** (client-side validation, a proxy
  rule the app does not enforce, one route protected but not another).
- An **alternative path bypasses the check** (API vs UI, mobile vs web,
  v1 vs v2, direct resource access).
- **Credential verification itself is injectable** (login forms where the
  username/password reaches a SQL or NoSQL query via concatenation).
- **Token-based auth is cryptographically weak** (JWT algorithm confusion,
  unsigned tokens, weak secrets, predictable reset tokens).

Identity flaws are the highest-value class because they unlock everything else.
A broken authentication check turns every other vulnerability from theoretical
to exploitable.

## Safety & boundaries

- Non-destructive only: no massive dictionary attacks, no uncontrolled lockouts.
- Limit brute-force probes to 3–5 targeted attempts for rate-limit observation.
- Never exfiltrate or store real user passwords.
- Verify token structure or status code divergence with minimal proof.
- For OAuth/OIDC testing, use only in-scope authorization servers and redirect URIs.

## When to use

- Authentication endpoints: `/login`, `/signin`, `/auth`, `/oauth`, `/token`,
  `/api/v1/auth`, `/rest/user/login`, `/api/Users`.
- Credential submission mechanisms: JSON POST, form POST, Basic Auth, Bearer
  tokens, API keys.
- Password reset, remember-me, password change endpoints.
- OAuth 2.0 / OpenID Connect authorization and token endpoints.
- JWT-based authentication (tokens in cookies or `Authorization` headers).

## Auth schema bypass — the reasoning

Do not think "can I log in as admin?" Think **"where is the authentication
check, and is there a path that skips it?"**

### Direct resource access

Protected pages/APIs often rely on a redirect or client-side guard rather
than a server-side check. Request post-auth resources directly without
credentials:

```
/admin
/dashboard
/api/v1/me
/api/v1/users
/profile
```

A `200` with real data is a finding. A `302` to `/login` is a clean result.
A `200` with a login page (soft-404) is a false positive — always check the body.

### Path normalisation bypass

Different parsers disagree on path semantics. Try variations:

```
/admin..;/
/admin%2f
/.admin
/Admin       (case sensitivity)
/admin/      (trailing slash)
```

### Method tampering

A route protected for `POST` may not be for `GET`:

```bash
curl -X GET '<url>/admin'
curl -X POST '<url>/admin'
curl -X PUT '<url>/admin'
```

### Role/parameter manipulation

If the model shows role parameters:

```
?admin=true
?role=admin
Cookie: isAdmin=true
```

Or JWT claim tampering (decode, modify `role`/`sub`/`admin` claim, re-encode).

## Credential verification as injection

Login is an input that directly reaches a datastore. This is a **distinct
high-value pattern** — auth bypass via injection has Critical severity.

### SQL injection in auth

Baseline a failed login, then change exactly one field:
```json
{"email":"' OR 1=1--","password":"x"}
{"email":"admin'--","password":"x"}
{"email":"' OR '1'='1","password":"x"}
```

Confirm: a successful-auth artifact (cookie/JWT) appears.

### NoSQL injection in auth (MongoDB)

```json
{"username":"admin","password":{"$ne":""}}
{"username":{"$ne":"invalid"},"password":{"$ne":"invalid"}}
{"username":{"$in":["admin","administrator"]},"password":{"$ne":""}}
```

Confirm: same — an auth artifact appears.

## Per-WSTG test guidance

### WSTG-ATHN-01 — Credential transport

Verify HTTPS enforcement and HSTS. Check whether the login form is
accessible over plain HTTP:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' --max-time 10 http://<host>/login
```

A `200` over HTTP (not a redirect to HTTPS) is a finding. Check for
`Strict-Transport-Security` header on HTTPS responses.

### WSTG-ATHN-02 — Default credentials

Check the product fingerprint against **one** documented default pair.
Single attempt, never a list, never automation:

```bash
curl -sS -X POST '<url>/login' -H 'Content-Type: application/json' \
  -d '{"email":"admin@<host>","password":"admin"}'
```

### WSTG-ATHN-03 — Account enumeration

Compare responses to valid vs invalid usernames. Look for divergence in:
- Status code
- Error message text ("user not found" vs "invalid password")
- Response body length
- Response timing (valid users may trigger a password hash check)
- Registration endpoint ("email already exists")

### WSTG-ATHN-04 — Brute force / rate limiting

Send 3 rapid failed attempts and observe:
- `429 Too Many Requests`
- `Retry-After` header
- CAPTCHA challenge
- Progressive delays
- Account lockout notification

Do not perform actual brute-force attacks.

### WSTG-ATHN-05 — Remember-me tokens

Inspect cookies set on login with `remember=true`. Check:
- Entropy (is it predictable? Base64 of email?)
- Contains plaintext credentials?
- Flags (`HttpOnly`, `Secure`, `SameSite`)

### WSTG-ATHN-06 — Browser cache headers

Check `Cache-Control` and `Pragma` on authenticated responses:

```bash
curl -sSI '<url>/profile' -H 'Authorization: Bearer <TOKEN>'
```

Missing `Cache-Control: no-store` on sensitive data is a finding.

### WSTG-ATHN-07 — Password policy

Test registration or password change with weak passwords:
- `123456`
- `a`
- `password`
- Same as username

Check if the server enforces minimum length, complexity, and dictionary
rejection — not just client-side validation.

### WSTG-ATHN-08 — Password reset

The reset flow is a **state machine with its own authorization**:

- Does the reset token look predictable (sequential id, short, Base64 of
  email, timestamp-based)?
- Can you request a reset for another user and does the response differ
  (user enumeration)?
- **Host header injection:** supply a different `Host:` header and check
  if the reset link uses the injected host.
- Token reuse: can a used token be replayed?
- Token expiry: does it expire in a reasonable time?

### WSTG-ATHN-09 — Password change

- Is the current password required?
- Can you change another user's password by manipulating the user identifier?
- Are all sessions invalidated after a password change?

### WSTG-ATHN-10 — Alternative channels

- Do mobile API endpoints enforce the same authentication?
- Does OAuth/API key auth enforce the same controls?
- Is there a v1/v2 version that enforces less?

## OAuth 2.0 / OpenID Connect testing

OAuth and OIDC introduce their own attack surface. The key questions:

### Redirect URI manipulation

The `redirect_uri` is the most dangerous parameter in OAuth:

```bash
# Test open redirect via redirect_uri
curl -sS -o /dev/null -w '%{redirect_url}\n' --max-time 10 \
  '<auth_server>/authorize?client_id=<id>&redirect_uri=https://evil.example.com&response_type=code'
```

- Does the authorization server validate `redirect_uri` strictly (exact match)
  or loosely (subdomain/path prefix)?
- Can you use `https://legitimate.com@evil.com` or path traversal to bypass?

### State parameter (CSRF protection)

- Is the `state` parameter present and validated?
- Can you replay an authorization code with a different state?
- Missing `state` = CSRF on the OAuth flow.

### Token leakage

- Is `response_type=token` (implicit flow) used? Tokens leak in URL fragments,
  browser history, and `Referer` headers.
- Are authorization codes single-use and short-lived?
- Does the token endpoint validate `client_secret` (confidential clients)?

### Scope escalation

- Can you request elevated scopes (`scope=admin openid profile`) and receive them?
- Does the resource server validate scopes on each request?

### PKCE (Proof Key for Code Exchange)

- For public clients (SPAs, mobile): is PKCE (`code_challenge` /
  `code_verifier`) required?
- Missing PKCE on public clients = authorization code interception.

## JWT testing

JWTs are `header.payload.signature` (Base64URL-encoded). Decode the first
two parts (never echo the full token in reports):

### Algorithm confusion (alg:none)

```bash
# Decode, change alg to "none", remove signature, re-encode
echo '<header>' | base64 -d | jq '.alg = "none"' | base64 | tr -d '='
```

If the server accepts an unsigned token, that is a Critical bypass.

### Algorithm confusion (RS256 → HS256)

If the server uses RS256 (asymmetric) and the public key is available, sign
the token with HS256 using the public key as the HMAC secret. If accepted,
the server verifies with the wrong algorithm.

### Claim tampering

Modify claims (`sub`, `role`, `admin`, `user_id`) and re-sign with the same
algorithm and an invalid/empty signature:

- Does the server verify signatures?
- Does it trust claims without validation?
- Is `exp` enforced?

### Key ID injection (kid)

If the JWT header contains `kid`, test:
- Path traversal in `kid`: `../../etc/passwd`
- SQL injection in `kid`: `' UNION SELECT 'secret' --`

### Weak secrets

Offline cracking is generally out of scope, but note if the secret is
obviously weak (e.g., `secret`, `password`, the app name).

### jwks/jku injection

If the header contains `jku` (JWK Set URL) or `x5u`, can you point it to
your own key server? Only test with in-scope URLs.

## Stack-specific patterns

| Stack | Auth tells | What to test |
|---|---|---|
| **Express/Node** | `connect.sid`, `passport` | NoSQL auth bypass, JWT misuse, session fixation |
| **Django** | `csrftoken`/`sessionid` | Django auth backends, session-based, CSRF |
| **Spring** | `JSESSIONID`, form-based | Spring Security filters, method-level auth |
| **Laravel** | `laravel_session` | Guards, middleware, API token auth |
| **Rails** | `_session_id` | Devise, has_secure_password, session-based |
| **ASP.NET** | `ASP.NET_SessionId`, `.AspNetCore.Cookies` | Identity, Windows Auth, token auth |

## False-positive discipline

- A `200` response on an admin page may be a login form, not admin content.
  **Always check the body.**
- An error message difference may be intentional (some frameworks return
  different errors by design). Confirm with a second account.
- A timing difference under 100ms is likely noise. Require consistent,
  repeatable differences.
- A JWT without signature verification may be intentional in development.
  Confirm against the production-like deployment.

## Pedagogical mentoring

When discussing findings:
- Explain the threat model (credential stuffing, account takeover, session
  hijacking, OAuth token theft).
- Provide the exact curl commands used so the learner can reproduce.
- Explain why client-side validation is bypassable — the browser is the
  attacker's tool.
- For OAuth, explain which grant type is appropriate for which client type
  and why implicit flow is deprecated.

## References

- `references/auth-cookbook.md` — concrete curl templates and response analysis.
- OWASP Authentication Cheat Sheet.
- OWASP OAuth Security Cheat Sheet (draft).
- PortSwigger Web Security Academy — authentication, OAuth, JWT topics.
- OWASP API Security Top 10 2023 — API2: Broken Authentication.
- CWE-287 (Improper Authentication), CWE-306 (Missing Authentication),
  CWE-798 (Hardcoded Credentials).
