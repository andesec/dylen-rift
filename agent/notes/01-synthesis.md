# 01 — Synthesis: research vs. the plan

Merges the three research dumps (Cobalt pain-points; the "State of Offensive Security Automation" report; the "Penetration Testing in the AI Era" report) with my market grounding. Focus: what is actually *true* and what it means for dylen-pt.

## The one-paragraph truth

Building an LLM agent that autonomously pentests web apps in 2026 is **solved, commoditized, and crowded**. PentestGPT is open source and reports 86.5% on the XBOW benchmark; LuaN1aoAgent reports 90.4%; MAPTA 76.9% — at **$0.09–$1.11 per success**. XBOW raised $120M. PortSwigger shipped **Burp AT** (July 2026), which is almost exactly the plan's philosophy — agent inside trusted tools, **boundaries enforced outside the model**, human in the loop, evidence preserved. The differentiator is *not* the agent loop. It is the **trust, evidence, scope, privacy, and last-mile reporting layer** around it — which is where the plan is currently thin.

## 1. The agent core is a commodity input

- Open-source and academic systems already do iteration loops, context files, task trees, causal graphs, multi-agent decomposition, exploit validators.
- Benchmarks that matter: XBOW 104-challenge suite (WSTG-style web), plus AutoPenBench, PentestEval, CVE-Bench, ARTEMIS live-network (Dec 2025), 400-run consistency study.
- **"Baselines Before Architecture" (2026):** plain coding agents using the *same model* already solve a substantial portion of the XBOW benchmark; upgrading the base model often beats changing the pentest architecture. **The model is doing more work than the scaffold.**
- **Implication:** dylen-pt's PydanticAI agent loop, tool registry, provider layer, mission-state file — these are table stakes, not moat. Don't over-invest here. The plan treats the provider layer (OpenCode Go/Zen, thinking params, fingerprint headers) as first-class; strategically it is plumbing.

## 2. The benchmark/reality gap is the whole story

| System / setting | Reported | Reality caveat |
|---|---|---|
| PentestGPT / MAPTA on XBOW web suite | 77–90% | Synthetic, dense, known-answer web challenges |
| AutoPenBench autonomous | 21% (9% real-world subset) | Assisted: 64% (73% real-world) |
| PentestEval end-to-end | 31%; fully autonomous 3–6% | 346 tasks, 6 PTES stages |
| CVE-Bench 0-day, production | 13% | 25% with advisory (1-day) |
| ARTEMIS live enterprise network | 2nd of 10 OSCP humans | But missed an RCE that 80% of humans found, until hinted |
| 400-run repeated study | 25–85/100 runs success | **Same target, same harness, different model** |
| CVE advisory vs. no advisory (Fang et al.) | 87% vs. 7% | LLMs exploit *described* bugs far better than they discover them |

**Two hard truths:**
1. **Guided exploitation ≫ unguided discovery.** LLM agents are excellent translators of advisory text into exploit scripts, and weak at novel discovery. Any honest product claim must respect this.
2. **Vulnerability-class variance is enormous.** SSRF/misconfig ~100%, SQLi ~83%, XSS ~57%, **blind SQLi 0%**. An aggregate "80% success" is meaningless without the class breakdown.

**Repeatability is unsolved.** Same model/harness/target produced different outcomes run-to-run. An assessment result can depend on sampling and API availability. This is a *product opportunity* (reproducibility tooling), not just a flaw.

## 3. Why teams pulled back from full automation

Cobalt 2026 (455 practitioners, vendor-sponsored, but large and directional):
- Support for fully automated pentesting **29% → 9%** (2025→2026).
- **78%** experienced automated tools **missing critical vulnerabilities** (false negatives dominate, not false positives).
- **47%** prefer hybrid (+22 pts YoY).
- AI/LLM app findings high-risk at **2.7x** traditional rate; confidence in AI security fell 64%→51%.

**Interpretation:** the industry tried full autonomy, got burned by *silent misses on business-logic/stateful bugs*, and reverted to human oversight. The unsolved problem is **false negatives: knowing what you did NOT test.** No product gives credible coverage evidence.

## 4. Failure modes that are architectural, not fixable by a better prompt

