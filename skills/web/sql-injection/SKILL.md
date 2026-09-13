---
name: sql-injection
description: >-
  Detect and confirm SQL and NoSQL injection in authorized web targets using
  OWASP WSTG methodology. Use when user input reaches a SQL or NoSQL backend —
  login forms, search/filter/sort endpoints, JSON APIs with MongoDB, or any
  parameter where error, boolean, or timing signals suggest an injectable
  surface. Covers error-based, boolean-based, union-based, and time-based SQL
  injection across all major dialects (MySQL, PostgreSQL, MSSQL, SQLite, Oracle),
  plus NoSQL operator injection and syntax injection for MongoDB and similar
  document stores.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-INPV-05
---

# SQL & NoSQL Injection

## Why it breaks

Injection happens when data crosses into a query language without being treated
as data. The root cause is **string concatenation of untrusted input into an
interpreter** — whether that interpreter speaks SQL, MongoDB query syntax,
or a NoSQL operator language.

- **SQL injection (CWE-89):** the application assembles a SQL string with
  user-controlled values instead of using parameterised queries or prepared
  statements. The metacharacters of SQL (`'`, `"`, `--`, `;`, `UNION`) change
  the meaning of the query.
- **NoSQL injection (CWE-943):** the application passes user input into a
  NoSQL query without sanitisation. In MongoDB this takes two forms:
  - **Syntax injection:** input breaks the query string (similar to SQL),
    particularly when the application uses `$where` or string-based queries.
  - **Operator injection:** JSON input containing query operators (`$ne`,
    `$gt`, `$regex`, `$where`) is passed directly into the query, enabling
    authentication bypass or data manipulation without any syntax break.

Understanding the root cause matters because it tells you *what to look for*
(metacharacters and type confusion), *how to confirm* (two independent signals),
and *how to phrase the remediation* (parameterisation, not input filtering).

## Safety

Only run against targets that are explicitly in scope for the engagement.
Prefer detection and proof over exploitation, and never exfiltrate data beyond
the minimum needed to evidence a finding. Never use destructive payloads
(`DROP`, `UPDATE`, `DELETE`, stacked statements). For NoSQL, avoid
always-true conditions in update/delete contexts — they can cause data loss.

## When to use

Activate this skill when the application model shows any of these signals:

- Parameters, headers, cookies, or JSON fields that influence query results
  (search, filter, sort, pagination, lookup).
- Login, registration, or authentication endpoints — **credential verification
  is an injection surface** because user input directly reaches the datastore.
- Application errors that leak SQL syntax, stack traces, or dialect details.
- A JSON API where the backend may be MongoDB, DynamoDB, or another document
  store (look for `connect.sid` cookies, Node/Express fingerprints, or
  schema-less data patterns).
- A prior finding or model hypothesis that suggests concatenated queries.

## SQL injection method

### 1. Map inputs

Enumerate every parameter, header, cookie, and body field that could influence
a query. Note the HTTP method, content type (`application/json` vs
`application/x-www-form-urlencoded`), and whether the endpoint returns
structured data, HTML, or a redirect. Each input is a separate candidate.

### 2. Establish a baseline

For each candidate, record the normal response: status code, body length,
significant body content, response time, and any error structure. This
baseline is the control for every subsequent probe.

### 3. Probe the boundary

Send **one metacharacter at a time** and compare the result to the baseline.
Start with the least destructive probes:

- **Single quote** (`'`) and **double quote** (`"`): the most common string
  delimiters in SQL. A syntax error that the benign value did not produce is
  a strong signal.
- **Comment terminator** (`--`, `#`, `/**/`): if appending a comment after
  the injected value normalises the error, the input is inside a SQL context.
- **Parentheses** (`)`, `))`, `')`): query structure often wraps values in
  parentheses; closing them reveals depth.

What you are looking for: a *change* from the baseline that is attributable
to the metacharacter. A generic 500 is a hint; a dialect-specific error
message is strong evidence; an identical response is a clear signal.

### 4. Classify the injection type

