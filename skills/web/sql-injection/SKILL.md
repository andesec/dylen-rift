---
name: sql-injection
description: >-
  Detect and confirm SQL injection in authorized web targets using OWASP WSTG
  methodology. Use when user input reaches a SQL backend, when error, boolean,
  or timing signals suggest an injectable parameter, or when testing login,
  search, filter, and sort endpoints for injection.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-INPV-05
---

# SQL Injection

## Safety

Only run against targets that are explicitly in scope for the engagement.
Prefer detection and proof over exploitation, and never exfiltrate data beyond
the minimum needed to evidence a finding.

## When to use

- Parameters, headers, cookies, or JSON fields are passed to a SQL backend.
- Application errors leak SQL syntax, stack traces, or dialect details.
- Login, search, filter, sort, and pagination endpoints are in scope.
- A prior finding or model of the app suggests concatenated SQL.

## Method

1. **Map inputs.** Enumerate parameters, headers, cookies, and body fields that
   influence query results. Note the request method and content type.
2. **Establish a baseline.** Record the normal response status, length, and
   timing for each candidate input.
3. **Probe with benign markers.** Send single and paired quote characters and
   compare status, body, and timing against the baseline. Look for errors or
   boolean divergence.
4. **Confirm the class.** Distinguish error-based, boolean-based, union-based,
   and time-based injection. Confirm with at least two independent signals.
5. **Identify the dialect.** Use error text or targeted functions to determine
   the database engine before choosing exploitation steps.
6. **Minimize proof.** Extract only enough to demonstrate impact (for example a
   version string or a single boolean). Stop once confirmed.
7. **Record evidence and coverage.** Capture the exact request/response pair and
   map the result to WSTG-INPV-05 and the relevant coverage status.

## References

- `references/payloads.md` — detection and confirmation payloads by dialect.
