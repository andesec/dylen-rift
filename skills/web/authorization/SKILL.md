---
name: authorization
description: >-
  Detect and verify authorization vulnerabilities across web applications and
  APIs using OWASP WSTG methodology. Use when testing Insecure Direct Object
  References (IDOR/BOLA), horizontal and vertical privilege escalation, path
  traversal, directory traversal, force browsing to admin functions, HTTP method
  tampering, mass assignment, tenant isolation, and role-based access control
  flaws. Covers the three authorization questions, model-driven testing,
  false-positive discipline, and stack-specific patterns.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-ATHZ
    - WSTG-ATHZ-01
    - WSTG-ATHZ-02
    - WSTG-ATHZ-03
    - WSTG-ATHZ-04
---

# Authorization Testing Methodology

## Why it breaks

Authorization fails when:
- The server **checks who you are but not what you're allowed to do** — identity
  without access control.
- The access check happens **at the wrong layer** — a UI hides the button but
  the API accepts the request.
- An object identifier **is the only gate** — predictable IDs with no ownership
  check.
- Enforcement is **inconsistent across methods, versions, or formats** — `GET`
  is protected but `PUT` is not, v1 is locked down but v2 is not.

Authorization bugs are the most common API vulnerability (OWASP API Security
Top 10 2023: API1 BOLA, API3 Broken Object Property Level Authorization,
API5 Broken Function Level Authorization). They are high-yield for testing
because most APIs enforce authentication but fail on authorization.

## Safety & boundaries

- Non-destructive only: modify requests, don't delete or corrupt data.
- Use two test accounts (different privilege levels). Never impersonate
  real users.
- For IDOR/BOLA: access only your own and the test account's objects.
- Never attempt mass enumeration of identifiers.

## The three authorization questions

Every authorization test answers three questions:

1. **Who am I?** (identity — which principal is making the request)
2. **What am I asking to do?** (action — which HTTP method and endpoint)
3. **Where does the server check it?** (enforcement — server-side ACL,
   middleware, database query, or nothing)

Most bugs exist because #3 is missing. The server knows who you are (you have
a valid session) but doesn't check whether you're *allowed* to access the
resource or perform the action.

## Core test vectors

### 1. IDOR / BOLA — Broken Object Level Authorization (WSTG-ATHZ-01, API1:2023)

This is the single highest-yield authorization test. The question: **"If I
change the object identifier, can I access another user's data?"**

#### Method

1. **Authenticate as User A.** Perform a normal action that returns your
   own object (profile, order, document).
2. **Capture the identifier.** Note the object ID in the URL path, query
   parameter, or JSON body (`/api/users/123`, `?orderId=456`,
   `{"id": "789"}`).
3. **Substitute User B's identifier.** Change only the ID — keep User A's
   session/token.
4. **Compare the response** to the baseline.

#### What you're looking for

| Response | Interpretation |
|---|---|
| `200` with User B's data | **Finding** — missing ownership check. Critical if PII/financial. |
| `403` / `401` | **Clean** — server enforces ownership. |
| `200` but your own data | **Not IDOR** — the ID was ignored; server uses session. |
| `404` | **Ambiguous** — could be missing or access-denied. Test with a valid B ID. |
| `200` with empty body | **Not confirmed** — need B's actual data to confirm. |

#### Where IDOR hides

- **GET endpoints** — viewing another user's profile, order, document.
- **PUT/PATCH endpoints** — modifying another user's settings.
- **DELETE endpoints** — deleting another user's data (test with caution).
- **File downloads** — `/api/files/<uuid>` with no ownership check.
- **Nested resources** — `/api/users/123/orders/456` — change both IDs.

#### Identifier types

- Sequential integers (`1`, `2`, `3`) — trivially predictable.
- UUIDs — not predictable but often leaked in other responses.
- Encoded values — Base64, hex-encoded, hashed — decode and check.

### 2. Horizontal privilege escalation (WSTG-ATHZ-01)

Same role, different identity. User A accessing User B's resources:

- Same IDOR method but across two accounts with equal privileges.
- Test on every CRUD endpoint the application exposes.

### 3. Vertical privilege escalation (WSTG-ATHZ-03)

Lower role accessing higher-role functionality:

- **Force browsing:** request admin endpoints with a non-admin session.
  The model typically reveals admin paths during research.
- **Role parameter injection:** if the API accepts a `role` or `isAdmin`
  field, try submitting it in a registration or profile update request.
- **HTTP method tampering:** a route protected for `POST` may accept `GET`
  or `PUT` without authorization.

### 4. Path traversal / directory traversal (WSTG-ATHZ-01)

The server resolves a file path using user input without normalisation:

```
/api/files?name=../../../etc/passwd
/api/files?name=..%2f..%2f..%2fetc%2fpasswd
/api/files?name=....//....//....//etc/passwd
/download?file=..\..\..\..\windows\win.ini
```

