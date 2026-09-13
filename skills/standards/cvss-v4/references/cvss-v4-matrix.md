# CVSS v4.0 Specification & Scoring Reference Guide

This reference provides the exhaustive metric tables, macrovector definitions, and scoring guidance
based on the official FIRST.org Common Vulnerability Scoring System version 4.0.

---

## 1. Metric Value Tables

### Exploitability Metrics

| Metric | Code | Values | Description |
|---|---|---|---|
| **Attack Vector** | `AV` | `N` (Network)<br>`A` (Adjacent)<br>`L` (Local)<br>`P` (Physical) | Network: remote across layer 3.<br>Adjacent: local network/subnet/Bluetooth.<br>Local: local shell/file access.<br>Physical: physical touch/hardware. |
| **Attack Complexity** | `AC` | `L` (Low)<br>`H` (High) | Low: repeatable without security bypass.<br>High: requires evading ASLR/DEP, breaking crypto, or sophisticated timing. |
| **Attack Requirements** | `AT` | `N` (None)<br>`P` (Present) | None: standard deployment attacks work reliably.<br>Present: requires specific race condition or custom deployment prerequisites. |
| **Privileges Required** | `PR` | `N` (None)<br>`L` (Low)<br>`H` (High) | None: unauthenticated attacker.<br>Low: basic user privileges.<br>High: administrative or root privileges. |
| **User Interaction** | `UI` | `N` (None)<br>`P` (Passive)<br>`A` (Active) | None: no user interaction.<br>Passive: victim visits page or opens link without performing dangerous subversion.<br>Active: victim must perform deliberate unsafe interaction (e.g. override security warning, paste script). |

---

### Impact Metrics (Vulnerable System & Subsequent System)

| Metric | Code | Values | Impact Criteria |
|---|---|---|---|
| **Vulnerable System Confidentiality** | `VC` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: total data extraction or root read.<br>Low: partial/limited information disclosed.<br>None: no confidentiality impact. |
| **Vulnerable System Integrity** | `VI` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: total data modification or arbitrary execution.<br>Low: partial data modification.<br>None: no integrity modification. |
| **Vulnerable System Availability** | `VA` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: complete crash, offline, or resource exhaustion.<br>Low: reduced throughput or temporary degradation.<br>None: no availability impact. |
| **Subsequent System Confidentiality** | `SC` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: downstream database, cloud environment, or client device fully compromised.<br>Low: partial downstream data exposed.<br>None: no downstream impact. |
| **Subsequent System Integrity** | `SI` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: downstream system can be modified/taken over (e.g., stored XSS stealing admin session).<br>Low: partial downstream modification.<br>None: no downstream impact. |
| **Subsequent System Availability** | `SA` | `H` (High)<br>`L` (Low)<br>`N` (None) | High: downstream microservice or database crashed.<br>Low: partial degradation.<br>None: no downstream impact. |

---

### Threat & Environmental Metrics

| Metric Group | Metric | Values | Purpose |
|---|---|---|---|
| **Threat** | Exploit Maturity (`E`) | `X` (Not Defined)<br>`A` (Attacked)<br>`P` (Proof-of-Concept)<br>`U` (Unreported) | Adjusts score according to active in-the-wild exploitation. Default in assessments is `E:X` or `E:P` when a PoC is proven. |
| **Environmental** | Confidentiality Req (`CR`) | `X` (Not Defined)<br>`H` (High)<br>`M` (Medium)<br>`L` (Low) | Target asset data sensitivity (maps to Target Criticality). |
| **Environmental** | Integrity Req (`IR`) | `X` (Not Defined)<br>`H` (High)<br>`M` (Medium)<br>`L` (Low) | Target asset data integrity criticality (maps to Target Criticality). |
| **Environmental** | Availability Req (`AR`) | `X` (Not Defined)<br>`H` (High)<br>`M` (Medium)<br>`L` (Low) | Target asset uptime/resilience criticality (maps to Target Criticality). |

