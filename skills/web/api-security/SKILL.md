---
name: api-security
description: >-
  Comprehensive testing methodology for REST, GraphQL, and gRPC APIs based on OWASP WSTG and
  OWASP API Security Top 10 (2023). Covers API discovery, Object Level Authorization (BOLA),
  Broken Object Property Level Authorization (BOPLA/Mass Assignment/Excessive Data Exposure),
  Broken Function Level Authorization (BFLA), Unrestricted Resource Consumption, GraphQL introspection
  and complexity abuse, API version drift, and authentication flaws in API architectures.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-APIT
    - WSTG-APIT-01
    - WSTG-APIT-02
    - WSTG-APIT-03
    - WSTG-BUSL
    - WSTG-BUSL-01
    - WSTG-BUSL-02
    - WSTG-BUSL-03
    - WSTG-BUSL-04
    - WSTG-BUSL-05
    - WSTG-BUSL-06
    - WSTG-BUSL-07
    - WSTG-BUSL-08
    - WSTG-BUSL-09
---

# Elaborate API Security Testing & Audit Methodology

## Why API Security Breaks

Modern web applications are decoupled into front-end SPA/mobile applications and back-end REST, GraphQL, or gRPC APIs. API security breaks primarily because:
- **APIs expose business logic and data structures directly:** Unlike traditional server-side rendered HTML, APIs return raw structured data objects (JSON/XML). Front-ends rely on client-side filtering, while back-end APIs often omit property-level or object-level authorization checks.
- **Granular authorization is complex:** Enforcing authorization on every object property, nested relation, and verb endpoint requires consistent middleware or policy enforcement. Missing checks lead to **BOLA (Broken Object Level Authorization)** and **BOPLA (Broken Object Property Level Authorization)**.
- **GraphQL query flexibility introduces unique attack vectors:** Single-endpoint GraphQL APIs shift query construction to the client. Without depth/complexity limits, introspection controls, or field-level authorization, attackers can perform data exfiltration or Denial of Service.
- **API Versioning Drift:** Legacy versions (`/v1/`, `/v2/`) remain exposed without the security controls applied to current versions (`/v3/`).

## Operational Safety & Scope Discipline

- **Non-destructive testing:** Avoid sending destructive state mutations or resource exhaustion queries (e.g., deeply nested GraphQL queries or infinite pagination limits) on production targets.
- **Dual-account authorization testing:** Perform BOLA and privilege escalation tests using strictly controlled test accounts (User A and User B).
- **Rate Limit & Resource Consumption probes:** Use minimal request bursts (3-5 requests) to detect rate-limiting headers or missing limits without causing DoS.

---

## Comprehensive API Security Taxonomy & Methodology

### 1. API Discovery & Surface Mapping

Before conducting targeted security probes, map the complete API surface area:

#### OpenAPI / Swagger Schema Discovery
Search for exposed API documentation and specification endpoints:
- `/swagger.json`, `/swagger/v1/swagger.json`, `/openapi.json`, `/api-docs`, `/v3/api-docs`
- Analyze schemas for hidden endpoints, administrative endpoints, deprecated fields, and internal parameters.

#### GraphQL Introspection & Schema Harvesting
Test if GraphQL introspection is enabled:
```graphql
query IntrospectionQuery {
  __schema {
    queryType { name }
    mutationType { name }
    subscriptionType { name }
    types {
      name
      kind
      fields {
        name
        type { name kind }
      }
    }
  }
}
```
If full introspection is disabled, test **field suggestion probes** (submitting typos to trigger "Did you mean ...?" schema hints).

#### API Endpoint & Version Enumeration
Identify API versioning patterns (`/api/v1/`, `/api/v2/`, `/api/v3/`) and format variations (`.json`, `.xml`).

---

### 2. Broken Object Level Authorization — BOLA (API1:2023)

BOLA occurs when an API endpoint accepts an object identifier from the client but fails to validate that the authenticated user owns or has explicit permission to access that specific object.

#### Methodology
1. **Identify Object References:** Locate parameters containing IDs in paths (`/api/v1/accounts/{id}`), query strings (`?user_id=123`), or JSON bodies (`{"document_id": "456"}`).
2. **Execute Cross-Account Access:** Request User B's object ID using User A's active session/token.
3. **Test Numeric, UUID, and Composite Identifiers:**
   - Sequential IDs (`101` -> `102`)
   - UUIDs (Harvest UUIDs from public endpoints, search results, or secondary channels)
   - Encoded identifiers (Base64, hex, or hashes of known values)
4. **Test All HTTP Verbs:** BOLA often exists on `PUT`, `PATCH`, or `DELETE` even if `GET` is protected.

---

### 3. Broken Object Property Level Authorization — BOPLA (API3:2023)

BOPLA encompasses both **Excessive Data Exposure** (read side) and **Mass Assignment** (write side).

#### Excessive Data Exposure (Read BOPLA)
APIs often return full database objects to the client, relying on the SPA or mobile application to render only a subset of fields.
- **Probe:** Inspect raw HTTP JSON responses for sensitive properties not displayed in the UI (e.g., `password_hash`, `ssn`, `is_admin`, `internal_notes`, `credit_card_last4`).
- **Impact:** Information disclosure of sensitive PII or internal system fields.

