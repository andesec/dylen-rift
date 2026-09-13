---
name: injection
description: >-
  Detect and verify input validation and injection vulnerabilities across web
  applications and APIs using OWASP WSTG methodology. Use when testing
  Cross-Site Scripting (Reflected, Stored, DOM), Server-Side Template Injection
  (SSTI), OS Command Injection, Server-Side Request Forgery (SSRF), HTTP
  Parameter Pollution, Prototype Pollution (client-side and server-side), and
  other input validation flaws. Covers context-aware testing, encoding bypass,
  WAF interaction, false-positive discipline, and stack-specific tells.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-INPV
    - WSTG-INPV-01
    - WSTG-INPV-02
    - WSTG-INPV-03
    - WSTG-INPV-04
    - WSTG-INPV-05
    - WSTG-INPV-06
    - WSTG-INPV-07
    - WSTG-INPV-08
    - WSTG-INPV-09
    - WSTG-INPV-10
    - WSTG-INPV-11
    - WSTG-INPV-12
    - WSTG-CLNT
    - WSTG-CLNT-01
---

# Input Validation & Injection Testing Methodology

## Why it breaks

Every injection class shares the same root cause: **data crosses into a
different language or interpreter without being treated as data.** The
languages vary — HTML, JavaScript, a shell, a template engine, LDAP, XML,
a URL fetcher, the JavaScript prototype chain — but the pattern is always
untrusted input reaching an evaluation context.

The tester's instinct: **find where input changes meaning when it contains
metacharacters.** The *context* where your input lands determines the class,
the test, and the proof.

## Safety & boundaries

- Non-destructive only: no `rm`, no `DROP`, no denial-of-service payloads.
- Use safe arithmetic markers (`{{7*7}}`, `${99+1}`) for SSTI; single
  quotes and syntax breaks for injection classes.
- Minimise proof: one reflected marker, one evaluated expression, one
  command output is enough.
- For SSRF, only target in-scope addresses. Never target cloud metadata
  (`169.254.169.254`) or third-party hosts.
- For prototype pollution, only confirm the source; do not chain to RCE
  in production without explicit engagement authorisation.

## Universal method

Every injection test follows the same discipline:

1. **Identify input vectors.** Search, URL path, query params, headers,
   JSON body fields, cookies, file upload names, multipart fields. If it
   reaches the server, it is a candidate.
2. **Baseline.** Record the normal response for the unmodified request.
3. **Determine the output context.** Where does your input appear in the
   response? HTML body, HTML attribute, JavaScript string, JSON value, URL,
   HTTP header, nowhere (blind). The context determines the payload.
4. **Probe with a context-appropriate marker.** One probe, one change.
5. **Interpret the response.** Compare against baseline. Distinguish
   reflection from execution, error from injection.
6. **Confirm with an independent signal.** Repeat or use a variant.
7. **Record evidence and coverage.**

---

## 1. Cross-Site Scripting — XSS (WSTG-INPV-01, 02; WSTG-CLNT-01)

### Root cause

User input is included in an HTML or JavaScript response without
context-appropriate encoding. The browser interprets the input as code.

### Context analysis (the critical step)

**Reflection is not execution.** Before claiming XSS, determine *where*
your input lands:

| Context | What you see | What you need |
|---|---|---|
| **HTML body** | `<p>YOUR_INPUT</p>` | A new tag: `<img src=x onerror=alert(1)>` |
| **HTML attribute** | `value="YOUR_INPUT"` | Break the attribute: `" onmouseover="alert(1)` |
| **JavaScript string** | `var x = "YOUR_INPUT"` | Break the string: `"; alert(1)//` |
| **URL/href** | `href="YOUR_INPUT"` | `javascript:alert(1)` or protocol injection |
| **JSON value** | `{"key":"YOUR_INPUT"}` | Usually not executable unless injected into `innerHTML` |
| **HTTP header** | `Location: YOUR_INPUT` | Header injection / CRLF (different class) |

### Reflected XSS method

1. Send a **canary string** with HTML metacharacters: `dylen<b>xss</b>marker`.
2. Search the response body for the canary. Note the **exact context**.
3. If reflected unencoded in an executable HTML context, send a benign
   proof-of-concept: `<img src=x onerror=alert(1)>`.
4. Check the `Content-Type` header — `application/json` responses are not
   directly executable as XSS in modern browsers.
5. Check CSP headers — they may mitigate execution but the bug still exists.

### Stored XSS

Same as reflected but the payload persists — it requires submitting via one
request and observing execution on a later page load. Requires two requests.

### DOM XSS (static reasoning without a browser)

Without browser execution, reason from JavaScript source analysis:
- **Sources:** `location.hash`, `location.search`, `document.referrer`,
  `postMessage`, `document.URL`, URL fragment.