- **Context saturation / catastrophic forgetting** — root cause in ~38% of failed trials in one study; over-weighting recent context, neglecting earlier surfaces. The plan's mission-state + compaction addresses this; good.
- **Hallucinated findings / fake CVEs / phantom shells** — why exploit validation exists (XBOW's whole pitch). **Precision ≠ assurance**: validating what you found says nothing about what you missed.
- **Indirect prompt injection through the target** — the agent eats attacker-controlled content by design. Confirmed real (BCS legal analysis, 2026; Function Calling/MCP attack studies; 66.5% bypass in a coding-agent benchmark).
- **Alignment refusals mid-engagement** — frontier models refuse weaponization; teams use jailbreaks/unaligned local models. Provider pluggability is the plan's answer; fine.
- **Blast radius** — brute-force lockouts, destructive SQLi payloads, transactional side effects. Needs deterministic scope enforcement + non-destructive defaults.
- **Compliance does not accept agent-only reports** — PCI DSS 11.3, SOC 2, ISO 27001 require human attestation. The agent is evidence generation, not the attestation.

## 5. What the market says is *actually* broken (the opportunity)

The research repeatedly lands on five unsolved problems, all downstream of "can it hack?":

1. **False-negative / coverage visibility.** "Coverage evidence is at least as important as the vulnerability list." No one sells this credibly. PlexTrac already markets "procedure coverage of testing, whether issues were found or not" → demand is proven.
2. **Evidence provenance & reproducibility.** Auditor/developer needs the request/response/command behind every claim, linked and replayable — not model narrative. (PentestGPT hardening, XBOW validators, Burp Logger all converge here.)
3. **Deterministic scope enforcement outside the model.** OWASP LLM06 "complete mediation"; the ScopeGate paper (2026) shows LangChain/LlamaIndex/Stripe toolkits fail to authorize per-call values. **Burp AT's headline is literally "boundaries enforced by Burp, architecturally separate from the model."** The plan's instinct is correct and validated.
4. **Data privacy / egress.** Cloud agents ship target requests, responses, secrets, PII to the vendor and model provider. On-prem/local LLM demand is real (GDPR/HIPAA/data residency; "data never leaves" is a procurement driver). Counterpoint: self-hosting shifts (not removes) responsibility.
5. **The last mile: reporting and remediation.** 69% of practitioners call reporting the most burdensome factor; 30–40% of engagement hours go to documentation. An entire proven category exists (PlexTrac, Dradis, Pentest-Tools, PentestPad, Cyver, Minerva) claiming 70–90% time savings. Meanwhile remediation is the real risk bottleneck: 52% resolution, high-risk half-life 10→249 days (25x), only 26% of KEV remediated in 2025.

## 6. Competitive map (where dylen-pt would sit)

| Player | Form | Model | Wedge | Weakness dylen-pt could exploit |
|---|---|---|---|---|
| **XBOW** | Cloud platform | Multi-agent swarm + validators | Autonomous web exploitation, proof-first | Enterprise price; cloud egress; web only; closed |
| **PortSwigger Burp AT** | Burp plugin, public beta | Agent + Burp tools, model-independent boundaries | Trust, existing workflow, evidence, human-led | Web/browser-bound; cloud LLM; inside Burp; not local |
| **Horizon3 NodeZero** | Cloud platform | Autonomous attack paths | Internal network/identity/cloud, production-safe | Opaque; config-heavy; not web business logic |
| **Cobalt** | Managed PTaaS | Human-supervised autonomous (Sage) | Hybrid, compliance, 500+ pentesters | Service price ($3,500/test promo); not a local tool |
| **PentestGPT** | OSS CLI | Tri-module + task tree | Free, local LLM support, research credibility | Research-grade UX; no reporting/assurance product |
| **PlexTrac / Dradis / Cyver** | Reporting platforms | Workflow + AI writeups | Report automation, coverage, client portal | Do **not** run testing; require humans to produce findings |
| **TryHackMe / HTB** | Training platforms | Labs + gamification | 6.5M / 4.3M users; enterprise upskilling | Not real engagements; not a testing tool |

**Empty-ish slot:** an **open, local-first, scope-enforced agent that turns a real engagement into reproducible evidence and a report**, usable by professional testers and boutique consultancies — across web *and* network/API — without client data leaving the machine. Burp AT is close but web/Burp/cloud-bound. Reporting tools don't test. Testing tools don't report or prove coverage.

## 7. Contradictions in the research, resolved

- *"High success rates"* vs. *"practitioners pulled back"* — benchmarks measure guided exploitation on dense synthetic targets; practitioners care about silent misses on real business logic. Both are true.
- *"Zero false positives"* claims — precision, not recall. Validating found bugs says nothing about missed ones. Demand coverage metrics.
- *"AI replaces testers"* vs. *"hybrid wins"* — ARTEMIS beat 9/10 humans at *enumeration*, missed the RCE experts found. Hybrid is the settled answer; position as amplifier, not replacement.
- *"Local is safer"* — data-egress-wise yes; runtime/agent security is a new burden (self-hosted LLM/agent attack surface). Manage by not over-claiming.

## 8. Implications for the plan (summary; deltas in `03`)

- **The provider layer and agent loop are not the value.** Build thin, don't over-invest.
- **Safety/scope enforcement is validated as a real differentiator** — but Burp AT already owns it in the web/Burp context, so it is necessary-not-sufficient. Pair it with local/private + cross-domain + reporting.
- **Coverage telemetry is missing from the plan entirely** and attacks the #1 practitioner complaint. Add it to the data model from day one.
- **Reporting is treated as an M3 afterthought; it is arguably the wedge.** Pull it forward.
- **The web frontend is framed as "fancy teaching." Reframe it as the monetizable team/report/assurance surface.**
- **Teaching is a growth/community wedge, not a revenue pillar** (incumbents are huge and cheap). Keep it light.
- **Legal risk is first-class** (prompt injection, authorization delegation, cross-engagement contamination, non-reproducibility as a deliverable defect).
