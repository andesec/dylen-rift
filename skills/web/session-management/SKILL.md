---
name: session-management
description: >-
  Detect and verify session management vulnerabilities across web applications and APIs
  using OWASP WSTG methodology. Covers session token generation and structure analysis,
  cookie security attributes (HttpOnly, Secure, SameSite), session fixation, Cross-Site
  Request Forgery (CSRF), session expiration and server-side termination, JWT token
  validation and lifecycle, and session replay/cross-context binding testing.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-SESS
    - WSTG-SESS-01
    - WSTG-SESS-02
    - WSTG-SESS-03
    - WSTG-SESS-04
    - WSTG-SESS-05
    - WSTG-SESS-06
    - WSTG-SESS-07
    - WSTG-SESS-08
    - WSTG-SESS-09
---

# Session Management Testing Methodology

## Why it breaks

Sessions serve as bearer tokens: **whoever presents a valid session token is treated as the authenticated user**. Session management breaks when:
- **Token generation is predictable or structured insecurely:** Token values can be guessed, calculated, or decoded without a secret key.
- **Session state is not properly bound or invalidated:** Tokens remain active after logout or password reset, or can be bound to an unauthenticated session prior to login (Fixation).
- **Cookie security controls are missing:** Lack of `HttpOnly`, `Secure`, or strict `SameSite` policies allows session theft via XSS or CSRF.
- **CSRF protections are absent or bypassable:** State-changing requests rely solely on ambient credentials (cookies) without unpredictable, per-request/per-session tokens or `SameSite` defenses.

## Safety & Boundaries

- Non-destructive only: Do not attempt to invalidate sessions of unassociated real users.
- Use distinct test accounts (User A, User B) to perform cross-session replay and fixation checks.
- Bound token analysis to structural inspection and entropy checks—do not execute automated high-volume token guessing against live targets.

## Core Testing Methodology

### 1. Session Token Analysis & Entropy (WSTG-SESS-01, 02)

Assess the construction, randomness, and structure of issued tokens (cookies, headers, JWTs):
- **Inspect Format:** Determine if the token is opaque (random string) or structured (JSON, Base64, JWT).
- **Decode Structured Tokens:** Look for user identifiers, timestamps, or roles embedded in plain text or Base64.
- **Evaluate Randomness/Entropy:** Tokens must have at least 64-128 bits of cryptographically secure randomness.

### 2. Cookie Security Attributes (WSTG-SESS-02)

Examine `Set-Cookie` directives returned during authentication or session creation:
- **`HttpOnly`:** Ensures the cookie cannot be accessed via client-side scripts (`document.cookie`), mitigating XSS-based session theft.
- **`Secure`:** Ensures the cookie is only transmitted over HTTPS connections, preventing plaintext exposure over HTTP.
- **`SameSite`:** Controls cross-site request behavior (`Strict`, `Lax`, `None`). Missing or `SameSite=None` without proper CSRF defenses increases exposure to cross-site attacks.
- **Prefixes:** Verify usage of `__Host-` or `__Secure-` cookie prefixes for high-security sessions.

### 3. Session Fixation (WSTG-SESS-03)

Test whether the application issues a session identifier before authentication and fails to change/renew it upon successful login:
1. Obtain an unauthenticated session token (pre-login).
2. Authenticate using valid credentials while maintaining the pre-login token.
3. Check if the session token changes post-login. If the post-login session token remains identical to the pre-login token, the application is vulnerable to **Session Fixation**.

### 4. Cross-Site Request Forgery — CSRF (WSTG-SESS-05)

Test whether state-changing operations (profile updates, password changes, transactions) can be triggered by third-party sites using ambient session credentials:
- **Presence of Anti-CSRF Tokens:** Check if requests require a unique, unpredictable parameter (e.g., `csrf_token`, `_csrf`, `X-CSRF-Token`).
- **Token Validation Rigor:**
  - Remove the anti-CSRF token entirely—does the request succeed?
  - Replace the token with an invalid/random value—is it rejected?
  - Swap the token with a token from a different user's session—is it rejected?
- **SameSite Interactions:** If anti-CSRF tokens are missing, evaluate if `SameSite=Strict` or `SameSite=Lax` prevents top-level or cross-site POST submissions.

### 5. Session Expiration & Termination (WSTG-SESS-06, 07)

Evaluate server-side revocation and lifecycle management:
- **Server-Side Logout Verification (WSTG-SESS-06):** Send a logout request, then replay a previously valid request using the old session token. A `200 OK` with sensitive data indicates client-only logout (token remains valid server-side).
- **Idle & Absolute Timeout (WSTG-SESS-07):** Verify if sessions expire automatically after a specified period of inactivity (idle timeout) and after a maximum lifetime (absolute timeout).

### 6. Session Overlap & Cross-Context Replay (WSTG-SESS-08, 09)

- **Concurrent Sessions:** Test if logging in from a new device/browser invalidates existing active sessions (if required by business logic).
- **Context Binding:** Test whether session tokens are bound to specific context elements (e.g., User-Agent, Client IP) or can be replayed across completely different network locations.

## Stack-Specific Behaviors

| Stack | Session Mechanism | Key Things to Verify |
|---|---|---|
| **Express / Node.js** | `express-session`, `connect.sid` | Default secret strength, `resave`, `saveUninitialized`, cookie flags |
| **Django / Python** | `django_language`, `sessionid` | `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_HTTPONLY` |
| **Spring Boot / Java** | `JSESSIONID` | Server-side session invalidation on logout, Spring Security CSRF protection |
| **Laravel / PHP** | `laravel_session`, `X-XSRF-TOKEN` | Encrypted cookies, session driver config (`database`, `redis`), `VerifyCsrfToken` middleware |

## References

- `references/session-cookbook.md` — Concrete command recipes for session testing.
- OWASP Session Management Cheat Sheet.
- OWASP Cross-Site Request Forgery (CSRF) Prevention Cheat Sheet.
- OWASP WSTG v4.2 — Section 4.8 (Session Management Testing).
