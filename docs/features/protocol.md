# Protocol: the `dev.ar2p.codi_push` handler and the spending mandate

| | |
|---|---|
| **Status** | Shipped (2026-12-01); planned items: [Roadmap](../../README.md#roadmap) |
| **Code** | `spec/handlers/codi_push/`, `spec/mandate/`, `spec/test-vectors/`, `spec/vendor/ucp/2026-08-25/`, `spec/tests/test_schemas.py`; Python: `packages/py/ar2p/src/ar2p/mandate/` |
| **Related** | ADRs [001](../adr/001-python-lambda-cdk.md), [003](../adr/003-names-and-namespace.md), [004](../adr/004-allowlist-grows-only-by-bank-approval.md); stories US-04, US-05, US-06, US-12, US-13, US-14; [mandate.md](mandate.md); open questions Q-UCP-EXT, Q-SPEC-VERSION-PATH, Q-AJV-STRICT, Q-S21-NEGOTIATION |

Behavior is specified in §0–§5 below.

This is the open, vendor-neutral part of the project, published in the `ar2p` repo under Apache-2.0. It follows
**UCP version `2026-08-25`** (the latest GitHub release `v2026-08-25`, checked Nov 30, 2026) and the UCP *Payment Handler
Specification Guide*: <https://ucp.dev/2026-08-25/specification/payment/guide/>. Every UCP field below comes from that
version's schemas (`payment_handler.json`, `common/types/payment_instrument.json`, `common/types/payment_credential.json`,
`common/types/actions.json`, `common/types/binding.json`, `shopping/checkout.json`; vendored in `spec/vendor/ucp/2026-08-25/`, spike S08). Anything we add is namespaced under `dev.ar2p` and marked **(ours)**.

## 0. Namespace

UCP requires a reverse-DNS name, and the schema host must match it: a host whose reversed labels equal, or are a
label-aligned prefix of, the name.