- **Sinks:** `innerHTML`, `outerHTML`, `document.write`, `eval`,
  `setTimeout` with string arg, `location.href` assignment.
- Flag as a **hypothesis** for browser confirmation. Do not claim DOM XSS
  without execution evidence.

### False positives for XSS

- Reflected but HTML-encoded (`&lt;`, `&gt;`) → not XSS.
- Reflected in `application/json` response → not directly exploitable.
- Reflected in a context with strict CSP `script-src 'nonce-...'` → mitigated
  (still report the reflection, lower severity).
- Self-XSS (only the attacker's own browser is affected) → informational.

---

## 2. Server-Side Template Injection — SSTI (WSTG-INPV-18)

### Root cause

User input is concatenated into a server-side template that is then
evaluated. The template engine executes the input as code.

### Detection tree

Use safe arithmetic probes to distinguish reflection from evaluation:

```
{{7*7}}     → 49  = evaluation (Jinja2, Twig, Handlebars, Angular)
${7*7}     → 49  = evaluation (Freemarker, Thymeleaf, ES6 template)
<%= 7*7 %> → 49  = evaluation (ERB/Ruby, EJS)
#{7*7}     → 49  = evaluation (Pug/Jade, Slim)
```

If you see `49` instead of the literal string, the template engine evaluates
your input.

### Engine identification

| Probe | Result | Engine |
|---|---|---|
| `{{7*'7'}}` | `7777777` | Jinja2 (Python) |
| `{{7*'7'}}` | `49` | Twig (PHP) |
| `${7*7}` | `49` | Freemarker (Java), Thymeleaf |
| `<%= 7*7 %>` | `49` | ERB (Ruby) |
| `#{7*7}` | `49` | Pug/Jade (Node) |

### False positives

- The literal string `{{7*7}}` appears in the response → client-side
  template or no evaluation. Not SSTI.
- Angular/Vue `{{ }}` in the client → DOM-based, not server-side.

---

## 3. OS Command Injection (WSTG-INPV-12)

### Root cause

User input reaches a system call (`exec`, `system`, `popen`, `child_process`,
`subprocess.run`) and shell metacharacters are interpreted.

### When to suspect

- Functionality that interacts with the OS: ping, DNS lookup, file conversion,
  image processing, PDF generation, log viewers, ZIP extraction.
- Parameters named `host`, `ip`, `cmd`, `command`, `file`, `path`.

### Safe confirmation markers

```
; echo dylen_marker
| echo dylen_marker
$(echo dylen_marker)
`echo dylen_marker`
%0a echo dylen_marker     (URL-encoded newline)
```

Confirm: the marker string appears in the response or a timing change occurs
with `; sleep 5`. Never use destructive commands (`rm`, `shutdown`, etc.).

### Blind command injection

When output is not reflected, use time-based confirmation:

```
; sleep 5
| sleep 5
$(sleep 5)
& ping -c 5 127.0.0.1 &
```

Repeat with a control (no sleep) and require >3s differential.

---

## 4. Server-Side Request Forgery — SSRF (WSTG-INPV-19)

### Root cause

The server performs an HTTP request using a URL or hostname supplied by the
user. The attacker can direct this request to internal services, localhost,
or other hosts.

### When to suspect

Parameters named `url`, `uri`, `href`, `src`, `dest`, `redirect`, `next`,
`feed`, `webhook`, `callback`, `proxy`, `import`, or functionality that
fetches external content (URL preview, PDF from URL, image import, RSS).

### In-scope testing only

- Target **only in-scope addresses**: `http://127.0.0.1`, `http://localhost`,
  or another in-scope internal host.
- **Never** target cloud metadata endpoints (`169.254.169.254`), third-party
  hosts, or internal services you have no authorisation to reach.
- Confirm by observing the server's response or a timing change.

### Common bypasses (test one, not a list)

```
http://127.0.0.1
http://0.0.0.0
http://[::1]
http://127.1
http://2130706433              (decimal IP for 127.0.0.1)
http://0x7f000001              (hex IP)
```

---

## 5. Prototype Pollution (CWE-1321)

### Root cause

A JavaScript function recursively merges user-controlled properties into an
existing object without sanitising keys. When the input contains `__proto__`
or `constructor.prototype` as a key, the merge assigns properties to
`Object.prototype`, affecting all objects in the runtime.

Prototype pollution is often not directly exploitable alone — it requires a
**gadget** (a property that flows from the prototype to a sink like
`innerHTML`, `eval`, `child_process`, or an Express configuration value).

### Client-side prototype pollution

**Sources** (where the attacker's input enters):
- URL query/fragment: `?__proto__[evilProp]=payload` or `#__proto__[evilProp]=payload`
- JSON input: `{"__proto__": {"evilProp": "payload"}}`
- `postMessage` data merged into objects.

**Detection (without a browser):**
- Look for recursive merge functions in JavaScript bundles: `merge()`,
  `extend()`, `assign()`, `deepCopy()`, `$.extend(true, ...)`, Lodash
  `_.merge()`, `_.defaultsDeep()`.
- Check if `__proto__` or `constructor` keys are filtered or stripped.

**Detection (with a browser / static reasoning):**
- Try `?__proto__[testProp]=testVal` and check if `({}).testProp` returns
  `testVal` in the console.
- Look for gadgets: properties like `transport_url`, `sequence`,
  `source_url` that flow into `innerHTML` or script loading.

### Server-side prototype pollution (Node.js/Express)

More difficult to detect because there is no direct reflection. Detection
techniques:

- **Polluted property reflection:** send `{"__proto__":{"testKey":"testVal"}}`
  in a JSON body and check if a subsequent response includes `testKey`.
- **Status code override:** `{"__proto__":{"status":555}}` — if the next
  response returns status 555, Express is reading from the polluted prototype.
- **JSON spaces override:** `{"__proto__":{"json spaces":10}}` — if the JSON
  response indentation changes, Express configuration was polluted.
- **Charset override:** `{"__proto__":{"content-type":"application/json; charset=utf-7"}}`.

### Input filter bypass

If `__proto__` is filtered:
- Use `constructor.prototype` instead: `{"constructor":{"prototype":{"testKey":"testVal"}}}`
- URL-encode: `__%70roto__`
- Different JSON key quoting

### When to suspect

- Node.js/Express backend (identified by `X-Powered-By: Express` or
  `connect.sid` cookie).
- JSON APIs that accept nested objects.
- Frontend JavaScript with deep-merge operations.

### Confirmation discipline

- Client-side: confirmed when `({}).testProp` returns a value you set via
  a polluted key.
- Server-side: confirmed when a behavioural side-effect (status code change,
  JSON formatting change, reflected property) is observable and repeatable.
- Always test with `__proto__` AND `constructor.prototype` — applications
  may filter one but not the other.

---

## 6. HTTP Parameter Pollution — HPP (WSTG-INPV-04)

### Root cause

Different web frameworks handle duplicate parameters differently. When the
same parameter appears multiple times, the backend may use the first, last,
or concatenate them.

| Framework | Behaviour |
|---|---|
| PHP/Apache | Last value |
| ASP.NET | Concatenated with `,` |
| Node.js/Express | Array of values |
| Python/Flask | First value |
| Java/Servlet | First value |

### Testing

Send the same parameter twice with different values and observe which one
the application uses. Then use the precedence difference to bypass WAFs or
inject into different processing stages.

---

## 7. Other injection classes

### XML External Entity — XXE (WSTG-INPV-07)

Test XML-accepting endpoints with a benign external entity reference. Do not
target file:///etc/shadow or remote DTDs outside scope.

### LDAP Injection (WSTG-INPV-06)

Test search fields with `*)(uid=*` and observe whether the filter breaks.

### HTTP Header Injection / CRLF (WSTG-INPV-15)

Inject `%0d%0a` in header-reflected parameters and look for injected headers
in the response.

### Host Header Injection (WSTG-ATHN-09)

Supply a different `Host:` header on password-reset requests and check if the
emailed reset link contains the injected host.

---

## Cross-cutting: WAFs and encoding

WAFs and input filters affect all injection classes. When a primary probe is
blocked:

1. Try **one** encoding variant (URL encoding, double encoding, Unicode).
2. If still blocked, record as `blocked` with the WAF vendor/behaviour.
3. Do not brute-force through WAFs. Note it for the report and move on.

Common encodings:
```
%3C        < (URL-encoded)
%253C      < (double URL-encoded)
&#60;      < (HTML decimal entity)
&#x3C;     < (HTML hex entity)
\u003c     < (Unicode escape)
```

## Anti-patterns

- Sending 50 XSS payloads without knowing the output context.
- Reporting a reflected string as XSS when it is in a `Content-Type: application/json` response.
- Claiming SSTI when `{{7*7}}` appears literally (not evaluated).
- Running a wordlist of SSRF bypass URLs against cloud metadata.
- Treating any 500 error as confirmed injection.
- Ignoring the `Content-Security-Policy` header when assessing XSS impact.
- Chaining prototype pollution to RCE without engagement authorisation.

## Sources

- OWASP WSTG v4.2 — testing sections 4.7 (Input Validation).
- OWASP Injection Prevention Cheat Sheet.
- OWASP Prototype Pollution Prevention Cheat Sheet.
- PortSwigger Web Security Academy — XSS, SSTI, command injection, SSRF,
  NoSQL injection, prototype pollution topics.
- CWE-79 (XSS), CWE-94 (Code Injection), CWE-78 (OS Command Injection),
  CWE-918 (SSRF), CWE-1321 (Prototype Pollution).
- Concrete recipes: [`references/injection-cookbook.md`](references/injection-cookbook.md).
