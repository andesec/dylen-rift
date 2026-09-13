# Input Validation & Injection Testing Cookbook

Concrete recipes for each injection class. Every recipe follows the same
structure: baseline → probe → interpret → confirm. Substitute real in-scope
values for `<url>` and `<param>`.

---

## 1. Reflected XSS — Context Analysis (WSTG-INPV-01)

### Step 1: Identify reflection
```bash
curl -sS --max-time 15 '<url>/search?q=dylen_CANARY_xss' | grep -i 'dylen_CANARY_xss'
```

### Step 2: Determine the context
Examine where the canary appears in the response HTML:
- Inside `<p>`, `<div>`, `<span>` → HTML body context
- Inside `value="..."` or `data-x="..."` → HTML attribute context
- Inside `var x = "..."` or `'...'` → JavaScript string context
- Inside `href="..."` or `src="..."` → URL context

### Step 3: Context-appropriate probe

**HTML body context:**
```bash
curl -sS --max-time 15 '<url>/search?q=dylen%3Cb%3Exss%3C%2Fb%3Emarker' | grep -i 'dylen<b>xss</b>marker'
```
If `<b>` tags are unencoded in the response, HTML injection is confirmed.

**HTML attribute context:**
```bash
curl -sS --max-time 15 '<url>/search?q=dylen%22+onmouseover%3D%22alert(1)' | grep -i 'dylen" onmouseover'
```

**JavaScript string context:**
```bash
curl -sS --max-time 15 '<url>/search?q=dylen%22%3Balert(1)%2F%2F' | grep -i 'dylen";alert'
```

### Analysis
- Signal for finding: unencoded HTML metacharacters in an executable context
  with `Content-Type: text/html`.
- Signal for clean: characters encoded as `&lt;`, `&gt;`, `&quot;`, `&#x27;`.
- Not XSS: reflection in `Content-Type: application/json` body.
- Check `Content-Security-Policy` — it may mitigate execution but does not
  eliminate the bug.

---

## 2. Stored XSS (WSTG-INPV-02)

### Step 1: Submit a marker via a write endpoint
```bash
curl -sS -X POST --max-time 15 '<url>/api/comments' \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <TOKEN>' \
  -d '{"body":"dylen<b>stored</b>marker"}'
```

### Step 2: Retrieve the page that renders the stored content
```bash
curl -sS --max-time 15 '<url>/comments' | grep -i 'dylen<b>stored</b>marker'
```

### Analysis
- Signal for finding: unencoded `<b>` tags in the rendered page.
- Requires two separate requests (write + read).

---

## 3. Server-Side Template Injection — SSTI (WSTG-INPV-18)

### Step 1: Safe arithmetic probe
```bash
# Jinja2/Twig style
curl -sS --max-time 15 '<url>/profile?name=%7B%7B7*7%7D%7D'

# Freemarker/ES6 style
curl -sS --max-time 15 '<url>/profile?name=%24%7B7*7%7D'

# ERB style
curl -sS --max-time 15 '<url>/profile?name=%3C%25%3D+7*7+%25%3E'
```

### Step 2: Check response for `49`
```bash
curl -sS --max-time 15 '<url>/profile?name=%7B%7B7*7%7D%7D' | grep '49'
```

### Analysis
- Signal for finding: response contains `49` (evaluated) instead of
  the literal `{{7*7}}`.
- Signal for clean: literal string `{{7*7}}` reflected.
- Engine identification: send `{{7*'7'}}` — Jinja2 returns `7777777`
  (string multiplication), Twig returns `49` (numeric).

---

## 4. OS Command Injection (WSTG-INPV-12)

### Step 1: Identify candidate endpoints
Look for functionality that suggests system calls: ping, lookup, convert,
process, download, or any parameter named `host`, `ip`, `cmd`, `file`.

### Step 2: Append a safe marker
```bash
# Semicolon separator
curl -sS --max-time 15 '<url>/api/ping?host=127.0.0.1%3B+echo+dylen_cmd_marker'

# Pipe
curl -sS --max-time 15 '<url>/api/ping?host=127.0.0.1%7C+echo+dylen_cmd_marker'

# Backtick substitution
curl -sS --max-time 15 '<url>/api/ping?host=127.0.0.1%60echo+dylen_cmd_marker%60'
```

### Step 3: Check for marker or timing
```bash
# Look for the marker string
curl -sS --max-time 15 '<url>/api/ping?host=127.0.0.1;echo+dylen_cmd_marker' | grep 'dylen_cmd_marker'

# Time-based (blind)
time curl -sS --max-time 20 '<url>/api/ping?host=127.0.0.1;sleep+5'
```

### Analysis
- Signal for finding: marker string in response OR >5s response time
  (compared to <1s baseline).
