# Business Logic & Race Condition Testing Cookbook

Concrete recipes for TOCTOU, race conditions, double spending, negative balance, and workflow step-skipping.
Substitute real in-scope values for `<url>` and `<TOKEN>`.

---

## 1. Concurrency & Race Condition Probe (TOCTOU / Double Spend)

### Concurrent Request Execution (Parallel Curl)
Send 5 parallel requests in background jobs to test single-use gift card or coupon redemption:

```bash
# Coupon redemption race condition probe
for i in {1..5}; do
  curl -sS -w '\nResponse '$i': %{http_code}' --max-time 10 -X POST '<url>/api/coupons/apply' \
    -H 'Authorization: Bearer <TOKEN>' \
    -H 'Content-Type: application/json' \
    -d '{"coupon_code":"SINGLE_USE_50OFF"}' &
done
wait
```

### Analysis
- Multiple responses return `200 OK` or `201 Created` with success message -> **Race Condition / Double Spend Vulnerability (High/Critical)**.
- First request returns `200 OK` and remaining return `400 Bad Request` ("Coupon already used") -> Server enforces atomic transaction locking (Clean).

---

## 2. Negative Quantity & Balance Manipulation

### Negative Item Quantity Probe
```bash
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/cart/items' \
  -H 'Authorization: Bearer <TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{"item_id": "item-101", "quantity": -5}'
```

### Analysis
- `200 OK` and total cart price decreases or becomes negative -> **Negative Quantity Flaw (High)**.
- `400 Bad Request` ("Quantity must be positive") -> Enforced (Clean).

---

## 3. Workflow Step-Skipping Probe

### Attempt Direct Finalization Without Payment
```bash
# Baseline: Step 1 (Add to cart)
curl -sS -X POST --max-time 15 '<url>/api/checkout/start' \
  -H 'Authorization: Bearer <TOKEN>'

# Skip Step 2 (Payment) -> Attempt Step 3 directly
curl -sS -X POST -w '\n%{http_code}' --max-time 15 '<url>/api/checkout/confirm' \
  -H 'Authorization: Bearer <TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{"order_id": "ORD-5551"}'
```

### Analysis
- `200 OK` with order confirmation status `completed` without payment verification -> **Workflow Bypass (Critical)**.
- `400 Bad Request` / `402 Payment Required` -> State machine enforced (Clean).
