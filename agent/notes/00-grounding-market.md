# Grounding notes — market & context (pre-research)

Captured 2026-09-10. Preliminary; to be merged with research from Claude/Gemini/ChatGPT.

## 1. Competitor landscape — autonomous pentest is a hot, funded red ocean

**XBOW** — the reference point.
- Autonomous offensive security platform for **web apps**, enterprise-focused.
- Raised **$120M** (plus $35M strategic), Sequoia-led; Top-1 US on HackerOne leaderboard; 200+ zero-days claimed.
- Core pitch: **proof, not maybe** — every finding independently validated with a working exploit; deterministic validators to kill AI hallucinations.
- Explicitly positions "a model is not a pentesting platform": the hard part is harness, scope/safety, orchestration, cost control, model routing, workflow integration, trust.
- Published: at easy/medium it beat all human testers; at **hard** tasks it lost to expert humans (but beat junior/senior staff).

**The rest of the field:** Horizon3.ai NodeZero, Pentera, Escape, Aikido, StackHawk, Penligent, HackerAI, Hadrian, Promptfoo. Buying conversations group them together; they solve different problems (exposure validation vs. app offense vs. CI/CD runtime vs. LLM testing).

**Open source / academic:**
- **PentestGPT** (USENIX Security 2024) — the plan's direct ancestor. Iteration loop, context file, restart-with-context, session persistence, multi-model support. Claims **86.5% (90/104)** on an XBOW validation-suite experiment Dec 2025. Fully autonomous now.
- Large research wave: CAI, BreachSeek, RedTeamLLM, AutoPT-PDDL, Incalmo, etc. (2024–2026). A 2026 survey ("Agent4Pentest") now exists. **The architecture the plan describes is largely the state of the art / commoditized.**

**Implication:** "AI that autonomously pentests web apps" is not a differentiator in 2026 — it's table stakes and crowded. The plan's edge has to come from somewhere else.

## 2. Legal / safety — this is where the real novelty and risk live

- **BCS (barrister Richard Hanstock, Jun 2026) — "New legal questions: agentic pen testing":**
  - Most risks are old pentest-contract risks; what changes is *how controls are delivered* — an agent needs a **coded rule to stop pulling on a thread** where a human uses judgement.
  - New, unprecedentented problems: **prompt injection through the target itself** (agent ingests attacker-controlled content from the app under test); CVE-2025-12420 (ServiceNow, 9.3) cited as an agentic security failure.
  - **Authorization delegation**: can a firm delegate authorization to an agentic platform? Untested in court. Contracts adding express warranties.
  - **Cross-engagement contamination**: findings from client A training the agent that tests competitor B. New to pentest contracts.
  - Non-determinism is a **deliverable problem** (repro steps that can't be followed are weak evidence), not just liability.
- **arXiv 2606.28679 "Capability Gates Are Not Authorization" (Jun 2026):** LangChain/LlamaIndex/Stripe agent toolkits default to *capability gating* (which tools exist) but **not** deterministic fail-closed *per-call value authorization* before side effects. Proposes ScopeGate (scope, authorization, money ceiling, idempotency, default deny).
  - Directly validates the plan's permission-engine instinct — and shows most frameworks get it wrong. **The plan's "structural scope validation before connecting" is a real, defensible safety surface.**
- **OWASP LLM06 Excessive Agency (2025):** minimize extensions; complete mediation (authorize in downstream systems, never rely on the LLM to decide); scope to the user's authority. The plan aligns with this.
- **CSA / Sysdig (May 2026):** first confirmed wild intrusion where an LLM agent autonomously drove a full post-exploitation chain (CVE-2026-39987). Framing: post-exploitation shifting from skill-intensive to an **inference-budget problem**. Reputational/regulatory spotlight is on this class of tool.
- **arXiv 2504.03255** — principal-agent liability for LLM agents (product vs. vicarious liability frameworks).

**Implication:** safety/authorization could be the *product*, not just a feature. But it also means shipping an autonomous exploitation tool carries real legal/reputational exposure that must be designed for from day one.

## 3. Monetization patterns — commercial open source

- **Open core** is the dominant, proven model: free functional core + paid premium (enterprise auth/SSO/RBAC, audit logging, compliance reporting, tenant isolation). Revenue from a few $k/yr (small teams) to six figures (large deployments).
- **SaaS/managed** where the real pain is operational (hosting, on-call, compliance). Entry ~$50/mo → thousands.
- **Freemium** for easy trials.
- "How much is open vs. proprietary?" is the central strategic question.
- **Security (12%) and DevTools (11%)** are top-2 categories for commercial open source (LF 2025 report); dev tools/core infra are 5x more likely to be COSS; opensource is default GTM for dev tools.
- SaaS + proprietary layer on top of OSS is the standard play (Levine/a16z critique of pure support-selling).
- Hybrid enterprise stacks: OSS at the edges, commercial core for compliance/reporting/support. **Compliance reporting is consistently paywalled.**

## 4. Training market — huge, but giant incumbents

- **TryHackMe:** ~6.5M users, 1000+ teams, browser-based gamified labs, individual + business tiers, ISO27001.
- **Hack The Box:** 4.3M members, 1.5k+ orgs, Forrester Wave Leader Q1 2026, acquired LetsDefend, launched **HTB AI Range** (controlled range to test/benchmark autonomous AI security agents, humans vs. agents side-by-side).
- Both are moving hard into **enterprise upskilling + AI-agent evaluation**.
- **Implication:** "teaching pentesting" as a standalone product competes with free/cheap, polished giants. The plan's inline teaching must be a *differentiator of the pentest tool*, not a standalone training product.

## 5. Emerging synthesis threads (to test against research)

1. **The autonomous-pentest core is commoditized.** PentestGPT + a dozen papers already do iteration loops, context files, multi-model. Don't sell "the agent."
2. **The plan's true differentiators are (a) safety/authorization architecture and (b) teaching.** Both are underrepresented in the crowded field.
3. **Monetization likely wants to be open-core:** free local CLI (BYO API key) → paid team/enterprise tier around audit, compliance reporting, scope governance, multi-user, hosted event UI. This matches security+devtools COSS patterns and the fact that enterprises pay for *control and trust*, not for the agent loop.
4. **Teaching-as-differentiation points at individuals/students/junior pentesters and educators** — but the incumbents make direct training monetization hard. Maybe teaching is a **top-of-funnel / community wedge**, not the revenue.
5. **Biggest strategic risk isn't competition, it's liability.** An autonomous exploitation tool with BYO LLM that gets jailbroken or escapes scope is a headline waiting to happen.

## 6. Open questions for the synthesis
- Who actually pays? Enterprise security teams (vs. XBOW) or individual learners (vs. THM/HTB)? The plan straddles both.
- Can a **local, BYO-key, open-source** tool be monetized at all, or is it a portfolio/credibility play?
- Is "teaching" the wedge or the product?
- Does "UI-agnostic core + web later" add value or just scope?
- What's the one thing here that XBOW/PentestGPT/THM do NOT do?