Once boundary probing shows a change, determine the class:

| Type | Signal | When to use |
|---|---|---|
| **Error-based** | A SQL syntax error or stack trace appears in the response | Best case — fast, high confidence |
| **Boolean-based** | True condition (`' AND 1=1--`) vs false condition (`' AND 1=2--`) produces different responses (body/status/length) | When errors are suppressed but output changes |
| **Union-based** | `UNION SELECT` returns data in the response | When you can see output and need to confirm data access |
| **Time-based** | A deliberate delay (`SLEEP(5)`, `pg_sleep(5)`, `WAITFOR DELAY`) is observable | Last resort — when output is opaque and errors are hidden |

Use the cheapest signal that confirms the class. Error-based is always
preferred over time-based.

### 5. Identify the dialect

Error messages and function behaviour reveal the database engine. Knowing the
dialect before proceeding avoids wasted probes:

| Dialect | Error tells | Distinctive functions |
|---|---|---|
| **MySQL/MariaDB** | `You have an error in your SQL syntax`, `SQLSTATE[42000]` | `SLEEP()`, `IF()`, backtick identifiers, `@@version` |
| **PostgreSQL** | `ERROR: syntax error at or near`, `unterminated quoted string` | `pg_sleep()`, `CAST()`, `version()`, `\|\|` concat |
| **Microsoft SQL Server** | `Unclosed quotation mark`, `Incorrect syntax near` | `WAITFOR DELAY`, `@@version`, `+` concat |
| **SQLite** | `SQLITE_ERROR`, `near "...": syntax error`, `unrecognized token` | No `SLEEP`; use `LIKE` timing or `randomblob()` |
| **Oracle** | `ORA-00933`, `ORA-01756`, `missing expression` | `DBMS_LOCK.SLEEP`, `dual` table, `\|\|` concat |

### 6. Confirm with two independent signals

A single anomaly is not a finding. Require at least **two independent signals**
before claiming injection:

- Error + boolean divergence
- Boolean divergence + union output
- Error + time-based delay
- Different metacharacters producing consistent dialect errors

This discipline separates a real finding from a generic input validation error.

### 7. Auth-context injection (login bypass)

Login forms deserve special attention because they are high-value, always
present, and their injection has immediate critical impact:

- **Baseline** a legitimate failed login (wrong credentials) — record status,
  body, headers, any error message.
- **Probe** the email/username field: `' OR 1=1--`, `admin'--`,
  `' OR '1'='1`. Match the content type the app expects (JSON body vs form).
- **Confirm** by the presence of an authentication artifact (session cookie,
  JWT, redirect to dashboard) that the benign request did not produce.
- A successful auth bypass via SQLi is **Critical severity** — it is an
  authentication bypass with immediate account takeover impact.

### 8. Minimal proof and stopping

Once the class and dialect are confirmed, extract **only enough to demonstrate
impact**: a version string, a single table name, one boolean confirmation.
Stop. Do not dump data, do not enumerate tables, do not attempt privilege
escalation within the database. Record the exact request/response pair as
evidence.

## NoSQL injection method

### When NoSQL is likely

The application model suggests a document store when you observe:

- `connect.sid` cookie (Express/Node — common MongoDB pairing)
- JSON APIs that accept and return schema-less objects
- No SQL error strings despite metacharacter probing
- Parameters that accept objects or arrays (e.g., `{"field": {"$ne": ""}}`)

### Operator injection (MongoDB)

This is the most common NoSQL injection vector. It exploits applications that
pass user-controlled JSON directly into MongoDB query functions.

**Auth bypass via operators:**

Where the app sends `{"username":"user","password":"pass"}`, test:

- `{"username":"admin","password":{"$ne":""}}` — matches any non-empty
  password for the admin user.
- `{"username":{"$ne":""},"password":{"$ne":""}}` — matches the first user
  in the collection with any non-empty credentials.
- `{"username":{"$in":["admin","administrator"]},"password":{"$ne":""}}` —
  targets specific admin accounts.