The namespace is `dev.ar2p` (mirrors UCP's `dev.ucp.*`): the handler is `dev.ar2p.codi_push`, and schemas are served
from `https://ar2p.dev/…` (GitHub Pages custom domain). Fallback, only if the domain isn't available before the
schemas are published: `io.github.<github-user>`, with schemas at `https://<github-user>.github.io/ar2p/…`. UCP warns
that a public-suffix host like `github.io` also passes the authority check for co-tenants, so the fallback is weaker.
Once the schemas are public, the namespace never changes ([ADR 003](../adr/003-names-and-namespace.md)).

| Name | Kind | Purpose |
|------|------|---------|
| `dev.ar2p.codi_push` | Payment handler | Pay a UCP checkout with a CoDi push request approved in the payer's bank app |
| `dev.ar2p.codi_approval` | Checkout extension (ours) | Declares the Action type `dev.ar2p.codi_approval.await_bank_approval` |
| `dev.ar2p.spending_mandate` | Checkout extension (ours) | Carries a platform-signed purchase authorization derived from the user's spending mandate |

Version string for all of them: `2026-12-01`.

## 1. Handler spec: `dev.ar2p.codi_push`

These sections follow the UCP handler template (Participants, Prerequisites, Handler Declaration, Instrument
Acquisition, Payment Actions, Processing, Error Handling, Security).

### 1.1 Participants

| Participant | Role |
|-------------|------|
| **Business** (merchant; schema fields may say `merchant_*`) | Advertises the handler. Sends the CoDi payment request through **its own** CoDi-enabled PSP account, with the reference implementation using the Pey API. Observes payment completion and completes the order. |
| **Platform** (agent or app acting for the buyer) | Discovers the handler, collects the buyer's CoDi phone (an instrument), submits it at `complete_checkout`, shows the "approve in your bank app" Action to the buyer, and observes completion with Get Checkout. |
| **Payer's bank** (out of band) | Shows the CoDi request. **The buyer's approval here is the authoritative consent.** No credential the platform holds can move money on its own. |

### 1.2 Prerequisites

- **Business:**
  - A CoDi receiving account in its own name, with a PSP integration. Reference: a Pey account with an active
    `codi` payment account and an API key.
  - A webhook endpoint for the PSP's "payment received" event.
  - Prerequisites output:
    - identity (`PaymentIdentity`): the business's handler instance id
    - `beneficiary_name`: the name the bank shows
- **Platform:** none to use the handler. To use `dev.ar2p.spending_mandate`, it needs an ES256 signing key published in
  its UCP platform profile `keys[]`.

### 1.3 Handler declaration

In the business profile (`/.well-known/ucp` or equivalent) under `ucp.payment_handlers`:

```json
{
  "ucp": {
    "version": "2026-08-25",
    "payment_handlers": {
      "dev.ar2p.codi_push": [
        {
          "id": "codi_push_tienda_demo",
          "version": "2026-12-01",
          "spec": "https://ar2p.dev/handlers/codi_push/",
          "schema": "https://ar2p.dev/handlers/codi_push/schema.json",
          "available_instruments": [ { "type": "codi_phone" } ],
          "config": {
            "environment": "production",
            "currency": "MXN",
            "beneficiary_name": "Tienda Demo",
            "request_expiration_seconds": 600,
            "max_amount": 100000000,
            "supports_qr": true
          }
        }
      ]
    }
  }
}
```

**Business config** (`types/business_config.json`, ours):

| Field | Type | Req | Notes |
|-------|------|-----|-------|
| `environment` | `"production"` \| `"sandbox"` | yes | The checklist requires an environment. Pey has production only today. |
| `currency` | `"MXN"` | yes | CoDi is MXN only. |
| `beneficiary_name` | string ≤ 60 | yes | Must match what the bank shows, so the payer isn't misled. |
| `request_expiration_seconds` | integer ≥ 360 | yes | Pey's minimum is 360. |
| `max_amount` | integer (minor units) | no | Default 100000000 (= $1,000,000.00, the Pey `/codi/pn` max). |
| `supports_qr` | boolean | no | The business can also return a CoDi QR payload in the Action. |

**Response config** (`types/response_config.json`, in checkout responses; authoritative): the business config plus
`checkout_binding` = `{ "type": "dev.ucp.shopping.checkout", "id": "<checkout id>" }` (UCP `common/types/binding.json`: `type` is the capability name; S08).

**Platform config** (`types/platform_config.json`): `{ "supports_actions": ["dev.ar2p.codi_approval.await_bank_approval"] }`.

### 1.4 Instrument and credential

**Instrument** `types/codi_phone_instrument.json`. It extends UCP `payment_instrument.json`, where the base requires
`id`, `handler_id` and `type`.

```json
{
  "id": "pi_01JXYZ...",
  "handler_id": "codi_push_tienda_demo",
  "type": "codi_phone",
  "credential": { "type": "codi_phone", "phone_number": "55XXXXXXXX" },
  "display": { "phone_last4": "XX78", "label": "CoDi •••• XX78" }
}
```

**Credential** `types/codi_phone_credential.json`. It extends `payment_credential.json`, which has only a `type`
discriminator:

| Field | Type | Req | Notes |
|-------|------|-----|-------|
| `type` | const `"codi_phone"` | yes | |
| `phone_number` | string `^[0-9]{10}$` | yes | The 10-digit national number registered for CoDi in the payer's bank app. |

This credential **isn't a token and can't move money**. It only says where to send a request, so the guide's
token-expiry rule doesn't apply. It is still **personal data**: send it over TLS only, never log it unmasked, and have
the business store it only as long as it needs to.

`constraint_target`: `{ "phone_prefix": string }` is reserved and not used yet.

### 1.5 Instrument acquisition (platform)

1. Get the buyer's CoDi phone. **Reference platform:** it comes from the buyer's verified spending mandate (§3.4),
   never from free text the model wrote.
2. Build the instrument with `handler_id` set to the business's handler `id` from the **response** config.
3. Bind it: put `checkout_binding.id` into the purchase authorization (§3.5). A plain-phone platform without a mandate
   MAY skip the binding, and the business then relies on bank approval alone.
4. Submit with `complete_checkout`: `payment.instruments` = `[instrument]`. Exactly one instrument is allowed unless
   split payments are negotiated.

### 1.6 Payment Action: `dev.ar2p.codi_approval.await_bank_approval` (ours)

Emitted by the business in the checkout `actions` map once the CoDi request has been sent. The checkout `status` is
`complete_in_progress`, and the response **MUST NOT** contain `order`.

```json
"actions": {
  "dev.ar2p.codi_approval.await_bank_approval": [
    {
      "id": "act_01JXYZ...",
      "config": {
        "codi_reference": "12345678901234567890",
        "amount": 64900,
        "currency": "MXN",
        "beneficiary_name": "Tienda Demo",
        "phone_last4": "XX78",
        "requested_at": "2026-12-06T18:01:02-06:00",
        "expires_at": "2026-12-06T18:11:02-06:00",
        "qr_payload": null,
        "instructions_es": "Abre tu app bancaria y autoriza la solicitud de pago CoDi de Tienda Demo por $649.00."
      }
    }
  ]
}
```

**Contract** (as the guide requires for handler-specific Actions):

- **Gated effect.** The order isn't created or paid until the payer approves in their bank.
- **Platform processing.** Show `instructions_es` with a countdown to `expires_at`, then poll Get Checkout every 2–3 s
  while the user is watching, and every 30 s otherwise. It **MUST NOT** call `complete_checkout` while the status is
  `complete_in_progress`.
- **Business observation.** The business sees completion through the PSP webhook (Pey `codi.pn.payment_received`) or
  by polling the PSP (`GET /transaction/{id}`).
- **Completion.** The Action is removed, the status becomes `completed`, and `order` is present.
- **Expiry or abandonment.** After `expires_at` with no payment, the business returns `status: incomplete` with a
  recoverable message `codi_request_expired`. The platform MAY call `complete_checkout` again, which is a new
  occurrence and sends a new request, after it re-checks the mandate.
- **Retry safety.** Re-processing the same Action occurrence is safe; it's read-only for the platform.
- **Late payment.** If money arrives after expiry and the checkout isn't paid by another request, the business MUST
  still complete the order. If the checkout was already paid, the business MUST flag it for a manual refund.
- **Without negotiation (open trust level).** A business MAY let a platform that didn't negotiate
  `dev.ar2p.codi_approval` (with or without a `UCP-Agent` profile or a mandate) complete with the `codi_phone`
  instrument alone; the bank approval is the consent. It still returns the Action (a platform that ignores it polls
  Get Checkout until `completed`) and SHOULD add an `info` entry in `messages[]` telling the buyer to approve in
  their bank app. It MUST apply a per-order amount cap and per-phone rate limits, and MUST NOT let a claimed profile
  raise the trust level. A business without this level SHOULD NOT advertise the handler to such a platform.
- **Trust.** The Action carries no secrets. `qr_payload`, when present, is a CoDi QR string the platform may render as
  a QR for desktop users.

### 1.7 Processing (business)

`PROCESSING(identity, checkout_instrument, binding, transaction_context)`:

1. Validate the instrument against the schema, and check that `handler_id` matches this checkout's handler.
2. If `dev.ar2p.spending_mandate` is active, verify the purchase authorization (§3.5). On failure, return a
   `payment_failed` error with the reason in `content`.
3. Check that the amount is within `max_amount` and the currency is MXN.
4. Rate-limit per phone (business policy; reference: 3 requests per 10 min). On a hit, return `rate_limited`.
5. Send the CoDi request. Reference, Pey: `POST /codi/pn` with `amount`, `phoneNumber`, `concept`, `numRef`,
   `expiration` = `request_expiration_seconds`, and `metadata.chargeId`.
6. Return `complete_in_progress` with the Action.
7. On payment: verify the amount, create or complete the order, and return `completed`.

### 1.8 Error mapping (to UCP standard errors)

| Situation | UCP message | `severity` | Platform UX |
|-----------|-------------|------------|-------------|
| PSP rejected request (Pey 400 `INVALID_PARAMETER` / `INVALID_AMOUNT`) | `payment_failed` | `recoverable` | "No pudimos enviar la solicitud CoDi; revisa tu número." |
| Business CoDi account not active (Pey 400 `INVALID_STATE`) | `payment_failed` | `unrecoverable` | "Esta tienda no puede cobrar con CoDi ahora." |
| PSP rate limit or outage (429/503/500) | `payment_failed` | `recoverable` | "Intenta de nuevo en un minuto." |
| Request expired, no payment | `codi_request_expired` (ours) | `recoverable` | "La solicitud venció. ¿Reenvío?" |
| Business rate limit hit (per phone, shop or checkout) | `rate_limited` (ours) | `recoverable` | "Demasiadas solicitudes CoDi; intenta más tarde." |
| Purchase authorization invalid or over the limit | `payment_failed` + `content` reason code from §3.6 | `recoverable` | Shows the reason and the mandate edit link |
| Amount mismatch on the payment event | none to the platform; the business flags it internally | — | — |

Severity values come from `message_error.json` (UCP 2026-08-25): `recoverable`, `requires_buyer_input`,
`requires_buyer_review` and `unrecoverable`. A message error requires `type`, `code`, `content` and `severity`.

### 1.9 Security

- Bank approval is the final consent, and the platform can't skip it.
- Bind the business's response config to the checkout id, so a purchase authorization can't be replayed on another
  checkout.
- The business must verify PSP webhooks (Standard Webhooks for Pey) and dedupe them.
- `beneficiary_name` must truthfully name who charges.
- Each business uses its own PSP credentials. The handler never routes money for a third party.

## 2. JSON Schema files to publish (`ar2p/spec/handlers/codi_push/`)

```
schema.json                     # handler schema: $defs for instrument, platform/business/response schemas
types/business_config.json
types/platform_config.json
types/response_config.json
types/codi_phone_instrument.json
types/codi_phone_credential.json
actions/await_bank_approval.json   # Action config shape
extensions/codi_approval.json      # checkout extension declaring the Action type
index.md                           # the handler spec (sections 1.1–1.9), human-readable
```

`schema.json` follows the guide's example: top-level `$schema`, `$id`, `title`, `name` (= `dev.ar2p.codi_push`), `version`,
and `$defs` containing `dev.ar2p.codi_push` with `payment_instrument`, `platform_schema`, `business_schema` and
`response_schema`. Each schema is an `allOf` of `https://ucp.dev/2026-08-25/schemas/payment_handler.json#/$defs/<variant>`
plus our `config` ref. **Validate every file** with a JSON Schema 2020-12 validator (`ajv --spec=draft2020` and Python
`jsonschema`) in CI, against the real UCP base schemas fetched by version.

## 3. Spending mandate: `dev.ar2p.spending_mandate`

### 3.1 Concept

A **spending mandate** is a rule set the user creates on the platform's web page, outside the chat. It limits which
purchase requests an agent may send for them. It is inspired by AP2's intent mandates but intentionally simpler: a
signed JSON document, not an SD-JWT VDC. **It doesn't authorize money movement.** The bank-app approval still does.
That gives two independent consent layers:

1. **Mandate**: "this agent may *ask* for ≤ $1,000 per purchase, ≤ $3,000 a month, only at these stores, until Feb 28."
2. **Bank approval**: "yes, pay this $649 to Tienda Demo now."

The agent can't widen the mandate. Changes happen only on the mandate web page, which requires the mandate code (P0)
or OAuth (P2). P2 adds a passkey signature. Any change that widens it (a higher or removed cap, a later expiry, a store
added to `merchants.allow`) additionally requires the user to approve a $0.01 CoDi push in their bank app, because
the agent holds the mandate code ([ADR 004](../adr/004-allowlist-grows-only-by-bank-approval.md),
[ADR 007](../adr/007-widening-a-mandate-needs-bank-approval.md), [mandate.md](mandate.md) §4–§5). The code alone may
only narrow or revoke. The schema is unchanged by these rules.

### 3.2 Mandate document (`mandate/schema.json`)

```json
{
  "type": "spending_mandate",
  "version": "2026-12-01",
  "id": "mdt_01JXYZ...",
  "issuer": "https://{PLATFORM_HOST}",
  "created_at": "2026-12-06T17:00:00-06:00",
  "expires_at": "2027-02-28T23:59:59-06:00",
  "status": "active",
  "payer": {
    "phone_binding": "sha256:3b1f…",
    "phone_last4": "XX78",
    "verified_at": "2026-12-06T17:02:11-06:00",
    "verification": "codi_push_0_01"
  },
  "currency": "MXN",
  "limits": {
    "per_purchase": 100000,
    "per_day": 150000,
    "per_week": null,
    "per_month": 300000
  },
  "merchants": {
    "mode": "allowlist",
    "allow": [
      { "id": "codi_push_tienda_demo", "name": "Tienda Demo", "profile": "https://{APP_HOST}/s/{shopKey}/ucp/profile" }
    ]
  },
  "handlers": ["dev.ar2p.codi_push"],
  "require_bank_approval": true,
  "timezone": "America/Mexico_City"
}
```

Field rules:

- All amounts are integer minor units (centavos), as in UCP. `null` means no limit for that period, but `per_purchase`
  is required.
- `phone_binding` = `"sha256:" + hex(SHA-256(mandate.id + ":" + phone10))`. A business can check that the instrument
  phone matches the mandate without the mandate exposing the phone.
- `require_bank_approval` is a constant `true` in this version. A mandate never permits "pay without approval".
- Periods are calendar periods in `timezone`: the day runs 00:00–24:00, the week starts Monday (ISO), and the month
  is calendar.
- `status` is one of `pending_verification`, `active`, `revoked` or `expired`.

### 3.3 Signing

- The platform stores the canonical document and a **compact JWS** (ES256): `JCS(document)` (RFC 8785, the same
  canonicalization UCP uses for AP2) signed with the platform key.
- The public key is in the platform's UCP profile `keys[]` (JWK with a `kid`).
- P2: also store a WebAuthn assertion over the same canonical bytes, so the user signs the mandate with a passkey.

### 3.4 Phone verification

On creation, the platform sends a **$0.01 CoDi push** to the entered phone from the platform's own Pey key, with
concept "Verificacion AR2P" and `numRef` from a counter. The mandate becomes `active` only when it's paid
(confirmed by webhook or `GET /transaction/{id}`). This proves the user controls the CoDi phone, and it uses CoDi itself
as the identity proof.

UI copy must say: "Se te cobrará $0.01 para verificar tu número. Este cobro no se reembolsa."

### 3.5 Purchase authorization (sent at `complete_checkout`, per checkout)

The extension adds this object to the `complete_checkout` request body (ours; confirm the extension field-naming
convention in UCP `schema-authoring.md` before publishing, Q-UCP-EXT):

```json
"dev.ar2p.spending_mandate": {
  "authorization": "<compact JWS ES256>"
}
```

JWS payload:

```json
{
  "iss": "https://{PLATFORM_HOST}",
  "aud": "codi_push_tienda_demo",
  "sub": "mdt_01JXYZ...",
  "jti": "pa_01JXYZ...",
  "iat": 1796600000,
  "exp": 1796600600,
  "checkout": { "type": "dev.ucp.shopping.checkout", "id": "chk_01JXYZ..." },
  "amount": 64900,
  "currency": "MXN",
  "phone_binding": "sha256:3b1f…",
  "mandate_limits": { "per_purchase": 100000 },
  "mandate_expires_at": "2027-02-28T23:59:59-06:00"
}
```

**Business verification** (what a merchant can check on its own):

1. Signature is valid against the platform JWKS, fetched from the platform profile URL in the `UCP-Agent` header or
   pre-registered.
2. `aud` equals its handler id.
3. `checkout.id` equals this checkout.
4. `amount` equals the checkout total.
5. `currency` is MXN.
6. `exp` is in the future, and `exp − iat` ≤ 600.
7. `jti` hasn't been seen before (store it with a TTL).
8. `phone_binding` matches the instrument phone.
9. `amount` ≤ `mandate_limits.per_purchase`.

**Period caps are enforced by the platform only**, because the merchant can't see the user's other purchases. That's
explicit in the spec.

### 3.6 Evaluation algorithm (platform, before every `complete_checkout`)

Checks run in order, and the first failure returns its reason code:

| # | Check | Reason code |
|---|-------|-------------|
| 1 | Mandate exists and the code matches (constant-time hash compare) | `MANDATE_NOT_FOUND` |
| 2 | `status == active` | `MANDATE_NOT_ACTIVE` |
| 3 | `now < expires_at` | `MANDATE_EXPIRED` |
| 4 | Checkout currency == mandate currency | `CURRENCY_MISMATCH` |
| 5 | Business handler id is in `merchants.allow[].id` | `MERCHANT_NOT_ALLOWED` |
| 6 | Handler name is in `handlers` | `HANDLER_NOT_ALLOWED` |
| 7 | `amount ≤ per_purchase` | `OVER_PER_PURCHASE` |
| 8 | `reserved + confirmed (today) + amount ≤ per_day` | `OVER_PER_DAY` |
| 9 | Same for the ISO week | `OVER_PER_WEEK` |
| 10 | Same for the calendar month | `OVER_PER_MONTH` |
| 11 | ≤ 3 purchase requests in the last 10 min for this mandate | `RATE_LIMITED` |
| — | Otherwise reserve the amount (conditional write) | `ALLOW` |

The engine is a **pure function** `evaluate(mandate, ledger_entries, request, now) -> Decision(allow, reason,
remaining)`. Both Python and TS implement it, and both pass the same vectors.

### 3.7 Shared test vectors (`spec/test-vectors/mandate_eval.json`)

```json
[
  {
    "name": "allow_under_all_caps",
    "now": "2026-12-06T18:00:00-06:00",
    "mandate": { "...": "as §3.2 with per_purchase 100000, per_day 150000, per_month 300000" },
    "ledger": [ { "ts": "2026-12-06T10:00:00-06:00", "amount": 40000, "state": "CONFIRMED" } ],
    "request": { "merchant": "codi_push_tienda_demo", "handler": "dev.ar2p.codi_push", "amount": 64900, "currency": "MXN" },
    "expect": { "decision": "ALLOW", "reason": "ALLOW" }
  },
  { "name": "over_per_purchase", "...": "amount 150000", "expect": { "decision": "DENY", "reason": "OVER_PER_PURCHASE" } },
  { "name": "over_day_counts_reserved", "...": "ledger has RESERVED 100000 today", "expect": { "decision": "DENY", "reason": "OVER_PER_DAY" } },
  { "name": "released_not_counted", "...": "", "expect": { "decision": "ALLOW" } },
  { "name": "day_boundary_mexico_city", "...": "ledger at 23:59 -06:00 previous day", "expect": { "decision": "ALLOW" } },
  { "name": "merchant_not_allowed", "...": "", "expect": { "decision": "DENY", "reason": "MERCHANT_NOT_ALLOWED" } },
  { "name": "expired", "...": "", "expect": { "decision": "DENY", "reason": "MANDATE_EXPIRED" } },
  { "name": "revoked", "...": "", "expect": { "decision": "DENY", "reason": "MANDATE_NOT_ACTIVE" } },
  { "name": "currency_usd", "...": "", "expect": { "decision": "DENY", "reason": "CURRENCY_MISMATCH" } },
  { "name": "rate_limited", "...": "3 requests in last 10 min", "expect": { "decision": "DENY", "reason": "RATE_LIMITED" } }
]
```

The full set (≥ 20 vectors, including ISO-week edges and month-end) is in `spec/test-vectors/mandate_eval.json`
(PR #1); `packages/py/ar2p/tests/test_mandate_vectors.py` runs every one (PR #6).

## 4. Relationship to other standards (for the README and the pitch)

- **UCP**: we use the official handler framework and base schemas without modification. Shopify advertises its own
  handlers on Shopify-hosted UCP checkouts, so on Shopify our handler lives on a Shopify app's per-shop business
  endpoint, not on Shopify's own UCP endpoint.
- **AP2** (via UCP `dev.ucp.common.payment.ap2_mandate`): this is a lighter mandate, a JWS rather than SD-JWT+kb. A
  future version can issue the purchase authorization as an AP2 checkout mandate. Note it as future work and don't
  implement it.
- **MCP**: the platform side is an MCP server, so any MCP client can use the handler ([mcp-server.md](mcp-server.md)).

## 5. TS SDK surface (`@ar2p/sdk`, not built yet: [Roadmap](../../README.md#roadmap))

```ts
export type CodiPhoneInstrument = { id: string; handler_id: string; type: "codi_phone";
  credential: { type: "codi_phone"; phone_number: string }; display?: {...} };
export function validate<T>(schemaId: SchemaId, value: unknown): asserts value is T;      // ajv 2020-12
export function evaluateMandate(m: SpendingMandate, ledger: LedgerEntry[], req: PurchaseRequest, now: Date): Decision;
export function phoneBinding(mandateId: string, phone10: string): string;                 // "sha256:…"
export function verifyPurchaseAuthorization(jws: string, jwks: JWKS, expect: {...}): Claims;   // jose
export class UcpCodiClient {                         // platform-side helper for any UCP business with codi_push
  constructor(opts: { businessEndpoint: string; agentProfileUrl: string; fetch?: typeof fetch });
  searchCatalog(q: string): Promise<...>; createCheckout(...): Promise<Checkout>;
  completeWithCodi(checkoutId: string, instrument: CodiPhoneInstrument, authorization?: string): Promise<Checkout>;
  waitForCompletion(checkoutId: string, opts?: { intervalMs?: number; signal?: AbortSignal }): Promise<Checkout>;
}
```

Python (`ar2p` package) mirrors this: `ar2p.handler`, `ar2p.mandate.evaluate`, `ar2p.mandate.phone_binding`,
`ar2p.jws`, and `ar2p.ucp.UcpCodiClient`.

## Edge cases

- A business that doesn't implement `dev.ar2p.spending_mandate` relies on bank approval alone (§1.5 step 3).
- Period caps can't be checked by a merchant; only the platform enforces them (§3.5).
- Late payment after expiry completes the order unless the checkout was already paid, which is flagged for a manual
  refund (§1.6).

## Tests

- `spec/tests/test_schemas.py` (PR #1): every schema and example validates against the vendored UCP 2026-08-25 base
  schemas (JSON Schema 2020-12).
- `spec/test-vectors/mandate_eval.json` (PR #1) run by `test_mandate_vectors.py` (PR #6). The TS SDK must pass the same
  vectors.