#### Parser differentials

When a reverse proxy (nginx, Apache, Cloudflare) sits in front of the app,
they may parse paths differently:

```
/admin..;/               (Spring will resolve this; nginx will not)
/admin%2f                (some proxies normalise, app may not)
/Admin                   (case-insensitive filesystem, case-sensitive ACL)
/admin/                  (trailing slash — different route in some frameworks)
```

### 5. HTTP method tampering (WSTG-ATHZ-02)

Test whether the same endpoint responds differently to different methods:

```
GET /admin         → 403
POST /admin        → ???
PUT /admin         → ???
OPTIONS /admin     → ???
HEAD /admin        → ???
PATCH /admin       → ???
```

Some frameworks require explicit method restrictions; default configurations
may allow all methods.

### 6. Mass assignment / excessive data exposure (API3:2023)

The server accepts and applies fields that the client should not control:

```json
// Normal user update
{"name": "User A"}

// Mass assignment attempt
{"name": "User A", "role": "admin"}
{"name": "User A", "isAdmin": true}
{"name": "User A", "balance": 99999}
{"name": "User A", "email_verified": true}
```

#### Header-based path overrides

Some reverse proxies support override headers:

```bash
curl -sS -X POST '<url>/public' \
  -H 'X-Original-URL: /admin' \
  -H 'Authorization: Bearer <TOKEN>'

curl -sS -X POST '<url>/public' \
  -H 'X-Rewrite-URL: /admin' \
  -H 'Authorization: Bearer <TOKEN>'
```

### 7. Function-level access control (WSTG-ATHZ-03, API5:2023)

Admin or privileged endpoints that should be restricted:

- Identify admin surfaces from the model (admin panels, user management,
  configuration endpoints, bulk operations).
- Request them with a regular-user session.
- Check the response: `200` with admin functionality → Critical.

### 8. Tenant isolation (multi-tenant applications)

If the application serves multiple tenants (organizations, companies):

- Authenticate as Tenant A.
- Request Tenant B's resources using B's identifiers.
- This is a cross-tenant IDOR with Critical impact (data breach).

## Model-driven testing

Authorization testing is most effective when driven by the application model
from the research phase:

- **Endpoints** — every API endpoint is a potential IDOR target.
- **Roles** — know the roles the application supports (user, admin, manager,
  readonly). Test each privilege boundary.
- **Object relationships** — if users own orders and orders contain items,
  test at every level: user ID, order ID, item ID.
- **Functionality map** — admin vs user functionality. Attempt cross-boundary
  access.

## False-positive discipline

| Observation | Likely false positive? | How to clear |
|---|---|---|
| `200` on admin URL | Could be login page (soft-404) | **Check the response body** — is it admin content? |
| `200` on IDOR attempt | Could be your own data | **Check for User B's identifiable data** in the response |
| `404` on IDOR | Could be access denied | **Test with a known-valid B ID** |
| Mass assignment `200` | Could be field ignored | **Retrieve the object and verify the field changed** |
| `403` then `200` after method change | Could be different route | **Verify the `200` contains privileged content** |

## Stack-specific patterns

| Stack | Authorization pattern | What to test |
|---|---|---|
| **Express/Node** | Middleware chain — `isAdmin` middleware | Missing middleware on individual routes |
| **Django** | Decorator-based (`@login_required`, `@permission_required`) | Missing decorator on views |
| **Spring** | Method-level (`@PreAuthorize`) or filter chain | Method-level gaps, SpEL injection in expressions |
| **Laravel** | Policy/Gate pattern, middleware | Missing policy checks on API routes |
| **Rails** | `before_action` + Pundit/CanCanCan | Missing `authorize` call in controller actions |

## Reporting

- Map findings to WSTG-ATHZ-01 (IDOR/path traversal), WSTG-ATHZ-02
  (auth schema bypass/method tampering), WSTG-ATHZ-03 (privilege escalation),
  WSTG-ATHZ-04 (directory traversal).
- Cross-reference with OWASP API Security Top 10: API1 (BOLA), API3 (BOPLA),
  API5 (BFLA).
- Include the exact request/response pair with both principals' credentials.
- Severity: horizontal access to PII = Critical; vertical escalation to
  admin = Critical; mass assignment of non-privilege fields = Medium.

## References

- `references/authz-cookbook.md` — concrete curl templates and response analysis.
- OWASP Authorization Cheat Sheet.
- OWASP API Security Top 10 2023 — API1, API3, API5.
- PortSwigger Web Security Academy — access control topics.
- CWE-639 (IDOR), CWE-284 (Improper Access Control), CWE-862 (Missing
  Authorization), CWE-863 (Incorrect Authorization).
