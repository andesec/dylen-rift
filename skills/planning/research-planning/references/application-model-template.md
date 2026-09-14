# Application Model & Topography Template

The comprehensive reconnaissance deliverable. Record verified technical facts, classify working hypotheses, map infrastructure topography, and list unverified areas explicitly. The testing plan is derived directly from this model.

## 1. Engagement & Target Summary

- Operator / Organization:
- Primary In-Scope Target(s):
- Scope Exclusions:
- Rate Limits / Constraints:

## 2. Infrastructure Topography & Network Map

$$\text{Edge / CDN / WAF} \longrightarrow \text{Reverse Proxy / Gateway} \longrightarrow \text{Application Framework} \longrightarrow \text{Backend APIs / DB / BaaS}$$

| Layer | Component / Technology | Direct Network Exposure | Observed Evidence |
|---|---|---|---|
| **Edge / CDN** | e.g. Cloudflare / CloudFront / Vercel Edge | Public DNS | CNAME, `Server`, `CF-Ray`, `Via` |
| **Network & Ports** | e.g. Open ports 80, 443, 8080 | TCP / IP | `nmap` service banner scan |
| **Reverse Proxy / Gateway** | e.g. nginx / Envoy / AWS ALB | Internal / Edge | Header signatures, path normalisation |
| **App Runtime / Monolith** | e.g. SvelteKit (Node/Vercel) / Django / Rails | App Handler | Cookie names, bundle structure, error templates |
| **Backend BaaS / Database** | e.g. Firebase Firestore / Supabase / PostgreSQL | Direct Client or Backend API | CSP connect-src, error payloads, API host |

## 3. Discovered Routes & Attack Surface

| Method | Path / Endpoint | Source / Discovery | Fallback Diffing Status | Auth Required | Parameters / Inputs |
|---|---|---|---|---|---|
| GET | `/` | Landing Page | Verified Real | No | query params |
| GET | `/robots.txt` | Metafile | Verified Real | No | Disallows: `/admin`, `/api` |
| GET | `/api/v1/user/{id}` | JS Bundle Chunk | Verified Real (API) | Bearer Token | `id` (path) |
| GET | `/dashboard` | SPA Client Route | 200 Fallback (`200.html`) | Client-side Guard | Local state |

## 4. Authentication, Identity & Trust Boundaries

- **Authentication Mechanism**: Session cookies (`HttpOnly`/`Secure`), JWT bearer tokens, or direct BaaS SDK (Firebase Auth, Supabase).
- **Session / Token Storage**: Verified storage location (e.g. cookie vs client memory/storage).
- **Primary Authorization Boundary**:
  - Origin API Gateway / Server Handlers
  - Client-to-Database Security Rules (e.g. Firestore Security Rules)
  - Role-Based Access Control (RBAC) claims

## 5. Epistemic Classification

### Observed Facts (Verified with Raw Data)
- Confirmed technologies, response status codes, verified routes, and headers.

### Working Hypotheses (To Be Tested)
- Potential BOLA/IDOR vectors on numeric/UUID object identifiers.
- Potential backend database security rule bypasses.
- Business logic or rate/cost abuse hypotheses.

### Unverified Areas & Exclusions
- Surfaces requiring elevated credentials not yet provided.
- Out-of-scope third-party origins or integrations.

## 6. Strategic Testing Priorities (Hand-Off)

Targeted testing focus areas grounded in the discovered topography:
- **Multi-User Isolation & BOLA/IDOR**: Cross-account object modification on discovered API routes.
- **BaaS & Database Authorization**: Direct client-to-database rule validation.
- **Business Logic & AI Interface Testing**: Input validation, cost abuse, prompt boundaries.

