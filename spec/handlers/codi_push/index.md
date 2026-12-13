# CoDi Push Payment Handler (`dev.ar2p.codi_push`)

- **Name:** `dev.ar2p.codi_push` · **Version:** `2026-12-01` · **UCP:** `2026-08-25`
- **Schema:** <https://ar2p.dev/handlers/codi_push/schema.json> · **Spec:** <https://ar2p.dev/handlers/codi_push/>
- **Companion extensions:** `dev.ar2p.codi_approval` ([schema](https://ar2p.dev/handlers/codi_push/extensions/codi_approval.json)),
  `dev.ar2p.spending_mandate` ([schema](https://ar2p.dev/mandate/extension.json), optional)
- **License:** Apache-2.0

## Introduction

Pay a UCP checkout with a **CoDi request-to-pay push**: the business sends a payment request to the payer's CoDi
phone through its own CoDi-enabled PSP account, and the payer approves it in their bank app. CoDi is Mexico's
real-time request-to-pay rail, operated by Banxico, and settles in MXN.

Key properties:

- **The payer's bank approval is the authoritative consent.** No credential the platform holds can move money.
- **No card data, no tokens.** The credential is a 10-digit phone number: it says where to send the request.
- **Agent-friendly.** The checkout waits in `complete_in_progress` with an Action the platform shows to the buyer.

Integration in short: the business advertises the handler, the platform submits a `codi_phone` instrument at
`complete_checkout`, the business sends the CoDi request and returns the `await_bank_approval` Action, the buyer
approves in the bank app, and the checkout becomes `completed`.

## Participants

| Participant | Role |
|-------------|------|
| **Business** (schema fields may say `merchant_*`) | Advertises the handler. Sends the CoDi request through **its own** CoDi-enabled PSP account (reference implementation: the Pey API). Observes payment and completes the order. |
| **Platform** (agent or app acting for the buyer) | Discovers the handler, collects the buyer's CoDi phone, submits it at `complete_checkout`, shows the approval Action, observes completion with Get Checkout. |
| **Payer's bank** (out of band) | Shows the CoDi request; the buyer approves or ignores it there. |

## Business Integration

### Prerequisites

- A CoDi receiving account in the business's own name with a PSP integration (reference: a Pey account with an
  active CoDi payment account and an API key).
- A webhook endpoint for the PSP's "payment received" event.
- **Output:** the handler instance `id` (the business's `PaymentIdentity` for this handler) and the
  `beneficiary_name` the payer's bank shows.

### Handler Configuration

**Business config** ([`types/business_config.json`](types/business_config.json)):

| Field | Type | Req | Notes |
|-------|------|-----|-------|
| `environment` | `"production"` \| `"sandbox"` | yes | The reference PSP has production only. |
| `currency` | `"MXN"` | yes | CoDi is MXN only. |
| `beneficiary_name` | string, 1–60 | yes | MUST truthfully name who charges; it is what the bank shows. |
| `request_expiration_seconds` | integer ≥ 360 | yes | How long the CoDi request stays payable. |
| `max_amount` | integer, minor units | no | Default 100000000 (1,000,000.00 MXN). |
| `supports_qr` | boolean | no | The Action may carry a CoDi QR payload. Default false. |

**Response config** ([`types/response_config.json`](types/response_config.json)): the business config plus
`checkout_binding`, a UCP [`binding`](https://ucp.dev/2026-08-25/schemas/common/types/binding.json):
`{ "type": "dev.ucp.shopping.checkout", "id": "<checkout id>" }`. Authoritative for the platform.

**Example business declaration** (in `/.well-known/ucp` under `ucp.payment_handlers`; full profile in
[`examples/business_profile.json`](examples/business_profile.json)):

```json
{
  "dev.ar2p.codi_push": [
    {
      "id": "codi_push_tienda_demo",
      "version": "2026-12-01",
      "spec": "https://ar2p.dev/handlers/codi_push/",
      "schema": "https://ar2p.dev/handlers/codi_push/schema.json",
      "available_instruments": [{ "type": "codi_phone" }],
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
```

The business also advertises the `dev.ar2p.codi_approval` extension (it emits that Action type) and, if it verifies
mandates, `dev.ar2p.spending_mandate`.

### Processing Payments

`PROCESSING(identity, checkout_instrument, binding, transaction_context)`:

1. Validate the instrument against [`types/codi_phone_instrument.json`](types/codi_phone_instrument.json); check that
   `handler_id` equals this checkout's handler `id` and that `credential` is present.
2. If `dev.ar2p.spending_mandate` is active, verify the purchase authorization
   ([`../../mandate/README.md`](../../mandate/README.md)). On failure return `payment_failed`.
3. Check the amount is within `max_amount` and the currency is MXN.
4. Rate-limit per phone (business policy; reference: 3 requests per 10 minutes). On a hit return `rate_limited`.
5. Send the CoDi request through the PSP with `expiration = request_expiration_seconds`.
6. Return `status: complete_in_progress` with the `dev.ar2p.codi_approval.await_bank_approval` Action, and no `order`.
7. On the PSP's payment event: verify the amount equals the checkout total, complete the order, return `completed`.

## Platform Integration

### Prerequisites

None to use the handler. To send purchase authorizations (`dev.ar2p.spending_mandate`), an ES256 key published in
the platform profile `keys[]`.

**Platform config** ([`types/platform_config.json`](types/platform_config.json)):
`{ "supports_actions": ["dev.ar2p.codi_approval.await_bank_approval"] }`.
Example: [`examples/platform_profile.json`](examples/platform_profile.json).

### Payment Protocol

1. **Discover.** Read `dev.ar2p.codi_push` from the business profile and, per checkout, from the checkout response
   (`ucp.payment_handlers`), which is authoritative.
2. **Acquire the instrument.** Get the buyer's CoDi phone. The reference platform takes it from the buyer's verified
   spending mandate, never from free text an agent wrote. Build a
   [`codi_phone` instrument](types/codi_phone_instrument.json) with `handler_id` = the handler `id` from the
   **response** config:

   ```json
   {
     "id": "pi_01JTESTINSTRUMENT0000000",
     "handler_id": "codi_push_tienda_demo",
     "type": "codi_phone",
     "credential": { "type": "codi_phone", "phone_number": "0000000000" },
     "display": { "phone_last4": "XX00", "label": "CoDi •••• XX00" }
   }
   ```

3. **Bind.** With `dev.ar2p.spending_mandate`, copy `checkout_binding` into the purchase authorization's `checkout`
   claim. Without a mandate the business relies on bank approval alone.
4. **Complete.** `complete_checkout` with `payment.instruments = [instrument]` (exactly one). Example:
   [`examples/complete_checkout_request.json`](examples/complete_checkout_request.json).
5. **Await approval.** Process the Action below until the checkout is `completed`, or `incomplete` with
   `codi_request_expired`.

## Payment Actions

Declared by the checkout extension `dev.ar2p.codi_approval`
([`extensions/codi_approval.json`](extensions/codi_approval.json)); both participants advertise it. One Action type:
`dev.ar2p.codi_approval.await_bank_approval`, config [`actions/await_bank_approval.json`](actions/await_bank_approval.json).
Example: [`examples/checkout_complete_in_progress.json`](examples/checkout_complete_in_progress.json).

- **Emitted** once the CoDi request has been sent. The checkout `status` is `complete_in_progress` and the response
  MUST NOT contain `order` (the schema enforces both). At most one instance per checkout.
- **Gated effect.** The order isn't created or paid until the payer approves in their bank.
- **Platform processing.** Show `instructions_es` with a countdown to `expires_at`, then poll Get Checkout every
  2–3 s while the buyer is watching and every 30 s otherwise. It MUST NOT call `complete_checkout` while the status
  is `complete_in_progress`. Nothing in `config` is executable or loads content; `qr_payload`, when present, is a CoDi
  QR string the platform MAY render as a QR code.
- **Business observation.** The PSP's payment webhook, or polling the PSP.
- **Completion.** The Action is removed, `status` becomes `completed`, and `order` is present
  ([example](examples/checkout_completed.json)).
- **Expiry or abandonment.** After `expires_at` with no payment the business returns `status: incomplete` with a
  recoverable error `codi_request_expired` ([example](examples/checkout_incomplete_expired.json)). The platform MAY
  call `complete_checkout` again, which sends a new request, after re-checking the mandate.
- **Retry safety.** Processing the same occurrence again is safe: it is read-only for the platform.
- **Late payment.** Money arriving after expiry still completes the order unless another request already paid the
  checkout; then the business MUST flag it for a manual refund.
- **Without negotiation (open trust level).** A business MAY let a platform that didn't negotiate
  `dev.ar2p.codi_approval` (with or without a `UCP-Agent` profile or a mandate) complete with the `codi_phone`
  instrument alone. The bank approval is the consent. The business still returns the Action; a platform that ignores
  it polls Get Checkout until `completed`. The business SHOULD add a `messages[]` entry of type `info` telling the
  buyer to approve in their bank app. It MUST apply a per-order amount cap and per-phone rate limits, and MUST NOT let
  a claimed profile raise the trust level. A business that doesn't offer this level SHOULD NOT advertise the handler
  to such a platform.

## Error Handling

| Situation | UCP `code` | `severity` | Platform UX |
|-----------|------------|------------|-------------|
| PSP rejected the request (bad phone or amount) | `payment_failed` | `recoverable` | "No pudimos enviar la solicitud CoDi; revisa tu número." |
| Business CoDi account not active | `payment_failed` | `unrecoverable` | "Esta tienda no puede cobrar con CoDi ahora." |
| PSP rate limit or outage | `payment_failed` | `recoverable` | "Intenta de nuevo en un minuto." |
| Request expired with no payment | `codi_request_expired` | `recoverable` | "La solicitud venció. ¿Reenvío?" |
| Business rate limit hit (per phone, shop or checkout) | `rate_limited` (ours) | `recoverable` | "Demasiadas solicitudes CoDi; intenta más tarde." |
| Purchase authorization invalid or over the limit | `payment_failed`, reason in `content` | `recoverable` | Show the reason and the mandate edit link |
| Amount mismatch on the payment event | none to the platform; the business flags it internally | — | — |

Messages follow UCP [`message_error.json`](https://ucp.dev/2026-08-25/schemas/common/types/message_error.json)
(`type`, `code`, `content`, `severity` required; codes are an open vocabulary).

## Security Considerations

- Bank approval is the final consent and the platform can't skip it.
- The response config is bound to the checkout id, so a purchase authorization can't be replayed on another checkout.
- The phone is personal data, not a secret: send it over TLS only, never log it unmasked (`55******78`), and store
  it only as long as needed. The business SHOULD NOT echo `credential` in responses; `display` is enough.
- The business verifies and dedupes PSP webhooks.
- `beneficiary_name` must truthfully name who charges.
- Each business uses its own PSP credentials; the handler never routes money for a third party.

## References

- Handler schema: [`schema.json`](schema.json) (`$defs/dev.ar2p.codi_push`: `payment_instrument`, `platform_schema`,
  `business_schema`, `response_schema`)
- Types: [`business_config`](types/business_config.json), [`platform_config`](types/platform_config.json),
  [`response_config`](types/response_config.json), [`codi_phone_instrument`](types/codi_phone_instrument.json),
  [`codi_phone_credential`](types/codi_phone_credential.json)
- Action: [`actions/await_bank_approval.json`](actions/await_bank_approval.json); extension
  [`extensions/codi_approval.json`](extensions/codi_approval.json)
- UCP Payment Handler Guide: <https://ucp.dev/2026-08-25/specification/payment/guide/>
