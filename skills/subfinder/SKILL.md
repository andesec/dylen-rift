# Subfinder

## Purpose
Discovers subdomains associated with an authorized target domain using passive sources and writes structured JSON lines so Dylen Rift can update the Engagement's host inventory.

## Scope & Permissions
- **Risk tier:** Discovery (Tier 1).
- **Pre-flight check:** The target domain must match an allowed rule in **Scope & Rules** and must not match an excluded host.
- **Rate limiting:** Uses the Engagement's configured requests-per-second cap (`-rl`).

## Output Ingestion
Each completed JSON line containing a `host` field is upserted idempotently as a **Host** in **Files & Logins** (with its discovery `source` recorded in metadata). Partial trailing lines left by `Ctrl+C` or **Pause** are skipped safely.

## Authorized Use
Run only against domains you own or have explicit written authorization to assess.
