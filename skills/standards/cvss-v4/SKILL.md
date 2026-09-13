---
name: cvss-v4
description: >-
  Score and calibrate vulnerability severity using the FIRST Common Vulnerability
  Scoring System (CVSS) version 4.0 specification. Use when assessing discovered
  vulnerabilities, determining qualitative severity ratings (Critical, High, Medium,
  Low, None), constructing CVSS v4.0 vector strings across Base (CVSS-B), Threat
  (CVSS-BT), Environmental (CVSS-BE), and combined (CVSS-BTE) metric groups, and
  mapping target asset criticality to environmental security requirements (CR/IR/AR).
license: MIT
metadata:
  standard: FIRST CVSS v4.0
  version: "4.0"
  specification_url: https://www.first.org/cvss/v4.0/specification-document
  calculator_url: https://www.first.org/cvss/calculator/4.0
---

# CVSS v4.0 Vulnerability Scoring & Severity Calibration

## Purpose

The Common Vulnerability Scoring System (CVSS) v4.0 is the open standard published by FIRST.org
for measuring the severity of security vulnerabilities. This skill guides the evaluation of
findings into defensible, reproducible CVSS v4.0 vectors and qualitative severity tiers
(Critical, High, Medium, Low, None).

---

## Key Principles & Concepts

### 1. Target/Asset Criticality vs. Finding Severity

A fundamental distinction in security testing:

- **Target / Asset Criticality** (Scoping attribute: `critical`, `high`, `medium`, `low`):
  Represents the business value, operational sensitivity, and exposure of the *target environment or host*
  (e.g., production payment processing core vs. an internal staging test harness). In CVSS v4.0, this
  maps to the **Environmental Metric Group** (Security Requirements `CR`, `IR`, `AR`).
- **Finding Severity** (Vulnerability attribute: `Critical`, `High`, `Medium`, `Low`, `None`):
  Calculated dynamically for each confirmed flaw based on its technical exploitability and impact
  metrics (the **CVSS-B Base Vector**), modulated by environmental factors if applicable.

> [!IMPORTANT]
> Never assign finding severity based purely on target criticality. An information disclosure on a
> `critical` server remains Low/Info severity; an unauthenticated RCE on a `low` development host is
> intrinsically Critical severity.

---

## CVSS v4.0 Metric Groups & Nomenclature

CVSS v4.0 introduces distinct nomenclature depending on which metric groups are populated:

| Nomenclature | Metric Groups Included | When Used |
|---|---|---|
| **CVSS-B** | Base Metrics | Intrinsic technical characteristics of the vulnerability. |
| **CVSS-BT** | Base + Threat Metrics | Base adjusted for real-world exploit maturity (`E`). |
| **CVSS-BE** | Base + Environmental Metrics | Base adjusted for target asset importance (`CR`, `IR`, `AR`) and modified base metrics. |
| **CVSS-BTE** | Base + Threat + Environmental | Full scoring combining technical, threat, and organizational context. |

---

## Base Metric Group (CVSS-B)

### Exploitability Metrics

1. **Attack Vector (`AV`)**: Where can the attacker be situated?
   - `N` (Network): Remotely exploitable across layer 3 (internet/intranet).
   - `A` (Adjacent): Exploitable from the same physical or logical network (e.g., local subnet, Bluetooth).
   - `L` (Local): Requires local access (shell, local file system, physical device login).
   - `P` (Physical): Requires physical manipulation of hardware.

2. **Attack Complexity (`AC`)**: How complex is the evasion/circumvention of defensive countermeasures?
   - `L` (Low): Attack does not depend on conditions outside the attacker's control (standard web attacks).
   - `H` (High): Attacker must bypass specialized defenses (e.g., ASLR/DEP bypass, sophisticated MITM encryption breaking).

3. **Attack Requirements (`AT`)**: Are there prerequisite execution conditions? *(New in v4.0)*
   - `N` (None): Attacks succeed reliably without specific prerequisite target state or race conditions.
   - `P` (Present): Requires non-standard deployment prerequisite, specific race condition, or uncommon state.

4. **Privileges Required (`PR`)**: What authentication level does the attacker need beforehand?
   - `N` (None): Unauthenticated.
   - `L` (Low): Basic user account privileges.
   - `H` (High): Administrative or privileged operator access.

5. **User Interaction (`UI`)**: Does the attack require human interaction? *(Refined in v4.0)*
   - `N` (None): Automated exploitation with no victim interaction.
   - `P` (Passive): Victim must interact with a page/system without deliberate subversion (e.g., viewing a page with stored/reflected XSS).
   - `A` (Active): Victim must perform an active, non-standard action (e.g., pasting malicious scripts into dev console).

