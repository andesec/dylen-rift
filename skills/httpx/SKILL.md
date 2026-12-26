# httpx

## Purpose
Verifies whether an authorized host or URL serves HTTP/HTTPS traffic and records response metadata (status code, title, web server, detected technologies) in structured JSON lines.

## Scope & Permissions
- **Risk tier:** Discovery (Tier 1).
- **Pre-flight check:** Target URL or host:port must match **Scope & Rules** (and must not hit excluded paths).
- **Authenticated checks:** If a saved login/token is selected, Dylen Rift injects `$RIFT_AUTH_HEADER` via an ephemeral `0600` workspace file that is removed before the tool runs — never as a visible CLI literal.
- **Rate limiting:** Enforces the Engagement's requests-per-second cap (`-rl`).

## Output Ingestion
Completed JSON lines upsert **Service** and **Host** entries in **Files & Logins** atomically. Partial lines from early interruption (`Ctrl+C` / **Pause**) are ignored without corrupting stored records.

## Authorized Use
Run only against authorized targets or isolated **Practice Labs**.