#### Mass Assignment / Unauthorized Property Immutability (Write BOPLA)
APIs bind client-provided JSON payloads directly to internal data models or database records without filtering allowed properties.
- **Probe:** Inject administrative or sensitive fields into `POST`, `PUT`, or `PATCH` requests:
  ```json
  {
    "username": "userA",
    "email": "userA@example.com",
    "role": "admin",
    "isAdmin": true, "is_verified": true, "balance": 999999
  }
  ```
- **Verification:** Check if the response or a subsequent `GET` request confirms that the injected property was saved.

---

### 4. Broken Function Level Authorization — BFLA (API5:2023)

BFLA occurs when administrative or privileged API functions are accessible to regular users due to missing authorization checks on specific endpoints or HTTP methods.

#### Methodology
1. **Identify Administrative Endpoints:** Locate privileged routes (e.g., `/api/admin/users`, `/api/v1/export/all`, `/api/system/config`).
2. **Execute Requests with Regular User Token:** Send requests to administrative endpoints using a low-privileged user account.
3. **HTTP Verb Tampering:** If `GET /api/users/123` is allowed for regular users but `DELETE /api/users/123` should be admin-only, attempt the `DELETE` request as a regular user.

---

### 5. GraphQL Specific Vulnerability Methodology

GraphQL APIs require specialized security evaluation distinct from traditional REST APIs:

#### A. Introspection & Schema Disclosure
Verify whether the schema is exposed publicly via `__schema` or `__type` queries.

#### B. GraphQL Batching & Query Aliasing Abuse
GraphQL allows multiple queries or operations in a single HTTP request, potentially bypassing client-side rate limits or web application firewalls:
```graphql
# Query Aliasing (Bypassing rate limits for credential stuffing or BOLA)
query {
  user1: user(id: "101") { id email }
  user2: user(id: "102") { id email }
  user3: user(id: "103") { id email }
}
```

#### C. Deeply Nested Queries & Denial of Service
Test whether the GraphQL engine enforces query depth and complexity limits:
```graphql
query DeepNested {
  user {
    friends {
      friends {
        friends {
          friends {
            name
          }
        }
      }
    }
  }
}
```
If the server attempts to resolve arbitrarily deep queries without returning a complexity/depth error, it is vulnerable to resource exhaustion.

#### D. GraphQL Field-Level Authorization
In GraphQL, authorization must be enforced per-field by resolvers. Test if sensitive fields (e.g., `user { email ssn passwordHash }`) can be queried by unauthorized roles.

---

### 6. Unrestricted Resource Consumption & Rate Limiting (API4:2023)

APIs must restrict request rates, execution timeouts, payload sizes, and record limits to prevent resource starvation.

#### Probing Controls
- **Pagination Limits:** Request extreme page sizes (`?limit=1000000` or `?size=-1`) to evaluate memory allocation limits.
- **Rate Limit Headers:** Check for standard rate-limiting headers:
  `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, or `Retry-After`.
- **Payload Size Limits:** Check if the API accepts excessively large JSON payloads or multi-megabyte requests without `413 Payload Too Large`.

---

### 7. API Version Drift & Security Misconfiguration (API8:2023, API9:2023)

#### Version Drift
Developments and patches applied to `/api/v3/` may be missing in legacy endpoints `/api/v1/` or `/api/v2/`.
- **Probe:** Replay requests against older version prefixes (`/api/v1/`, `/v1/`, `/v0.9/`).

#### Content-Type & Format Mismatch
- Change `Content-Type: application/json` to `application/xml` or `application/x-www-form-urlencoded` to test if alternative parsers are active and less secure (e.g., triggering XXE via XML parsers).

---

## Summary Signal & Decision Matrix

| Vulnerability | Primary Vector / Signal | Target Severity |
|---|---|---|
| **BOLA (API1)** | User A token retrieves/modifies User B object ID | **Critical** |
| **BOPLA (Excessive Data)** | Sensitive internal properties (`password_hash`, `ssn`) present in JSON | **Medium / High** |
| **BOPLA (Mass Assignment)** | Injected property (`"role":"admin"`) saved to database | **Critical** |
| **BFLA (API5)** | Regular user token executes `/api/admin/*` endpoint | **Critical** |
| **GraphQL Introspection** | Complete schema returned via `__schema` query | **Low / Info** |
| **GraphQL Aliasing / Batching** | Multiple operations executed in single request without limit | **Medium** |
| **GraphQL Unlimited Depth** | Deeply nested query evaluated without depth limit error | **Medium / High** |
| **Unrestricted Pagination** | `?limit=999999` returns massive dataset without capping | **Medium** |

---

## References

- `references/api-cookbook.md` — Concrete recipes and requests for API security auditing.
- OWASP API Security Top 10 (2023 Edition).
- OWASP GraphQL Cheat Sheet.
- OWASP REST Security Cheat Sheet.
- OWASP WSTG v4.2 — Business Logic & API Testing sections.