---

### Impact Metrics (Dual-System Model)

CVSS v4.0 replaces the ambiguous "Scope" metric from v3.x with explicit separation between the
**Vulnerable System** (the software component being tested) and any **Subsequent System** (downstream
databases, connected microservices, cloud infrastructure, or client devices).

#### Vulnerable System Impact
- **Confidentiality (`VC`)**: `H` (High - total loss), `L` (Low - partial/restricted data loss), `N` (None).
- **Integrity (`VI`)**: `H` (High - complete compromise/tampering), `L` (Low - partial modification), `N` (None).
- **Availability (`VA`)**: `H` (High - complete denial of service), `L` (Low - degraded performance), `N` (None).

#### Subsequent System Impact
- **Confidentiality (`SC`)**: `H` (High), `L` (Low), `N` (None).
- **Integrity (`SI`)**: `H` (High), `L` (Low), `N` (None).
- **Availability (`SA`)**: `H` (High), `L` (Low), `N` (None).

---

## Environmental & Target Criticality Mapping (CVSS-BE)

When incorporating asset business criticality from scoping:

| Target Criticality | CVSS v4.0 Environmental Security Requirements | Impact on Score |
|---|---|---|
| **Critical** | `CR:H/IR:H/AR:H` | Amplifies impacts on sensitive enterprise assets. |
| **High** | `CR:H/IR:H/AR:M` | Emphasizes data confidentiality & system integrity. |
| **Medium** | `CR:M/IR:M/AR:M` | Standard baseline (equivalent to default Base score). |
| **Low** | `CR:L/IR:L/AR:L` | Appropriately de-escalates alerts for dev/sandbox environments. |

---

## Qualitative Severity Rating Scale

| Qualitative Rating | Score Range | Description & Action Priority |
|---|---|---|
| **Critical** | `9.0 – 10.0` | Immediate broad compromise, remote code execution, or mass unauthenticated auth bypass. Fix immediately. |
| **High** | `7.0 – 8.9` | Serious access or integrity loss (IDOR with PII, privilege escalation, stored XSS). Fix in current cycle. |
| **Medium** | `4.0 – 6.9` | Constrained impact or requires preconditions/interaction (CSRF, reflected XSS, SSRF with limited reach). Schedule remediation. |
| **Low** | `0.1 – 3.9` | Weak impact, defence-in-depth gaps, verbose errors without secrets. Remediate in maintenance. |
| **None / Info** | `0.0` | Informational observation, technology disclosure, no exploitable vulnerability. |

---

## Illustrative Baseline Examples (Do NOT Hardcode)

> [!WARNING]
> These examples are reference illustrations to guide reasoning. Every finding must be evaluated
> dynamically from the specific evidence gathered (e.g. actual privileges required, user interaction,
> and observed blast radius) rather than copy-pasting a generic vector.

| Vulnerability Class | Illustrative Baseline Vector | Base Score & Severity |
|---|---|---|
| **Unauthenticated RCE** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H` | **10.0 Critical** |
| **SQL Injection (Auth Bypass / Full DB)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:N/SC:N/SI:N/SA:N` | **9.3 Critical** |
| **IDOR / Broken Object Level Auth (PII)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N` | **7.1 High** |
| **Stored XSS (Admin Session Hijacking)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:P/VC:N/VI:N/VA:N/SC:H/SI:H/SA:N` | **7.1 High** |
| **Reflected XSS** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:P/VC:N/VI:N/VA:N/SC:L/SI:L/SA:N` | **5.1 Medium** |
| **Cross-Site Request Forgery (CSRF)** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:A/VC:N/VI:L/VA:N/SC:N/SI:L/SA:N` | **5.1 Medium** |
| **Missing Security Headers / Banner** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:L/VI:N/VA:N/SC:N/SI:N/SA:N` | **2.6 Low** |
| **Benign Version Fingerprint** | `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:N/SC:N/SI:N/SA:N` | **0.0 None** |

---

## Calibration Rules for Findings

1. **Demonstrated Proof Over Class Stereotypes**: Never assign "Critical" just because a finding is named "SQL Injection". If the SQLi is in an error-only blind context extracting only numeric IDs, evaluate `VC:L/VI:N/VA:N` accurately.
2. **Account for Required Authentication**: If an IDOR requires an authenticated session, set `PR:L` (Low) rather than `PR:N` (None).
3. **Account for User Interaction**: Reflected XSS requiring a user to click a crafted link is `UI:P` (Passive); complex self-XSS requiring dev console script pasting is `UI:A` (Active).
4. **Cite the Full Vector**: Every finding report must include the complete `CVSS:4.0/...` vector string and score alongside the qualitative rating.
