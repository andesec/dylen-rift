---
name: research-planning
description: >-
  Build the application model for an authorized web engagement through phased,
  non-destructive reconnaissance, and turn it into a concrete research plan of
  managed HTTP, browser, TCP, and bounded DNS steps. Use at the start of every
  engagement, before any testing, and whenever the target surface, technology,
  entry points, or trust boundaries are not yet understood well enough to write
  a relevant test plan. Covers reachability, addressing and infrastructure,
  technology fingerprinting, application surface and entry-point discovery,
  authentication/session mapping, and architecture/trust-boundary analysis,
  aligned to OWASP WSTG Information Gathering (WSTG-INFO).
license: MIT
allowed-tools: http browser tcp_connect shell
metadata:
  framework: OWASP-WSTG
  phase: research
  version: v4.2
  sources:
    - https://owasp.org/www-project-web-security-testing-guide/v42/
    - https://portswigger.net/web-security/all-topics
  wstg_refs:
    - WSTG-INFO-01
    - WSTG-INFO-02
    - WSTG-INFO-03
    - WSTG-INFO-04
    - WSTG-INFO-05
    - WSTG-INFO-06
    - WSTG-INFO-07
    - WSTG-INFO-08
    - WSTG-INFO-09
    - WSTG-INFO-10
---

# Research planning (reconnaissance & topography mapping)

## Purpose

Reconnaissance is not an unthinking port list or a blind directory brute-force. Its job is to produce an **application & infrastructure topography model**: a structured understanding of what the target *is*, its infrastructure layout (Edge → Gateway → App Framework → Backend Data/Auth), what routes and parameters it exposes, how it authenticates, and where its trust boundaries lie. The test plan is derived from that model, so reconnaissance quality sets the ceiling for testing quality.

This skill is focused and evidence-driven. It discovers; it never exploits. The moment a step starts actively exploiting a vulnerability, it belongs in testing, not here.

**Outcome:** a prioritized research plan (4–8 steps) whose results construct the [application model template](references/application-model-template.md) and infrastructure topography so the operator and executor can proceed with complete technical clarity.

## Mindset

- **Universal architecture adaptability.** Discover the architecture on steps 1–2 (SPA/JAMstack, classic server-rendered monolith, pure REST/GraphQL API, microservices, cloud-native/BaaS) and pivot recon techniques accordingly.
- **Model topography, don't guess blindly.** A single request that extracts genuine routes from `robots.txt` or JS bundles beats fifty generic guesses against non-existent paths.
- **Closed-loop self-auditing.** Feed application-supplied leads (`robots.txt`, `sitemap.xml`, HTML scripts, bundle manifests) directly into your investigation list without dropping discovered leads.
- **Strict epistemic tiers.** Every claim is categorized as **Observed** (proven by raw data), **Working Hypothesis** (inferences to be tested), or **Unverified Area**.
- **Respect the boundary.** Scope is absolute. Do not probe out-of-scope siblings or third-party origins.

## Phases

### P0 — Reachability & Edge Baseline (WSTG-INFO-02, WSTG-INFO-04)

Confirm the primary target responds, on which scheme/port, and where redirects land.
- Observe: HTTP status code, effective URL, server headers, and upstream TLS certificate metadata (automatically captured on every managed HTTPS `HttpAction`).
- Action: `HttpAction(method="GET", url="<url>", follow_redirects=True, expected_effect="inspection")`

### P1 — Addressing, Network Profiling & Infrastructure (WSTG-INFO-02, WSTG-INFO-10)

Resolve hostnames, map edge CDN/WAF layers, and profile network infrastructure.
- Observe: A/AAAA/CNAME records; CDN/proxy headers (`CF-Ray`, `Via`, `X-Served-By`, `Age`); TLS certificate subject, issuer, and SANs from the managed HTTPS response.
- DNS Action: `ShellAction(command="dig +short A <host>; dig +short AAAA <host>; dig +short CNAME <host>")` (keep DNS steps limited to `dig` so they run automatically under the engagement's DNS policy; never append `openssl s_client` or `nmap`).
- Network & Port Profiling: When explicit port reachability checks are justified for an in-scope host, use `TcpConnectAction(host="<host>", ports=[80, 443, 8080, 8443])`.

### P2 — Application-Supplied Metadata & Route Discovery (WSTG-INFO-03, WSTG-INFO-05)

Extract high-priority routes and framework clues from application metadata.
- Observe: `robots.txt`, `sitemap.xml`, `/.well-known/security.txt`, and landing page HTML via managed `HttpAction(method="GET", ...)`.
- Closed-Loop Action: Immediately register all disallowed and allowlisted paths and sitemap URLs into the candidate route map.

### P3 — Application Surface, Bundle Extraction & Soft-404 Diffing (WSTG-INFO-05, WSTG-INFO-06)

Map real endpoints, client-side bundles, and API entry points.
- Single-Page Applications: Use `BrowserAction(operation="navigate", url="<url>")` and `HttpAction(method="GET", ...)` to inspect rendered DOM controls, captured network requests, and JavaScript bundles (`_app/immutable/...`, `static/js/...`).
- Soft-404 / Fallback Route Diffing: Compare response headers, ETags, and Content-Lengths of candidate paths against a canary probe (`HttpAction(method="GET", url="<url>/dylen-canary-404")`) to distinguish real endpoints from catch-all fallback templates (`200.html` / `index.html`).

### P4 — Lightweight Harmless Active Probing (WSTG-INFO-06, WSTG-INFO-08)

Probe HTTP methods, error handling, and cache behavior without exploitation.
- HTTP Method Differentials: Send `OPTIONS`, `HEAD`, and `POST` requests to discovered endpoints to map allowed verbs and gateway routing.
- Benign Error Elicitation: Send benign malformed requests (e.g. empty body, invalid JSON) to trigger structured error responses that reveal backend frameworks or database types.
- Cache-Busting: Probe with unique query parameters (`<url>/?cb=12345`) to separate edge caching from origin handling.

### P5 — Authentication & Trust Boundary Mapping (WSTG-IDNT, WSTG-ATHN, WSTG-SESS)

Map how identity, tokens, and authorization boundaries are structured.
- Identify login endpoints, token exchange mechanisms (JWT, session cookies, OAuth/SAML), and direct BaaS entry points (e.g. Firebase Auth/Firestore, Supabase).
- Note the true authorization boundary: server-side API handlers vs client-to-database Security Rules.

### P6 — Synthesise Topography & Application Model

Synthesize observations into the [application model template](references/application-model-template.md):
$$\text{Edge / CDN} \longrightarrow \text{Reverse Proxy / Gateway} \longrightarrow \text{App Framework} \longrightarrow \text{Backend APIs / DB / BaaS}$$
Categorize clearly into **Observed Facts**, **Working Hypotheses**, and **Unverified Areas**.

## Quality Bar

- Every step is non-destructive and evidence-preserving.
- Commands are literal, statically resolvable, and bounded with `--max-time`.
- Closed-loop route extraction ensures application-supplied paths from `robots.txt`/sitemap are investigated.
- Tone is that of a seasoned Principal Consultant: articulate, rigorous, and devoid of agentic boilerplate.

