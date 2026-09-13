---
name: server-misconfiguration
description: >-
  Detect and verify server misconfigurations, verbose error handling, stack trace leaks,
  debug endpoints, and exposed sensitive files using OWASP WSTG methodology. Covers
  unhandled exception disclosures, Spring Actuator / debug consoles, exposed `.env` / `.git`
  repositories, directory listing, default credentials on server components, and dangerous HTTP methods.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-CONF
    - WSTG-CONF-01
    - WSTG-CONF-02
    - WSTG-CONF-03
    - WSTG-CONF-04
    - WSTG-CONF-05
    - WSTG-CONF-06
    - WSTG-CONF-07
    - WSTG-CONF-08
    - WSTG-CONF-09
    - WSTG-CONF-10
    - WSTG-CONF-11
    - WSTG-CONFIG
    - WSTG-CONFIG-01
    - WSTG-CONFIG-02
    - WSTG-CONFIG-03
    - WSTG-CONFIG-04
    - WSTG-CONFIG-05
    - WSTG-CONFIG-06
    - WSTG-CONFIG-07
    - WSTG-CONFIG-08
    - WSTG-ERRH
    - WSTG-ERRH-01
    - WSTG-ERRH-02
---

# Server Misconfiguration & Error Handling Testing Methodology

## Why it breaks

Server misconfigurations and improper error handling occur when web servers, application frameworks, or middleware components are deployed with default or insecure settings:
- **Verbose Error Handling & Stack Trace Leaks:** Applications fail to catch exceptions globally, returning raw stack traces, database schema names, file paths, framework versions, or internal SQL queries to the user.
- **Exposed Debug & Management Endpoints:** Production deployments leave developer tools active (Spring Boot Actuator `/actuator`, Werkzeug/Flask debug console, Django debug page, PHP `phpinfo()`, Symfony `/_profiler`, ASP.NET `elmah.axd`).
- **Exposed Sensitive Artifacts:** Web servers publicly expose configuration files (`.env`, `web.config`), version control metadata (`.git/HEAD`), backup files (`.bak`, `.old`, `database.sql`), or temporary files.
- **Directory Listing & File Enumeration:** Web servers allow directory indexing when index files (`index.html`, `index.php`) are missing.
- **Dangerous HTTP Methods:** Servers enable legacy or risky methods (`TRACE`, `TRACK`, `PUT`, `DELETE`) without strict access controls.

## Safety & Boundaries

- **Non-Destructive Testing:** Never download massive raw database dumps or modify server configuration files.
- **Log Hygiene & Secret Redaction:** Redact exposed credentials, AWS keys, or API tokens discovered during error/config inspection.
- **No Exploitation of Debug Consoles:** Verify accessibility of debug consoles (`/actuator/heapdump`, Werkzeug debug pin) without executing arbitrary code on production servers.

---

## Core Testing Methodology

### 1. Verbose Error Handling & Exception Disclosure (WSTG-ERRH-01, 02)

Applications should handle errors gracefully and return generic user-facing messages.

#### Probing Method
1. **Trigger Malformed Requests:** Send invalid parameter types (e.g., string for integer parameter `id=abc'`), invalid JSON syntax (`{"key": }`), or illegal Unicode characters.
2. **Trigger Database Errors:** Submit single quotes (`'`) or mismatched data types in database-driven parameters.
3. **Trigger Boundary Errors:** Exceed max payload limits or pass null bytes (`%00`).

#### Inspection Checklist
Check response body and headers for:
- Database stack traces (`org.postgresql.util.PSQLException`, `com.mysql.cj.jdbc.exceptions`, `java.sql.SQLException`).
- Absolute file paths (`/var/www/html/app/services/user.py`, `C:\inetpub\wwwroot\web.config`).
- Language/Framework exceptions (Python traceback, Java stack trace, Node.js `TypeError: Cannot read property`).
- Internal SQL/Query text or internal IP addresses/hostnames.

---

### 2. Exposed Debug Endpoints & Admin Interfaces (WSTG-CONFIG-05)

Search for active developer, monitoring, or debug interfaces:
- **Spring Boot Actuator:** `/actuator`, `/actuator/env`, `/actuator/heapdump`, `/actuator/httptrace`, `/actuator/beans`
- **Python / Flask / Django:** `/_debug`, `/__debug__`, Werkzeug debug page (`/console`)
- **PHP:** `/phpinfo.php`, `/info.php`, `/_profiler`
- **ASP.NET:** `/elmah.axd`, `/trace.axd`
- **Node.js:** `/_health`, `/metrics` (Prometheus metrics containing internal details)

---

### 3. Exposed Configuration & Sensitive Files (WSTG-CONFIG-04)

Check for publicly accessible configuration files, environment variables, and source code repositories:
- **Environment & Config:** `/.env`, `/.env.local`, `/config.json`, `/web.config`, `/appsettings.json`
- **Version Control:** `/.git/HEAD`, `/.git/config`, `/.svn/entries`
- **Backups & SWP Files:** `/index.php.bak`, `/app.zip`, `/backup.sql`, `/.DS_Store`

---

### 4. Directory Listing & File Enumeration (WSTG-CONFIG-04)

Request directory paths directly (`/images/`, `/static/`, `/uploads/`, `/assets/`) to verify if the server returns an automatic directory index listing files.

---

### 5. Dangerous HTTP Methods (WSTG-CONFIG-06)

Send `OPTIONS` requests to test supported HTTP methods:
```bash
curl -sS -i -X OPTIONS '<url>/'
```
If `TRACE` or `TRACK` is enabled, test for Cross-Site Tracing (XST). If `PUT` or `DELETE` is enabled without authentication, test file uploading or deletion.

---

## References

- `references/misconfig-cookbook.md` — Concrete recipes for error probing, config leakage checks, and endpoint scanning.
- OWASP Error Handling Cheat Sheet.
- OWASP WSTG v4.2 — Configuration and Deployment Management Testing (WSTG-CONFIG-01 to 08) & Error Handling (WSTG-ERRH-01 to 02).
