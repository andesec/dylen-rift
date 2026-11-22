# Reconnaissance action cookbook

Concrete, read-only actions for building a research plan. All examples assume
`<url>`/`<host>` are in-scope. Prefer typed `HttpAction`, `BrowserAction`,
`TcpConnectAction`, and bounded `dig` `ShellAction` steps so they run
automatically under the default engagement policy.

## Reachability and TLS certificate inspection

Use a managed `HttpAction` (`GET`, `follow_redirects=True`, `expected_effect="inspection"`):
- Target: `<url>`
- The managed HTTP gateway automatically records the upstream TLS certificate metadata (`subject`, `issuer`, `subject_alt_names`, validity window, negotiated TLS version/cipher, and SHA-256 fingerprint) alongside response headers and body. Do not use `openssl s_client` in the shell.

## DNS and addressing

```bash
dig +short A <host>; dig +short AAAA <host>; dig +short CNAME <host>
```

- Keep DNS steps to `dig` lookups (`A`, `AAAA`, `CNAME`) without chaining non-DNS tools so they run automatically through the controlled DNS relay.
- Multiple A records or a CNAME to a CDN hostname → the app is fronted.
- A single direct A record → likely a straight origin.

## HTTP and server fingerprint

Use a managed `HttpAction` (`HEAD` or `GET`, `expected_effect="inspection"`):
- Look at `Server`, `Via`, `X-Powered-By`, `Set-Cookie`, caching headers, and any `X-*` product hints.

## Metafiles and well-known paths

Use managed `HttpAction` (`GET`, `expected_effect="inspection"`):
- `<url>/robots.txt`
- `<url>/sitemap.xml`
- `<url>/.well-known/security.txt`

Disallowed entries and sitemap URLs are direct leads to test later.

## Application surface and rendered UI

- Use `BrowserAction(operation="navigate", url="<url>")` to inspect rendered DOM structure, forms, links, script `src`s, and captured background network requests.
- Use `HttpAction(method="GET", url="<url>")` to inspect raw HTML or discovered JS bundles.

## Small, targeted endpoint probe

Only for a handful of high-signal paths, one managed `HttpAction(method="GET", ...)` each:
- `<url>/dylen-canary-404` (establish soft-404 / SPA catch-all baseline)
- `<url>/api`, `<url>/graphql`, `<url>/login`

Do not turn this into a directory brute-force.

## Optional: bounded port reachability check

Only when port checks are justified against an in-scope host:
- `TcpConnectAction(host="<host>", ports=[80, 443, 8080, 8443])`
- Do not run `nmap` in the shared shell.

## Safety reminders

- Read-only, bounded, in-scope. No authentication attempts, no payloads.
- Name targets literally; variables and interpreters are denied by the gate.
- One decisive request beats a flood. Respect the engagement rate limit.
