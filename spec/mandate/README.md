# Spending mandate (`dev.ar2p.spending_mandate`)

A **spending mandate** is a rule set the buyer creates on the platform's web page, outside the chat: caps per
purchase and per calendar day, ISO week and month, a merchant allowlist, and a phone verified with a 0.01 MXN CoDi
push. It limits which purchase requests an agent may send. It never authorizes money movement: the payer's bank
approval still does.

| File | What it is |
|------|------------|
| [`schema.json`](schema.json) | The mandate document the platform stores and signs (compact JWS, ES256, over JCS(document)) |
| [`purchase_authorization.json`](purchase_authorization.json) | Claims of the per-checkout JWS the platform sends at `complete_checkout` |
| [`extension.json`](extension.json) | Checkout extension `dev.ar2p.spending_mandate`: adds `{"dev.ar2p.spending_mandate": {"authorization": "<JWS>"}}` to the `complete_checkout` request |
| [`examples/`](examples/) | A mandate and a set of purchase authorization claims (placeholders only) |

## Business verification of the purchase authorization

1. Signature is valid against the platform JWKS (`keys[]` of the platform profile named in the `UCP-Agent` header).
2. `aud` equals its handler id.
3. `checkout` equals this checkout's binding (`{"type": "dev.ucp.shopping.checkout", "id": ...}`).
4. `amount` equals the checkout total, and `currency` is MXN.
5. `exp` is in the future and `exp - iat` ≤ 600.
6. `jti` hasn't been seen before (store it with a TTL).
7. `phone_binding` equals `"sha256:" + hex(SHA-256(sub + ":" + phone10))` for the instrument phone.
8. `amount` ≤ `mandate_limits.per_purchase`.

Period caps are enforced by the platform only, because the business can't see the buyer's other purchases.

## Platform evaluation

Before every `complete_checkout` the platform runs `evaluate(mandate, ledger, request, now)`. The check order and
reason codes are pinned by the shared vectors in [`../test-vectors/mandate_eval.json`](../test-vectors/mandate_eval.json).
