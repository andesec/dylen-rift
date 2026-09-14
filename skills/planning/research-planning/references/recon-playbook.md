# Reconnaissance & Topography Playbook

Concrete technique reference for the research planner. Read-only and non-destructive throughout.
Substitute real in-scope values for `<url>`, `<host>`, `<port>`, `<ip>`. Always bound requests with `--max-time`.

## P0 — Reachability & Baseline Response

```bash
# Status, effective URL, redirect count, timing
curl -sS -o /dev/null -w 'code=%{http_code} url=%{url_effective} redirects=%{num_redirects} time=%{time_total}s\n' \
  --max-time 10 <url>

# Follow redirects to observe the landing route and canonical host
curl -sSIL --max-time 15 <url> | grep -iE '^(HTTP/|location:)' 

# Baseline headers
curl -sSI --max-time 10 <url>
```

## P1 — Addressing, Network & Infrastructure Profiling

```bash
# DNS resolution & CDN characterization
dig +short A <host>
dig +short AAAA <host>
dig +short CNAME <host>

# Network & service profiling with nmap (when IP/host is reachable and in scope)
nmap -sV -Pn --top-ports 50 --host-timeout 30s <host/ip>

# Inspect TLS certificate, subject, issuer, and SANs
openssl s_client -connect <host>:443 -servername <host> </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates
```

- Many A records or a CNAME to a CDN hostname → fronted application (Cloudflare, Fastly, Akamai, CloudFront).
- Direct origin IP → identify web server daemons, backend proxies, and alternate open ports.

## P2 — Application-Supplied Metadata & Closed-Loop Route Discovery

```bash
# Fetch well-known discovery files
curl -sS --max-time 10 <url>/robots.txt
curl -sS --max-time 10 <url>/sitemap.xml
curl -sS --max-time 10 <url>/.well-known/security.txt
```

*Closed-loop action*: Extract all paths listed in `Allow:` and `Disallow:` directives from `robots.txt` and `<loc>` entries from `sitemap.xml`. Add these directly to candidate route investigation.

## P3 — Application Surface, Bundle Extraction & Soft-404 Diffing

```bash
# Fetch landing page HTML and inspect scripts / metadata
curl -sS -L --max-time 15 <url> | head -c 30000

# Extract script bundle sources (e.g. SvelteKit _app/immutable, Webpack static/js)
curl -sS -L --max-time 15 <url> | grep -oiE '<script[^>]+src="[^"]+"' | head -30

# Extract route and API path strings from a discovered bundle
curl -sS --max-time 15 <url>/_app/immutable/entry/app.js | grep -oE '"/[a-zA-Z0-9_./?=-]+"' | sort -u | head -50

# Soft-404 / Fallback Route Diffing
# 1. Establish canary baseline for non-existent route (e.g. SPA fallback 200.html)
curl -sSI --max-time 10 <url>/dylen-canary-404

# 2. Compare candidate paths against canary (ETag, Content-Length, Status)
curl -sSI --max-time 10 <url>/api
curl -sSI --max-time 10 <url>/dashboard
```

Interpretation: If a candidate endpoint returns the identical ETag and Content-Length as `/dylen-canary-404`, it is caught by the client-side catch-all router (`200.html` / `index.html`) and is not a real server-side endpoint.

## P4 — Lightweight Harmless Active Recon

```bash
# 1. HTTP Method Differentials (map allowed verbs and gateway routing)
curl -sS -I -X OPTIONS --max-time 10 <url>/api/
curl -sS -I -X POST --max-time 10 -H "Content-Type: application/json" -d '{}' <url>/api/

# 2. Benign Error Elicitation (map runtime error templates and database indicators)
curl -sS -i --max-time 10 -H "Content-Type: application/json" -d '{"invalid":' <url>/api/

# 3. Cache-Busting (distinguish edge/CDN cache from origin handling)
curl -sSI --max-time 10 "<url>/?cb=dylen$(date +%s)"
```

## P5 — Authentication & Trust Boundary Mapping

```bash
# Locate auth endpoints and forms
curl -sS -L --max-time 15 <url> | grep -oiE '(href|action)="[^"]*(login|signin|register|signup|auth|oauth)[^"]*"'

# Inspect login response headers and cookie flags
curl -sSI --max-time 10 <url>/login
```

Evaluate whether authentication is handled by origin cookies, JWT bearer tokens, or direct BaaS SDKs (Firebase Auth, Supabase).

- Separate in-scope hosts/ports: repeated `Server`/cert differences, API host.
- Object storage: S3/GCS/Azure URLs in the page or JS (WSTG-CONF-11).
- Third-party JS: analytics, chat, CDN — note them (often out of scope).
- Integrations: SSO/OIDC/SAML endpoints, webhook URLs, outbound fetches.
- Cloud hints: `X-Amz-*`, `X-Goog-*`, `Via: 1.1 google`, metadata-looking URLs.

## Optional tools (only when justified and in scope)

```bash
# One light service check when headers are inconclusive
nmap -sV --version-light --host-timeout 60s -p 80,443,8080,8443 <host>

# TLS configuration snapshot (read-only)
openssl s_client -connect <host>:443 -servername <host> </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
```

No full-range sweeps, no aggressive timing (`-T4`/`-T5`), no vuln scripts during
research.

## Turning the playbook into steps

1. Always start with P0 reachability.
2. Pick the 3–5 highest-yield questions for this target (fronted vs origin?
   which framework? where are the entry points? how does auth work?).
3. Write one literal command per question with a short timeout.
4. State the artifact each command should produce and the hypothesis it tests.

## Safety

- Read-only, bounded, in scope. No authentication attempts, no payloads, no
  directory brute-force.
- Literal targets only; the gate denies opaque destinations.
- Respect rate limits; one decisive request beats a flood.
