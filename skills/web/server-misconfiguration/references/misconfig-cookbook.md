# Server Misconfiguration & Error Handling Cookbook

Concrete recipes for stack trace leak probes, debug endpoint checks, exposed configuration files, and HTTP method testing.
Substitute real in-scope values for `<url>`.

---

## 1. Exception Disclosure & Stack Trace Probing (WSTG-ERRH-01, 02)

### Triggering malformed data exception
```bash
# Send invalid type for numeric parameter
curl -sS --max-time 15 '<url>/api/users/INVALID_STRING_ID'

# Send malformed JSON payload
curl -sS -X POST --max-time 15 '<url>/api/data' \
  -H 'Content-Type: application/json' \
  -d '{"key": INVALID_SYNTAX}'
```

### Analysis
- Response contains raw stack trace (`Traceback (most recent call last)`, `at com.example.service...`, `PSQLException`) or absolute paths (`/var/www/...`) -> **Verbose Error Handling / Information Disclosure (Low/Medium)**.
- Response returns clean, generic error message (e.g. `{"error": "Invalid request"}`) -> Clean.

---

## 2. Debug Endpoint Discovery (WSTG-CONFIG-05)

### Spring Boot Actuator / Debug Console Checks
```bash
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/actuator'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/actuator/env'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/phpinfo.php'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/elmah.axd'
```

### Analysis
- `200 OK` with environment variables, DB credentials, or memory dumps -> **Exposed Debug / Management Interface (High/Critical)**.

---

## 3. Sensitive File & Repository Leakage (WSTG-CONFIG-04)

### Checking for exposed `.env` and `.git` files
```bash
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/.env'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/.git/HEAD'
curl -sS -w '\n%{http_code}' --max-time 10 '<url>/web.config'
```

### Analysis
- `200 OK` returning `DB_PASSWORD=...` or `ref: refs/heads/master` -> **Exposed Environment File / Git Repository (Critical)**.

---

## 4. Dangerous HTTP Method Probing (WSTG-CONFIG-06)

### OPTIONS request check
```bash
curl -sS -i -X OPTIONS --max-time 10 '<url>/'
```

### Trace request check (XST)
```bash
curl -sS -i -X TRACE --max-time 10 '<url>/' \
  -H 'Via: TestHeader'
```

### Analysis
- `200 OK` echoing back request headers on `TRACE` -> **Cross-Site Tracing (XST) Enabled (Low/Medium)**.
