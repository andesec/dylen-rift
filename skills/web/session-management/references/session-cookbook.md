# Session Management Testing Cookbook

Concrete recipes for every WSTG-SESS test.
Substitute real in-scope values for `<url>`, `<USER_TOKEN>`, and session cookies.

---

## 1. Cookie Attribute Inspection (WSTG-SESS-02)

### Capture Set-Cookie headers on login
```bash
curl -sS -i -X POST --max-time 15 '<url>/api/login' \
  -H 'Content-Type: application/json' \
  -d '{"username":"<USER>","password":"<PASS>"}' | grep -i 'set-cookie'
```

### Analysis
- Check for `HttpOnly`: Missing `HttpOnly` flag -> **Session Token Accessible to XSS (Medium)**.
- Check for `Secure`: Missing `Secure` flag -> **Session Token Transmitted Over Plaintext HTTP (Medium/High)**.
- Check for `SameSite`: Missing or `SameSite=None` -> **Increased CSRF Risk (Low/Medium)**.

---

## 2. Session Fixation (WSTG-SESS-03)

### Step 1: Obtain pre-login session token
```bash
PRE_COOKIE=$(curl -sS -i --max-time 10 '<url>/login' | grep -i 'set-cookie' | head -n 1 | awk '{print $2}')
echo "Pre-login Cookie: $PRE_COOKIE"
```

### Step 2: Authenticate using the pre-login session token
```bash
curl -sS -i -X POST --max-time 15 '<url>/api/login' \
  -H 'Cookie: '$PRE_COOKIE \
  -H 'Content-Type: application/json' \
  -d '{"username":"<USER>","password":"<PASS>"}' | grep -i 'set-cookie'
```

### Analysis
- No new `Set-Cookie` header issued post-login, or the cookie value remains unchanged -> **Session Fixation (High)**.
- New session token issued post-login -> Clean.

---

## 3. Server-Side Session Invalidation / Logout (WSTG-SESS-06)

### Step 1: Perform authenticated request (baseline)
```bash
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/user/profile' \
  -H 'Authorization: Bearer <USER_TOKEN>'
```

### Step 2: Perform logout
```bash
curl -sS -X POST --max-time 15 '<url>/api/logout' \
  -H 'Authorization: Bearer <USER_TOKEN>'
```

### Step 3: Replay original request with the old session token
```bash
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/user/profile' \
  -H 'Authorization: Bearer <USER_TOKEN>'
```

### Analysis
- Replayed request returns `200 OK` with sensitive profile data -> **Client-Only Logout / Missing Server-Side Invalidation (High)**.
- Replayed request returns `401 Unauthorized` / `403 Forbidden` -> Server-side session invalidated (Clean).

---

## 4. Cross-Site Request Forgery — CSRF (WSTG-SESS-05)

### Step 1: Test without Anti-CSRF Token
```bash
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/user/email' \
  -H 'Cookie: session=<SESSION_COOKIE>' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'email=attacker@example.com'
```

### Step 2: Test with invalid/swapped token
```bash
# Invalid token
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/user/email' \
  -H 'Cookie: session=<USER_A_SESSION>' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'email=attacker@example.com&csrf_token=INVALID_TOKEN_123'

# Token from User B
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/user/email' \
  -H 'Cookie: session=<USER_A_SESSION>' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'email=attacker@example.com&csrf_token=<USER_B_CSRF_TOKEN>'
```

### Analysis
- State-changing action succeeds without token or with invalid/swapped token -> **CSRF Vulnerability (High)**.
- Request rejected with `403 Forbidden` or `400 Bad Request` -> Clean.

---

## 5. Session Replay Across Contexts (WSTG-SESS-08)

### Replay session token with modified User-Agent / IP
```bash
curl -sS -w '\n%{http_code}' --max-time 15 '<url>/api/user/profile' \
  -H 'Authorization: Bearer <USER_TOKEN>' \
  -H 'User-Agent: CompletelyDifferentBrowser/1.0'
```

### Analysis
- Request succeeds -> Session is not bound to client fingerprint/UA (Informational/Low unless strict IP binding is mandated).
