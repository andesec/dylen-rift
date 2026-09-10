# 03 — Concrete deltas to the plan

Where the existing M0–M5 plan should change given `01-synthesis.md` and `02-value-and-monetization.md`. Ordered by impact.

## A. Reframes (no extra code, big strategy shift)

1. **The product is the trust/evidence/reporting layer, not the agent.**
   Keep the agent loop thin. Every "we're adding a smarter agent capability" decision should be justified by trust/assurance/reporting/coverage value, not by benchmark chasing.

2. **Web frontend (M4) is the paid surface, not "fancy teaching."**
   Rename its purpose: hosted **team + reporting + coverage + client portal**. This is where the Team/Cloud tier lives. The UI-agnostic event core becomes strategically central (it is the seam between free CLI and paid web).

3. **Teaching is a growth loop, not a revenue pillar.**
   Keep inline teaching + `/learn` lightweight; it drives OSS adoption and differentiates vs. black-box platforms. Deprioritize it as a product line (THM/HTB own training).

4. **Provider work is plumbing.**
   Adapt patterns from dylen-engine, keep dylen-pt standalone (the plan's own answer is right), but stop treating OpenCode Go/Zen as a headline feature. Keep a 2-provider smoke path and a `ProviderAdapter` seam. Do not build a 2,300-line provider layer.

## B. Additions (mostly data-model / early, high-leverage)

5. **Coverage telemetry — from M1, not later.**
   The engagement state must record: what was tested, authenticated roles exercised, endpoints reached, attack classes attempted, hypotheses abandoned, commands that errored, scope areas unreachable, and *why* each stopped. This is the #1 fix for the industry's #1 pain (false negatives) and the most defensible feature. PlexTrac proves demand ("procedure coverage … whether issues were found or not").

6. **Evidence provenance as a first-class object.**
   Every finding links to the concrete tool call(s) and observation(s) that support it: request/response, command + output hash, identity/session, timestamps, observable state change. Model narrative must be visually/structurally distinct from deterministic evidence. Replayable reproduction bundle per finding.

7. **Deterministic scope gate modeled on ScopeGate / OWASP LLM06.**
   Fail-closed per-call value authorization (scope, identity, rate, destructive-action ceiling, default deny) *outside* the model, before side effects. DNS-resolution + IP/CIDR + domain checks before connecting. Audit every decision. This is validated by the 2026 research and by Burp AT — it is necessary to be credible, and it's a procurement/legal asset.

8. **Report engine as an early deliverable, not M3 cleanup.**
   Findings → professional report (templates, branding, executive + technical sections, remediation guidance, coverage appendix). Findings/writeup library with reuse. Export MD/DOCX/PDF/JSON. This is the proven, painful last mile and the strongest near-term sell to consultancies.

9. **Local-first + privacy as an explicit product promise.**
   Local model support (Ollama/llama.cpp/OpenAI-compatible) as a first-class path, not an afterthought. Optional redaction/splitting before any cloud call (see LLM-Redactor, 2026). Add a "no client data egress" mode. This unlocks regulated buyers.

10. **Honest measurement & reproducibility surface.**
    Record model + version, attempt budget, tool-call/token budget, network access, hints/credentials given, success verifier, and run the same target multiple times (union coverage). Expose this in session metadata. This directly addresses the field's credibility problem and is a differentiator from vendors who hide it.

## C. Cuts / trims

11. **Cut native tool breadth for now.**
    `nmap`/`ffuf`/`nuclei`/`sqlmap` via shell is fine until the reporting/coverage layer exists. The value is structured *evidence from* tools, not reimplementing tools. Keep `shell` + `http_request` + a parser seam. Revisit in M5.

12. **Cut `/learn` from the critical path.**
    Keep a minimal `teach` tool; defer the full guided-lesson mode. (Plan already moved it to M4 — go further and treat it as optional/community.)

13. **Don't over-build autonomy for the first release.**
    Interactive-first is correct (research: hybrid wins; full automation support collapsed 29%→9%). Auto mode with budgets can come once the assurance layer works. Never ship unattended mode without the scope gate + kill switch.

14. **Drop "UI-agnostic" as a goal in itself**; keep the typed-event core because it enables the paid web surface, but don't spend effort on hypothetical frontends beyond CLI + web.

## D. Revised milestone shape (suggested)

| Phase | Was | Should be |
|---|---|---|
| **M0** | Provider skeleton, streaming chat | Same, but minimal — 2 providers + local model path. Don't gold-plate. |
| **M1** | Agent + shell + permissions + audit | Agent + shell + **deterministic scope gate** + audit + **coverage/evidence data model** |
| **M2** | Methodology + native tools + findings + resume | Methodology + `http_request` + `record_finding` + **evidence provenance + `/status` coverage view** + resume |
| **M3** | Auto + report + teaching | **Report engine + findings library** + auto mode with budgets/compaction. Teaching minimal. |
| **M4** | Web frontend | **Hosted team/report/coverage surface (paid) + client portal** |
| **M5** | Beyond web | Network/API domains + native tool parsers + optional Docker isolation |

## E. Things the user asked and my direct answers

- **Provider provenance:** yes, adapt patterns into a slim standalone PydanticAI-native adapter; do **not** share code directly. But note: this is low strategic stakes — keep it small.
- **What to cut to reach a usable web-pentest agent faster:** cut provider breadth, native tool depth, and heavy autonomy; **pull reporting, coverage, and evidence provenance forward**. The "usable web-pentest agent" is not hard to build — it exists in OSS. The valuable thing is the trustworthy, reportable, private version of it.

## F. Risk register (top items)

| Risk | Mitigation |
|---|---|
| Burp AT owns professional web testing | Differentiate: local/private, cross-domain (network/API), reporting+coverage pipeline, lower price |
| Overclaiming ("zero FPs", "autonomous") | Publish precision/recall/coverage honestly; position as amplifier, not replacement |
| Prompt injection / jailbreak / blast radius | Deterministic scope gate, non-destructive defaults, human approval for high-impact, kill switch |
| Legal exposure (authorization, data, cross-engagement) | Explicit authorization gate, no cross-engagement learning, audit log, clear ToS |
| Solo-builder capacity | Narrow wedge; OSS community; teaching as distribution; open-core revenue |
| Model dependence / non-reproducibility | Multi-provider, local models, record model+budget, repeated runs |