- Signal for clean: marker not present and no timing difference.
- Confirm with a different separator to rule out false positives.

---

## 5. Server-Side Request Forgery — SSRF (WSTG-INPV-19)

### Step 1: Identify URL parameters
```bash
# Common parameter names
curl -sS --max-time 15 '<url>/api/fetch?url=http://127.0.0.1:80/'
curl -sS --max-time 15 '<url>/api/preview?src=http://localhost/'
```

### Step 2: Confirm server-side fetch
```bash
# Compare with an external URL (in-scope only)
curl -sS --max-time 15 '<url>/api/fetch?url=http://127.0.0.1:22/'
```

### Analysis
- Signal for finding: response contains content from the internal service,
  or different status/error for reachable vs unreachable ports.
- Never test with cloud metadata endpoints or out-of-scope hosts.

---

## 6. Prototype Pollution — Client-Side

### Step 1: Test via URL query parameter
```bash
# Check if __proto__ is processed
curl -sS --max-time 15 '<url>/?__proto__[testProp]=dylen_pp_marker'

# Check if constructor.prototype is processed
curl -sS --max-time 15 '<url>/?constructor[prototype][testProp]=dylen_pp_marker'
```

### Step 2: Check for reflection in response
```bash
curl -sS --max-time 15 '<url>/?__proto__[testProp]=dylen_pp_marker' | grep 'dylen_pp_marker'
```

### Analysis
- Client-side PP requires browser confirmation (check `({}).testProp` in
  console). Without a browser, flag as a hypothesis.
- Look for gadgets in JavaScript bundles: properties flowing to `innerHTML`,
  `document.write`, or script `src` attributes.

---

## 7. Prototype Pollution — Server-Side (Node.js/Express)

### Step 1: JSON body probe
```bash
# Status code override
curl -sS -X POST --max-time 15 '<url>/api/settings' \
  -H 'Content-Type: application/json' \
  -d '{"__proto__":{"status":555}}'

# Check if next response uses the overridden status
curl -sS -o /dev/null -w '%{http_code}\n' --max-time 15 '<url>/api/settings'
```

### Step 2: JSON spaces override
```bash
curl -sS -X POST --max-time 15 '<url>/api/settings' \
  -H 'Content-Type: application/json' \
  -d '{"__proto__":{"json spaces":10}}'

# Check if JSON response indentation changed
curl -sS --max-time 15 '<url>/api/data' | head -20
```

### Step 3: Constructor bypass (if __proto__ is filtered)
```bash
curl -sS -X POST --max-time 15 '<url>/api/settings' \
  -H 'Content-Type: application/json' \
  -d '{"constructor":{"prototype":{"status":555}}}'
```

### Analysis
- Signal for finding: observable side-effect (status code change, JSON
  formatting change, new property in response).
- Signal for clean: no observable change.
- Only applicable to Node.js/Express backends.

---

## 8. HTTP Parameter Pollution — HPP (WSTG-INPV-04)

### Test: duplicate parameters
```bash
# Send same parameter twice with different values
curl -sS --max-time 15 '<url>/search?q=first&q=second'
```

### Analysis
- PHP/Apache uses last value, ASP.NET concatenates, Express returns array.
- A WAF may check the first value while the app uses the last (bypass).

---

## 9. XML External Entity — XXE (WSTG-INPV-07)

### Test: benign external entity (in-scope only)
```bash
curl -sS -X POST --max-time 15 '<url>/api/import' \
  -H 'Content-Type: application/xml' \
  -d '<?xml version="1.0"?><!DOCTYPE test [<!ENTITY xxe "dylen_xxe_marker">]><root>&xxe;</root>'
```

### Analysis
- Signal for finding: `dylen_xxe_marker` appears in the response (entity
  was resolved).
- Do not use `file:///etc/passwd` or external DTDs in initial testing.

---

## 10. Open Redirect (WSTG-CLNT-04)

### Test: off-site redirect parameter
```bash
curl -sS -o /dev/null -w '%{redirect_url}\n' --max-time 10 \
  '<url>/login?next=https://evil.example.com'
```

### Analysis
- Signal for finding: `Location` header points to the attacker-controlled URL.
- Signal for clean: redirect is to a whitelisted domain or the parameter
  is ignored.

---

## 11. CORS Misconfiguration (WSTG-CLNT-07)

### Test: reflected origin
```bash
curl -sS -I --max-time 10 '<url>/api/data' \
  -H 'Origin: https://attacker.invalid'
```

### Analysis
- Signal for finding: `Access-Control-Allow-Origin: https://attacker.invalid`
  reflected, especially with `Access-Control-Allow-Credentials: true`.
- Signal for clean: `Access-Control-Allow-Origin` is absent, `null`, or a
  fixed allowlist.
