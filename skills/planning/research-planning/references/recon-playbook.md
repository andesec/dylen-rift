# Reconnaissance playbook

Concrete technique reference for the research planner. Read-only throughout.
Substitute real in-scope values for `<url>`, `<host>`, `<port>`. Always bound
requests with `--max-time`.

## P0 — Reachability

```bash
# Status, effective URL, redirect count, timing
curl -sS -o /dev/null -w 'code=%{http_code} url=%{url_effective} redirects=%{num_redirects} time=%{time_total}s\n' \
  --max-time 10 <url>

# Follow redirects to see the landing page and chain
curl -sSIL --max-time 15 <url> | grep -iE '^(HTTP/|location:)' 

# Plain-HTTP behaviour when the target is https (does it redirect or serve?)
curl -sS -o /dev/null -w 'code=%{http_code}\n' --max-time 10 http://<host>/
```

Interpretation: a 301/308 to HTTPS is normal; a 200 over plain HTTP on an auth
page is a finding seed (WSTG-ATHN-01 / WSTG-CRYP-03). A generic error page with a
product name is a fingerprint seed.

## P1 — Addressing and infrastructure

```bash
dig +short A <host>
dig +short AAAA <host>
dig +short CNAME <host>
dig +short TXT <host>            # SPF/verification tokens can reveal SaaS
dig +short MX <host>            # mail provider hints; informational only
```

- Many A records or a CNAME to a CDN hostname → fronted application. Note the
  vendor (Cloudflare, Fastly, Akamai, CloudFront) from the CNAME or headers.
- A single direct A record → likely a straight origin.
- Certificate Transparency can reveal sibling hostnames for **in-scope** domains:

```bash
curl -sS --max-time 15 'https://crt.sh/?q=%25.<domain>&output=json' \
  | head -c 20000
```

Use CT output only to enumerate hosts that are themselves in scope; do not pivot
to out-of-scope siblings.

## P2 — Technology fingerprint

```bash
# Full headers, twice: once with a normal path, once with a bogus path
curl -sSI --max-time 10 <url>
curl -sSI --max-time 10 <url>/dylen-probe-404

# A HEAD plus body hints
curl -sS -D - -o /tmp/home.html --max-time 15 -L <url>

# Favicon hash (product fingerprint; mmh3 is standard, fall back to sha256)
curl -sS --max-time 10 <url>/favicon.ico | shasum -a 256
```

Look for: `Server`, `Via`, `X-Powered-By`, `X-Generator`, `X-AspNet-Version`,
`X-Drupal-Cache`, `Set-Cookie` names, cache headers (`CF-Cache-Status`,
`X-Cache`, `Age`), and security headers (their absence is a seed).

Cookie-based fingerprints:

| Cookie prefix | Stack |
|---|---|
| `connect.sid` | Express/Node |
| `JSESSIONID` | Java (Tomcat/Servlet) |
| `PHPSESSID` | PHP |
| `ASP.NET_SessionId` | ASP.NET |
| `csrftoken`/`sessionid` pair | Django |
| `_rails_session`/`_session_id` | Rails |
| `laravel_session` | Laravel |

Error-page fingerprints: a default 404/500 template often names the framework or
web server. Request a nonexistent path and read the template.

## P3 — Application surface and entry points

### Metafiles

```bash
curl -sS --max-time 10 <url>/robots.txt
curl -sS --max-time 10 <url>/sitemap.xml
curl -sS --max-time 10 <url>/.well-known/security.txt
curl -sS --max-time 10 <url>/human.txt
```

`Disallow:` entries and sitemap URLs are direct leads. Their absence is also a
result (nothing to hide there).

### Homepage content and leaks

```bash
curl -sS -L --max-time 15 <url> | head -c 40000
```

Extract:

- **Forms**: `<form action= method= enctype=>` and every `<input name=>`,
  `<select>`, `<textarea>`. These are entry points with parameters.
- **Links and routes**: `href`, and SPA routes in JS.
- **Scripts**: `<script src>` (bundles, vendors, versions) and inline JS.
- **API calls**: `fetch(`, `axios.`, `XMLHttpRequest`, `$.ajax`, and absolute
  `/api/...` strings.
- **Comments and meta**: HTML comments, `generator` meta, TODO/FIXME, emails,
  internal hostnames, keys, version strings (WSTG-INFO-05).

### JavaScript analysis (static, no browser needed)

```bash
# Find script sources from the page
curl -sS -L --max-time 15 <url> | grep -oiE '<script[^>]+src="[^"]+"' | head -50

# Fetch a bundle and extract endpoint-like strings
curl -sS --max-time 15 <url>/static/js/main.js \
  | grep -oE '"/[a-zA-Z0-9_./?=-]+"' | sort -u | head -100

# Sourcemaps can reveal original source
curl -sSI --max-time 10 <url>/static/js/main.js.map
```

Endpoints, parameter names, hidden routes, and API versions frequently live
here. This is often the highest-value recon step for SPAs.

### API and spec discovery

```bash
for p in /openapi.json /swagger.json /api-docs /v2/api-docs /graphql /api /api/v1 /rest; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "<url>$p")
  printf '%s %s\n' "$code" "$p"
done
```

A spec file hands you the entire API surface. GraphQL with introspection
enabled hands you the schema.

## P4 — Authentication and session mapping

```bash
# Find auth endpoints in the page and JS
curl -sS -L --max-time 15 <url> | grep -oiE '(href|action)="[^"]*(login|signin|register|signup|reset|password)[^"]*"'

# Inspect the login flow without submitting real credentials
curl -sS -i --max-time 15 <url>/login | grep -iE '^(set-cookie|location|www-authenticate)'
```

Record: session cookie name/flags/format; whether login returns a cookie or a
JWT; redirect-after-success vs after-failure; presence of CSRF tokens; whether
registration is open. Do **not** attempt authentication here — that is testing.

## P5 — Architecture and trust boundaries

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
