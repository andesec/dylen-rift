# Elaborate API Security Testing & Audit Cookbook

Concrete recipes for auditing REST and GraphQL APIs.
Substitute real in-scope values for `<url>`, `<USER_A_TOKEN>`, `<USER_B_TOKEN>`, and object IDs.

---

## 1. OpenAPI / API Schema Discovery

### Search for exposed API specifications
```bash
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/swagger.json'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/openapi.json'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/v3/api-docs'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/api-docs'
```

### Analysis
- `200 OK` returning JSON/YAML specification -> Inspect schema for unlinked endpoints, administrative endpoints, deprecated fields, and parameter specifications.

---

## 2. BOLA / IDOR on API Endpoints (API1:2023)

### Baseline: User A accesses User A's object
```bash
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/v1/users/user-a-id/orders' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'
```

### Probe: User A accesses User B's object
```bash
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/v1/users/user-b-id/orders' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'
```

### BOLA on Mutation Endpoints (`PUT`/`PATCH`/`DELETE`)
```bash
curl -sS -X DELETE -w '\n%{http_code}' --max-time 15 '<url>/api/v1/documents/doc-b-id' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'
```

### Analysis
- `200 OK` returning User B's object or confirming deletion -> **BOLA Vulnerability Confirmed (Critical)**.
- `403 Forbidden` / `401 Unauthorized` -> Access control enforced (Clean).

---

## 3. Excessive Data Exposure — Read BOPLA (API3:2023)

### Retrieve API resource and inspect full JSON response
```bash
curl -sS --max-time 15 '<url>/api/v1/users/me' \
  -H 'Authorization: Bearer <USER_A_TOKEN>' | python3 -m json.tool
```

### Analysis
- Check JSON output for sensitive properties not displayed in the UI:
  - `"password_hash"`, `"salt"`, `"ssn"`, `"role"`, `"is_admin"`, `"credit_card_cvv"`, `"internal_flags"`.
- If sensitive internal properties are returned in response -> **Excessive Data Exposure (Medium/High)**.

---

## 4. Mass Assignment — Write BOPLA (API3:2023)

### Send POST/PUT request with injected administrative properties
```bash
curl -sS -X PUT -w '\n%{http_code}' --max-time 15 '<url>/api/v1/users/me' \
  -H 'Authorization: Bearer <USER_A_TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{
    "username": "userA",
    "email": "userA@example.com",
    "role": "administrator",
    "isAdmin": true,
    "is_verified": true, "balance": 99999
  }'
```

### Verify persistence via GET request
```bash
curl -sS --max-time 15 '<url>/api/v1/users/me' \
  -H 'Authorization: Bearer <USER_A_TOKEN>' | grep -i 'isAdmin\|role\|is_verified'
```

### Analysis
- Response reflects updated `"isAdmin": true` or `"role": "administrator"` -> **Mass Assignment Privilege Escalation (Critical)**.

---

## 5. Broken Function Level Authorization — BFLA (API5:2023)

### Low-privileged user accessing administrative API routes
```bash
# Export all users
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/v1/admin/export-users' \
  -H 'Authorization: Bearer <REGULAR_USER_TOKEN>'

# Change system configuration
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/v1/admin/config' \
  -H 'Authorization: Bearer <REGULAR_USER_TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{"maintenance_mode": true}'
```

### Analysis
- `200 OK` with data or successful execution -> **BFLA Vulnerability (Critical)**.
- `403 Forbidden` -> Clean.

---

## 6. GraphQL Security Audit Recipes

### Recipe A: Full Introspection Probe
```bash
curl -sS -X POST --max-time 15 '<url>/graphql' \
  -H 'Content-Type: application/json' \
  -d '{"query":"{ __schema { types { name fields { name } } } }"}'
```
*Analysis:* `200 OK` returning full type definition -> Introspection enabled (Informational/Low).

---

### Recipe B: GraphQL Query Aliasing / Batching Probe
```bash
curl -sS -X POST --max-time 15 '<url>/graphql' \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "query { q1: user(id: \"1\") { id email } q2: user(id: \"2\") { id email } q3: user(id: \"3\") { id email } }"
  }'
```
*Analysis:* If all 3 queries execute in a single HTTP request without rate-limiting -> Batching / Aliasing allowed (Medium).

---

### Recipe C: GraphQL Query Depth Limit Probe
```bash
curl -sS -X POST --max-time 15 '<url>/graphql' \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "query { user { friends { friends { friends { friends { id } } } } } }"
  }'
```
*Analysis:*
- `200 OK` returning deeply nested object -> Missing query depth limiting (Medium/High).
- Error containing `"query exceeds maximum depth"` -> Depth limiting active (Clean).

---

### Recipe D: GraphQL Field-Level BOLA / Authorization Probe
```bash
curl -sS -X POST --max-time 15 '<url>/graphql' \
  -H 'Authorization: Bearer <USER_A_TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "query { user(id: \"user-b-id\") { id email ssn role } }"
  }'
```
*Analysis:* `200 OK` returning User B's email/ssn -> Field-level BOLA in GraphQL resolver (Critical).

---

## 7. Unrestricted Resource Consumption (API4:2023)

### Test for missing pagination limits
```bash
curl -sS -w '\n%{http_code} %{size_download} bytes\n' --max-time 15 \
  '<url>/api/v1/products?limit=1000000' \
  -H 'Authorization: Bearer <USER_TOKEN>'
```

### Analysis
- `200 OK` returning hundreds of megabytes or thousands of records without capping limit -> **Unrestricted Resource Consumption (Medium/High)**.
- Server caps limit automatically (e.g. returns max 100 items) -> Clean.

---

## 8. API Version Drift Probing (API9:2023)

### Replay modern endpoint against legacy version prefixes
```bash
# Modern endpoint (secure)
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/api/v3/users/user-b-id' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'

# Legacy endpoints (testing for missing access controls)
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/api/v1/users/user-b-id' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'

curl -sS -w '\n%{http_code}' --max-time 10 '<url>/v1/users/user-b-id' \
  -H 'Authorization: Bearer <USER_A_TOKEN>'
```

### Analysis
- `v3` returns `403` but `v1` returns `200` with User B data -> **API Version Drift / Exposed Legacy Endpoint (Critical)**.
