---
name: business-logic
description: >-
  Detect and verify business logic flaws, race conditions, state machine bypasses,
  and transaction integrity issues using OWASP WSTG methodology. Covers Time-of-Check
  to Time-of-Use (TOCTOU), double-spend vulnerabilities, negative balance / quantity
  manipulation, coupon and reward points abuse, limit bypasses, and workflow
  step-skipping in application logic.
license: MIT
metadata:
  framework: OWASP-WSTG
  refs:
    - WSTG-BUSL
    - WSTG-BUSL-01
    - WSTG-BUSL-02
    - WSTG-BUSL-03
    - WSTG-BUSL-04
    - WSTG-BUSL-05
    - WSTG-BUSL-06
    - WSTG-BUSL-07
    - WSTG-BUSL-08
    - WSTG-BUSL-09
---

# Business Logic & Race Condition Testing Methodology

## Why it breaks

Business logic flaws occur when an application's workflow or data processing rules can be manipulated by an attacker to execute unintended operations. Unlike technical injection vulnerabilities, business logic bugs exploit **flaws in application design and state management**:
- **Concurrency & Race Conditions (TOCTOU):** The server checks state (e.g., account balance or coupon validity) at Time-of-Check (TOC), but updates or consumes state at Time-of-Use (TOU). Concurrent, parallel requests exploit this gap to perform **double-spending**, duplicate reward redemptions, or bypass inventory checks.
- **Numeric & Quantity Invariants:** Applications fail to validate parameter types or domain limits, allowing negative values (`quantity = -5`), zero values, float precision rounding errors, or integer overflows.
- **Workflow State-Machine Bypass:** Complex multi-step processes (e.g., Checkout: Cart -> Address -> Payment -> Confirmation) rely on client-side state or fail to verify that preceding steps were completed successfully.
- **Limit & Rule Circumvention:** Applications enforce limits (e.g., max 1 coupon per user, max $500 transfer) on specific endpoints, but fail to enforce limits across alternative channels, batch actions, or distinct user operations.

## Safety & Boundaries

- **Non-Destructive Testing:** Avoid creating unrecoverable financial transactions or destroying shared inventory records.
- **Controlled Concurrency Probes:** Bound parallel race condition requests to 5-10 requests per burst. Do not perform high-volume Denial of Service load generation.
- **Test Accounts Only:** Perform all transaction, coupon, and balance testing using designated test accounts with test funds/credits.

---

## Core Testing Methodology

### 1. Concurrency & Race Conditions (TOCTOU & Double Spend)

Race conditions occur when asynchronous requests overlap in processing on the server before database transactions lock or finalize.

#### High-Yield Race Condition Vectors
- **Coupon / Promo Code Reuse:** Redeeming a single-use promo code simultaneously across parallel threads.
- **Double Spend / Fund Transfer:** Transferring or withdrawing an account balance concurrently to move more funds than available.
- **Inventory / Reservation Hoarding:** Reserving limited inventory items simultaneously before stock is decremented.
- **Password Reset Token Consumption:** Replaying a single-use password reset link in parallel threads.

#### Probing Method
1. Prepare a valid, state-changing HTTP request (e.g., `POST /api/cart/checkout` or `POST /api/coupons/apply`).
2. Send 5-10 identical HTTP requests simultaneously (using HTTP/2 single-packet attack techniques or concurrent connection pools).
3. Inspect responses for multiple `200 OK` or `201 Created` statuses indicating that the action executed multiple times.
4. Verify the database state: Was a single-use code redeemed multiple times? Was a balance deducted beyond zero?

---

### 2. Numeric & Quantity Manipulation

Validate that numerical inputs conform strictly to expected domain constraints (positive integers, bounds, precision).

#### Test Vectors
- **Negative Quantities:** Submit `quantity: -1` in cart endpoints or order updates. If accepted, the total price may become negative or credit the user's account.
- **Zero Quantities / Free Purchases:** Submit `quantity: 0` or `price: 0` to check if authorization/checkout succeeds without payment.
- **Large Numeric Values & Overflows:** Submit `quantity: 9999999999999` to trigger integer overflow or truncation errors.
- **Float Precision Abuse:** Submit fractional values (`quantity: 0.0001` or `price: 0.001`) where the UI rounds to `$0.00` while granting full item access.

---

### 3. Workflow & State-Machine Bypass (WSTG-BUSL-02)

Applications enforcing multi-step workflows must enforce strict state transitions on the server.

#### Methodology
1. **Map Complete Workflow:** Trace all steps (Step 1 -> Step 2 -> Step 3 -> Confirmation).
2. **Step Skipping:** Attempt to jump directly from Step 1 to Step 3 or Confirmation (`POST /checkout/confirm`) without executing Step 2 (Payment).
3. **Parameter Re-submission:** Submit Step 1 data while on Step 3 (e.g., changing items or prices after payment authorization).
4. **Out-of-Order Execution:** Execute Step 3 before Step 1 to evaluate if the application initializes unpopulated or null objects.

---

### 4. Limit & Policy Circumvention (WSTG-BUSL-05)

Verify that business limits are enforced server-side across all interfaces:
- **Rate & Action Caps:** Test if user-level daily download/transfer/comment caps can be bypassed by switching API versions, changing user agents, or appending parameters.
- **Discount & Referral Abuse:** Self-referral by creating multiple accounts using alias emails (`user+1@example.com`, `user+2@example.com`).

---

## References

- `references/logic-cookbook.md` — Concrete recipes for race conditions, negative balance, and workflow bypasses.
- OWASP Business Logic Security Cheat Sheet.
- OWASP WSTG v4.2 — Business Logic Testing (WSTG-BUSL-01 to WSTG-BUSL-09).
- PortSwigger Web Security Academy — Race Conditions and Business Logic Vulnerabilities.
