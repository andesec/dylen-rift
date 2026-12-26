# Nmap

## Purpose
Performs non-destructive TCP connect (`-sT`) service and version discovery across the top common ports of an authorized host or CIDR, streaming XML directly to stdout for inventory ingestion.

## Scope & Permissions
- **Risk tier:** Discovery (Tier 1).
- **Licensing note:** Nmap (NPSL) is installed locally inside your isolated container by the local container recipe — it is never linked into the Dylen Rift core binary or redistributed commercially.
- **Pre-flight check:** Target host or CIDR must pass **Scope & Rules**; container egress firewall rules drop out-of-scope destinations.
- **Rate limiting:** Applies `--max-rate` from the Engagement's requests-per-second limit.

## Output Ingestion
XML hostnames, addresses, ports, and service banners upsert idempotently as **Host** and **Service** rows in **Files & Logins**.

## Authorized Use
Run only against authorized systems or isolated **Practice Labs**.
