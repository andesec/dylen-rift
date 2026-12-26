# Nuclei

## Purpose
Executes structured, template-based configuration and exposure checks against an authorized host or URL and records matches as JSON lines for manual review.

## Scope & Permissions
- **Risk tier:** Active scan (Tier 2) — requires explicit user authorization through the **Permission Gate** before executing unless granted for the Engagement.
- **Pre-flight check:** Target must match **Scope & Rules** and not hit excluded paths or hosts.
- **Authenticated checks:** Optional saved credentials are injected via `$RIFT_AUTH_HEADER` from an ephemeral `0600` file (never printed in CLI arguments).
- **Rate limiting:** Applies the Engagement's requests-per-second limit (`-rl`).

## Output Ingestion
Completed JSON lines upsert **Endpoint** records tagged with `template_id` and `severity` into **Files & Logins**. Automated matches always require manual verification before being promoted to a **Confirmed** finding.

## Authorized Use
Run only against authorized targets or isolated **Practice Labs**.