---

## 2. Qualitative Severity Rating Ranges

| Tier | Score Range | Operational Meaning |
|---|---|---|
| **Critical** | `9.0 – 10.0` | Root / Admin / Full DB extraction or unauthenticated remote code execution. |
| **High** | `7.0 – 8.9` | Privilege escalation, IDOR accessing unauthorized user records, Stored XSS. |
| **Medium** | `4.0 – 6.9` | Reflected XSS, CSRF on non-critical actions, SSRF against metadata/internal services. |
| **Low** | `0.1 – 3.9` | Missing defense-in-depth headers, verbose errors leaking non-secret stack info. |
| **None / Info** | `0.0` | Informational fingerprinting, documentation disclosures, standard behavior. |

---

## 3. Illustrative Baseline Examples (Reference Only — Do NOT Hardcode)

> [!WARNING]
> The table below provides **illustrative baseline examples only**. It is NOT a static lookup table.
> Every discovered finding must be evaluated dynamically from first principles using its concrete,
> observed evidence:
> - Did the attack require authentication? (`PR:N` vs `PR:L` vs `PR:H`)
> - Did it require user interaction? (`UI:N` vs `UI:P` vs `UI:A`)
> - What was the actual demonstrated impact on the vulnerable and downstream systems?
> Never copy-paste vectors from this table without evaluating the actual finding.

| Vulnerability Pattern | Illustrative Example Vector | Base Score | Severity Tier | Key Scoring Rationale |
|---|---|---|---|---|
| **Command Injection (RCE)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H` | **10.0** | **Critical** | Unauthenticated remote execution with full host takeover. |
| **SQLi (Unauth Full DB Dump)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:N/SC:N/SI:N/SA:N` | **9.3** | **Critical** | Direct unauthenticated read/write access to backend database. |
| **SQLi (Auth Bypass via `' OR 1=1--`)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:N/SC:H/SI:H/SA:N` | **9.5** | **Critical** | Administrative session takeover leading to subsequent system access. |
| **BOLA / IDOR (Account Takeover / PII)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N` | **7.1** | **High** | Authenticated user accessing other tenants' confidential data. |
| **BFLA (Broken Function Level Auth to Admin)**| `CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N` | **8.7** | **High** | Low-privilege user executing administrative control actions. |
| **SSRF (Cloud Metadata Access)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:N/VA:N/SC:H/SI:N/SA:N` | **8.6** | **High** | Reading IAM tokens / subsequent cloud infrastructure credentials. |
| **Stored XSS (Admin Page)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:P/VC:N/VI:N/VA:N/SC:H/SI:H/SA:N` | **7.1** | **High** | Passive execution in admin browser yielding session hijack. |
| **Reflected XSS (Standard)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:P/VC:N/VI:N/VA:N/SC:L/SI:L/SA:N` | **5.1** | **Medium** | Requires victim clicking link; impacts victim client context. |
| **CSRF (State-Changing Action)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:A/VC:N/VI:L/VA:N/SC:N/SI:L/SA:N` | **5.1** | **Medium** | Requires user visiting attacker page; limited to victim's actions. |
| **CORS Misconfig (Wildcard + Creds)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:P/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N` | **6.9** | **Medium** | Reading authenticated responses via cross-origin fetch. |
| **Sensitive Data in Error (PII/Tokens)**| `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:L/VI:N/VA:N/SC:N/SI:N/SA:N` | **5.3** | **Medium** | Partial confidentiality leakage without remote control. |
| **Missing Security Header (CSP/HSTS)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:L/VA:N/SC:N/SI:N/SA:N` | **2.6** | **Low** | Defense-in-depth weakness; does not directly yield exploit. |
| **Server Version Disclosure Banner** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:N/SC:N/SI:N/SA:N` | **0.0** | **None** | Informational fingerprinting only. |

