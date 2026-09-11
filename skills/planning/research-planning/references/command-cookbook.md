# Reconnaissance command cookbook

Concrete, read-only commands for building a research plan. All examples assume
`<url>`/`<host>` are in-scope. Use `--max-time` so nothing hangs.

## Reachability

```bash
curl -sS -o /dev/null -w '%{http_code} %{url_effective}\n' --max-time 10 <url>
```

Follow redirects and show the chain when you need the final destination:

```bash
curl -sS -o /dev/null -w '%{http_code} %{url_effective}\n' -L --max-time 15 <url>
```

## DNS and addressing

```bash
dig +short A <host>
dig +short AAAA <host>
dig +short CNAME <host>
```

- Multiple A records or a CNAME to a CDN hostname → the app is fronted.
- A single direct A record → likely a straight origin.

## HTTP and server fingerprint

```bash
curl -sSI --max-time 10 <url>
```

Look at `Server`, `Via`, `X-Powered-By`, `Set-Cookie`, caching headers, and any
`X-*` product hints. A HEAD is cheap and answers several WSTG-INFO rows.

## TLS certificate

```bash
openssl s_client -connect <host>:443 -servername <host> </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
```

The issuer and SANs reveal shared infrastructure and sibling hostnames (only
test what is in scope).

## Metafiles and well-known paths

```bash
curl -sS --max-time 10 <url>/robots.txt
curl -sS --max-time 10 <url>/sitemap.xml
curl -sS --max-time 10 <url>/.well-known/security.txt
```

Disallowed entries and sitemap URLs are direct leads to test later.

## Application surface

```bash
curl -sS -L --max-time 15 <url> | head -c 20000
```

Extract forms, links, script `src`s, inline `fetch`/XHR URLs, and generator
metadata. This is where entry points and parameters come from.

## Small, targeted endpoint probe

Only for a handful of high-signal paths, one request each:

```bash
curl -sS -o /dev/null -w '%{http_code} %{content_type}\n' --max-time 10 <url>/api
```

Repeat for `/api/v1`, `/rest`, `/graphql`, `/login`, `/admin`. Do not turn this
into a directory brute-force.

## Optional: one light service check

Only when header fingerprinting is inconclusive, against a single in-scope host:

```bash
nmap -sV --version-light --host-timeout 60s -p 80,443,8080,8443 <host>
```

No full-range sweeps, no aggressive timing templates (`-T4`/`-T5`), no
vulnerability scripts during research.

## Safety reminders

- Read-only, bounded, in-scope. No authentication attempts, no payloads.
- Name targets literally; variables and interpreters are denied by the gate.
- One decisive request beats a flood. Respect the engagement rate limit.
