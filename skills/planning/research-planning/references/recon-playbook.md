# Reconnaissance & Topography Playbook

Concrete technique reference for the research planner. Read-only and non-destructive throughout.
Substitute real in-scope values for `<url>`, `<host>`, `<port>`, `<ip>`. Prefer managed `HttpAction`, `BrowserAction`, `TcpConnectAction`, and standalone `dig` DNS steps so reconnaissance runs automatically under the default engagement policy.

## P0 — Reachability & Baseline Response

Use a managed `HttpAction`:
- `HttpAction(kind="http", method="GET", url="<url>", follow_redirects=True, expected_effect="inspection")`
- Automatically captures HTTP status, redirect destination, response headers, HTML body, and upstream TLS certificate metadata (`subject`, `issuer`, `subject_alt_names`, validity dates, negotiated TLS version/cipher, and SHA-256 fingerprint).

## P1 — Addressing, Network & Infrastructure Profiling

```bash
# DNS resolution & CDN characterization (keep DNS steps pure dig commands)
dig +short A <host>; dig +short AAAA <host>; dig +short CNAME <host>
```

- Many A records or a CNAME to a CDN hostname → fronted application (Cloudflare, Fastly, Akamai, CloudFront).
- Direct origin IP → identify web server daemons, backend proxies, and alternate open ports.
- Do not chain `openssl s_client` or `nmap` in the shell; TLS certificate details are recorded automatically on managed HTTPS requests, and port checks use `TcpConnectAction(kind="tcp_connect", host="<host>", ports=[80, 443, 8080, 8443])`.

## P2 — Application-Supplied Metadata & Closed-Loop Route Discovery

Use managed `HttpAction` (`GET`, `expected_effect="inspection"`):
- `<url>/robots.txt`
- `<url>/sitemap.xml`
- `<url>/.well-known/security.txt`

*Closed-loop action*: Extract all paths listed in `Allow:` and `Disallow:` directives from `robots.txt` and `<loc>` entries from `sitemap.xml`. Add these directly to candidate route investigation.

## P3 — Application Surface, Bundle Extraction & Soft-404 Diffing

- **Rendered page & client bundles:** Use `BrowserAction(kind="browser", operation="navigate", url="<url>")` to capture the rendered DOM, interactive forms/controls, and background XHR/fetch network requests, or `HttpAction(kind="http", method="GET", url="<url>/<bundle-path>")` to inspect discovered script bundles.
- **Soft-404 / Fallback Route Diffing:**
  1. Establish canary baseline for a non-existent route: `HttpAction(kind="http", method="GET", url="<url>/dylen-canary-404")`
  2. Compare candidate paths against the canary (`ETag`, `Content-Length`, status code) via `HttpAction(kind="http", method="GET", url="<url>/api")`.

Interpretation: If a candidate endpoint returns the identical ETag and Content-Length as `/dylen-canary-404`, it is caught by the client-side catch-all router (`200.html` / `index.html`) and is not a real server-side endpoint.

## P4 — Lightweight Harmless Active Recon

- **HTTP Header & Cache Inspection:** Use `HttpAction(kind="http", method="HEAD", url="<url>")` or cache-busted `GET` (`<url>/?cb=dylen1`) to distinguish edge/CDN cache headers (`CF-Cache-Status`, `X-Cache`, `Age`) from origin handling.
- **Method Differentials (when an API endpoint is discovered):** Use `HttpAction` to inspect allowed verbs (`OPTIONS`, `HEAD`) and gateway routing.

## P5 — Authentication & Trust Boundary Mapping

- Locate auth endpoints, login forms, and OAuth/OIDC redirects from the rendered `BrowserAction` observation or `HttpAction` response.
- Inspect login response headers and cookie flags (`HttpOnly`, `Secure`, `SameSite`).

Evaluate whether authentication is handled by origin cookies, JWT bearer tokens, or direct BaaS SDKs (Firebase Auth, Supabase).

- Separate in-scope hosts/ports: repeated `Server`/cert differences, API host.
- Object storage: S3/GCS/Azure URLs in the page or JS (WSTG-CONF-11).
- Third-party JS: analytics, chat, CDN — note them (often out of scope).
- Integrations: SSO/OIDC/SAML endpoints, webhook URLs, outbound fetches.
- Cloud hints: `X-Amz-*`, `X-Goog-*`, `Via: 1.1 google`, metadata-looking URLs.

## Optional tools (only when justified and in scope)

- Use `TcpConnectAction(kind="tcp_connect", host="<host>", ports=[80, 443, 8080, 8443])` when explicit port reachability checks are needed.
- No full-range sweeps, no aggressive timing, no vulnerability payloads during research.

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
