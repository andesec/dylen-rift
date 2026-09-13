---
name: microservices-gateway-security
description: >-
  Detect and verify vulnerabilities arising from frontend/backend separation, microservice architectures,
  and API Gateways using OWASP WSTG methodology. Covers API Gateway auth desynchronization, HTTP Request Smuggling,
  internal header spoofing (X-Forwarded-For, X-User-Id, X-Authenticated-User), route leakage / proxy path traversal,
  BFF (Backend-For-Frontend) token leaks, and microservice trust boundary violations.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-BUSL
    - WSTG-BUSL-01
    - WSTG-CONFIG-08
    - WSTG-ATHZ-02
---

# Microservices & API Gateway Security Testing Methodology

## Why Microservice & Gateway Architecture Breaks

Modern web architectures separate client-side applications (SPAs, Mobile) from back-end microservices using an **API Gateway** or **Backend-For-Frontend (BFF)** layer. Security breaks in distributed architectures due to **trust boundary assumptions and parser desynchronization**:

- **Gateway vs Microservice Auth Desynchronization:** The API Gateway validates authentication (e.g. checks a JWT or session) and forwards the request to internal microservices with internal headers (`X-User-Id`, `X-Roles`). If an internal microservice is exposed directly or if the gateway fails to strip client-supplied `X-User-Id` headers, attackers can **spoof identity headers directly**.
- **Proxy & Gateway Path Traversal / Route Leakage:** API Gateways route incoming requests based on path prefixes (`/api/service-a/`). Parser differentials between the gateway and internal services (e.g., Nginx, Envoy, Spring Cloud Gateway) allow attackers to use matrix parameters (`..;/`) or encoding tricks to access internal-only endpoints (`/api/service-a/..;/admin/internal`).
- **HTTP Request Smuggling & Protocol Downgrade:** When an edge proxy/gateway forwards requests to back-end microservices over HTTP/1.1 or HTTP/2 downgrades, discrepancies in parsing `Content-Length` (CL) and `Transfer-Encoding` (TE) headers allow attackers to **smuggle requests**, hijack other users' requests, or bypass gateway security rules.
- **BFF & Internal Secret Leakage:** BFFs or edge proxies leak internal service tokens, internal URL schemes, or tracing metadata (`X-B3-TraceId`, `X-Envoy-Upstream-Service-Time`) in response headers.
- **Inconsistent Access Control Across Microservices:** Service A enforces JWT signature validation, but Service B (reachable via the same gateway or internal routing) assumes the gateway already validated the JWT and skips verification.

## Safety & Scope Discipline

- **Non-Destructive Smuggling Probes:** Use non-destructive request smuggling probes (detecting timeout/delay differentials or safe header reflection) without disrupting socket connections for other users.
- **Header Spoofing Probes:** Use designated test accounts to verify whether injected internal identity headers (`X-User-Id: 102`) override authenticated sessions.

---

## Core Testing Methodology

### 1. Internal Identity & Context Header Spoofing

In microservice architectures, API Gateways strip external credentials and pass sanitized internal identity headers downstream (e.g. `X-User-Id`, `X-User-Email`, `X-Roles`, `X-Authenticated-User`).

#### Probing Method
1. **Identify Internal Header Patterns:** Inspect error messages, debug responses, or open-source gateway configs for identity header conventions (`X-User-Id`, `X-User-Roles`, `X-Consumer-ID`, `X-Client-ID`).
2. **Inject Identity Headers:** Send an authenticated or unauthenticated request containing client-supplied identity headers:
   ```bash
   curl -sS -X GET '<url>/api/v1/profile' \
     -H 'Authorization: Bearer <USER_A_TOKEN>' \
     -H 'X-User-Id: user-b-id' \
     -H 'X-Roles: admin'
   ```
3. **Verify Header Stripping:** If the backend microservice trusts `X-User-Id: user-b-id` over the bearer token, the gateway **failed to strip client-supplied internal headers**, leading to **Account Takeover / Privilege Escalation**.

---

### 2. Gateway Route Leakage & Proxy Path Traversal

API Gateways map external paths to internal microservices. Path resolution differences allow reaching internal microservice routes.

#### Probing Method
Test path traversal variations against gateway endpoints:
```bash
# Matrix parameter traversal (Spring Cloud Gateway / Tomcat)
curl -sS '<url>/api/v1/public/..;/admin/internal'

# URL encoding variations
curl -sS '<url>/api/v1/public/%2e%2e/admin'
curl -sS '<url>/api/v1/public/%252e%252e/admin'

# Double slash / slash normalization
curl -sS '<url>/api/v1//admin'
```
*Analysis:* `200 OK` returning internal microservice health, metrics, or administrative data -> **Gateway Route Leakage / Path Traversal (High/Critical)**.

---

### 3. HTTP Request Smuggling & Gateway Desynchronization

When a front-end gateway and back-end microservice interpret request boundaries differently:

#### Common Smuggling Patterns
- **CL.TE:** Front-end uses `Content-Length`, Back-end uses `Transfer-Encoding`.
- **TE.CL:** Front-end uses `Transfer-Encoding`, Back-end uses `Content-Length`.
- **TE.TE:** Both support `Transfer-Encoding`, but one can be induced to ignore it via obfuscation (`Transfer-Encoding: chunked`, `Transfer-Encoding: x`).

#### Detection Method
Send a differential timing probe where an ambiguous request causes the back-end to wait for additional data:
```http
POST / HTTP/1.1
Host: <target>
Content-Length: 4
Transfer-Encoding: chunked

0

G
```
*Analysis:* If the response delays significantly (timeout), the back-end is waiting for the missing bytes specified by `Content-Length` while the front-end forwarded the request based on `Transfer-Encoding`.

---

### 4. IP Spoofing via Gateway Headers (`X-Forwarded-For`)

Microservices relying on IP-based rate limiting or access controls often check `X-Forwarded-For` or `X-Real-IP`.

#### Probing Method
```bash
curl -sS '<url>/api/v1/protected' \
  -H 'X-Forwarded-For: 127.0.0.1' \
  -H 'X-Originating-IP: 127.0.0.1' \
  -H 'X-Remote-IP: 127.0.0.1' \
  -H 'X-Client-IP: 127.0.0.1'
```
*Analysis:* If IP-restricted endpoints or rate limits are bypassed -> **Gateway Header IP Spoofing (Medium/High)**.

---

## References

- `references/microservices-cookbook.md` — Concrete recipes for header spoofing, route leakage, and smuggling probes.
- OWASP API Security Top 10 (2023 Edition) — API7: Server-Side Request Forgery & API10: Unsafe Consumption of APIs.
- PortSwigger Web Security Academy — HTTP Request Smuggling.
