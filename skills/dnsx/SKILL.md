# dnsx

## Purpose
Resolves DNS records (`A`, `AAAA`, `CNAME`) for an authorized domain or hostname to maintain an accurate Engagement host inventory.

## Scope & Permissions
- **Risk tier:** Discovery (Tier 1).
- **Container enforcement:** All UDP/53 queries inside the isolated container are redirected through Dylen Rift's fail-closed DNS forwarder, which blocks out-of-scope domains and private/cloud-metadata IPs unless explicitly scoped.
- **Rate limiting:** Applies the Engagement's configured requests-per-second limit (`-rl`).

## Output Ingestion
Completed JSON lines upsert **Host** rows in **Files & Logins** along with their resolved record metadata.

## Authorized Use
Run only against authorized targets or isolated **Practice Labs**.