- `{"username":"admin","password":{"$gt":""}}` — matches any password
  greater than empty string.

For URL-encoded inputs, the equivalent is: `username=admin&password[$ne]=`

**Confirm:** a successful auth artifact (cookie/JWT/redirect) appears. The
baseline (wrong password as a plain string) must not produce it.

### Syntax injection (MongoDB)

When the application uses `$where` or string-based MongoDB queries, standard
syntax breaking applies:

- Send `'` and observe whether an error or behaviour change occurs.
- Confirm boolean control: `' && 1 && 'x` (true) vs `' && 0 && 'x` (false).
- Override conditions: `'||'1'=='1` to return all documents.
- Null byte truncation: `'\0` can terminate the query string in some contexts,
  dropping trailing conditions.

### Confirmation discipline for NoSQL

- Operator injection is confirmed when a query operator changes the
  application's behaviour (auth bypass, different data returned) and a plain
  string value does not.
- Syntax injection is confirmed when boolean conditions produce consistent,
  predictable divergence across repeated tests.
- Type confusion is the root cause — the fix is schema validation and
  explicit type checking on all query inputs.

## False-positive discipline

| Observation | Likely false positive? | How to clear |
|---|---|---|
| Generic 500 error | Yes — could be input validation | Look for dialect-specific text; compare with encoded metacharacter |
| Response length varies by 1-2 bytes | Yes — could be timestamp/nonce | Repeat 3× and check consistency |
| Time-based delay matches | Maybe — network jitter | Repeat with control (no sleep); require >3s differential |
| WAF block page (403, vendor HTML) | Not injection — WAF fired | Note as `blocked`; do not brute-force through |
| `500` on `'` but also on `a` | Not injection — bad input handling | The control must not produce the same error |
| Operator injection on a field that ignores it | Not confirmed | The behaviour must change; same-response = no injection |

## Stack-specific awareness

| Stack | What you will see | What it means for testing |
|---|---|---|
| **Express/Node + MongoDB** | `connect.sid`, JSON APIs, no SQL errors | Test NoSQL operators first; SQL probes will not work |
| **Django/Python + PostgreSQL** | `csrftoken`/`sessionid`, PG errors | PostgreSQL dialect; Django ORM mitigates but raw queries are common |
| **Spring/Java + MySQL** | `JSESSIONID`, MySQL errors | Prepared statements common but HQL/JPQL injection possible |
| **PHP + MySQL/MariaDB** | `PHPSESSID`, MySQL errors | Legacy PHP often concatenates; `mysqli_real_escape_string` is not parameterisation |
| **Laravel + MySQL** | `laravel_session`, MySQL errors | Eloquent mitigates but `DB::raw()` and `whereRaw()` are common injection points |
| **Rails + PostgreSQL** | `_session_id`, PG errors | ActiveRecord mitigates but `.where("col = '#{input}'")` exists |
| **ASP.NET + MSSQL** | `ASP.NET_SessionId`, MSSQL errors | Parameterised queries common; stored procedures may concatenate |

## Coverage and reporting

- Map the result to **WSTG-INPV-05** for SQL injection and note NoSQL
  injection as an extension (no separate WSTG ID exists; map to CWE-943).
- Record the coverage status: `tested_finding`, `tested_clean`, `skipped`,
  `blocked`, or `error`.
- A finding title must be specific: "Authentication bypass via SQL injection
  in `POST /rest/user/login`" or "NoSQL operator injection in
  `POST /api/auth`", not "SQL injection".
- Severity follows impact: auth bypass is Critical; data access is High;
  error-only disclosure is Medium/Low.

## References

- `references/payloads.md` — detection and confirmation payloads by dialect,
  plus NoSQL operator and syntax payloads.
- OWASP SQL Injection Prevention Cheat Sheet.
- OWASP Query Parameterization Cheat Sheet.
- PortSwigger Web Security Academy — SQL injection and NoSQL injection topics.
- CWE-89 (SQL Injection), CWE-943 (NoSQL Injection).
