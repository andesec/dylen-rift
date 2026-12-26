# ffuf

## Purpose
Performs rate-limited HTTP path and endpoint inventory checks against an authorized URL using a wordlist uploaded to the Engagement's isolated workspace (`uploads/wordlist.txt`).

## Scope & Permissions
- **Risk tier:** Active scan (Tier 2) — prompts through the **Permission Gate** before running unless explicitly granted for this engagement.
- **Pre-flight check:** The target URL (with `FUZZ` normalized to a safe placeholder) must pass **Scope & Rules**, including excluded-path rules.
- **Authenticated checks:** Optional saved credentials are supplied via `$RIFT_AUTH_HEADER` from an ephemeral `0600` workspace file removed before execution.
- **Rate limiting:** Uses the Engagement's requests-per-second limit (`-rate`).

## Output Ingestion
Structured JSON `results` entries upsert **Endpoint** records (URL, status, length, word count) into **Files & Logins**. Press `Ctrl+C` or **Pause** in the **Shared Terminal** at any time to stop immediately.

## Authorized Use
Run only against systems you own or have explicit written authorization to test, or inside an isolated **Practice Lab**.
