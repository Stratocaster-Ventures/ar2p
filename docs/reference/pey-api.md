# Pey API reference: the endpoints we use

Used by [features/pey-client.md](../features/pey-client.md) and [features/webhooks.md](../features/webhooks.md).

Source of truth: `spec/pey-openapi.json` (OpenAPI `info.version: 2026-10-20`, title "CoDi API"). Webhook payloads come
from docs.pey.mx (Webhooks section), checked on Nov 30, 2026, because the OpenAPI `webhooks` object is empty.
**Never add fields that aren't listed here.** If Pey changes the spec, re-download `https://docs.pey.mx/openapi.json`,
diff it, and update this file and the contract tests.

## 0. Basics

| Item | Value |
|------|-------|
| Base URL | `https://api.pey.mx`. **Production only.** A sandbox and `test` API keys are "coming soon", so don't depend on them. |
| Auth | `Authorization: Bearer <API key>` (security scheme `dev-PublicApiLambdaAuthorizer`, http bearer) |
| Testing | Pey recommends testing in production with **$0.01 MXN**. |
| Test bank account | The docs list a testing CLABE that activates immediately. **Money sent to it goes to Pey, not to us.** Use it only for private plumbing tests and never in the demo or submission, because the rules require charges to go to the credential holder's own account. |
| Currency | MXN. Identifiers are ULIDs; CoDi folio `codiId` is a 20-digit string. |
| Rate limits | `429 CALL_LIMIT_REACHED` "API call limit reached for the current period". **No numbers are published.** Back off exponentially and never load-test. |
| Maintenance | `503 SERVICE_UNAVAILABLE` / `FLAGS_UNAVAILABLE` on CoDi and bank-account endpoints. Retry with backoff. |
| Error envelope | `{"error": {"message": str, "type": str, "requestId": str}}`. Always log `requestId`. |
| Refunds, payouts, splits | **Not in the API.** Refunds are made from the merchant's bank app (the bank's CoDi terms allow returning received CoDi payments) and then recorded by the merchant. |

## 1. `POST /codi/pn`: Create Push Notification (P0, our main call)

Sends a CoDi push notification, via Banxico, to the payer's phone to request a payment.

**Request body** (JSON; `*` = required):

| Field | Type | Constraints (from OpenAPI) | We send |
|-------|------|---------------------------|---------|
| `amount`* | number | `exclusiveMinimum: 0`, `maximum: 1000000`. MXN. | Order outstanding amount, 2 decimals |
| `phoneNumber`* | string | `^[0-9]{10}$` | Normalized 10 digits |
| `concept` | string | "The concept shown to the payer." No max in this endpoint; `/codi/qr` caps concept at 40, so we cap at 40 too. | `"Tienda Demo Pedido 1042"` (ASCII) |
| `expiration` | integer | `minimum: 360`, `default: 360` (seconds) | Merchant setting, default 360; agent path 600 |
| `numRef` | string | `^[0-9]{1,7}$`, default `"0"` | Counter per Pey key. **Always send it.** |
| `bankAccountId` | string | ULID of a bank account registered with `/bank-account` and `codiStatus: ACTIVE`. When omitted, the payment goes to the CoDi payment account linked to the API key. | **Never sent** ([ADR 002](../adr/002-each-merchant-uses-its-own-pey-key.md)) |
| `metadata` | object | ≤ 50 pairs; keys ≤ 40 chars; values scalar (string/number/boolean/null), ≤ 500 chars; returned as strings | `{"chargeId": "...", "shop": "...", "ref": "..."}` |

Example (from the spec): `{"amount":150.0,"phoneNumber":"55XXXXXXXX","concept":"Order #12345","expiration":360,"numRef":"1234567"}`.

**Responses:**

- `200`: `{"transactionId": "<ULID>", "codiId": "<20 digits>"}`. Store both, and track status with `transactionId`.
- `400`: `type` ∈ `INVALID_REQUEST`, `INCOMPLETE_PARAMETERS`, `INVALID_PARAMETER`, `INVALID_AMOUNT`,
  `INVALID_STATE`, `PEY_CONSISTENCY_ERROR`, `BAD_REQUEST`
- `429`: `CALL_LIMIT_REACHED`
- `503`: `SERVICE_UNAVAILABLE`, `FLAGS_UNAVAILABLE`
- `500`: `INTERNAL_SERVER_ERROR`

## 2. `POST /codi/qr`: Create QR (P1, desktop fallback)

**Request body:**

| Field | Type | Constraints | We send |
|-------|------|-------------|---------|
| `amount`* | number | `minimum: 0`. 0 = the payer types the amount. | The exact amount (never 0) |
| `concept` | string | max 40 chars | Same as push |
| `expiration` | integer | `minimum: 0`, default 0 = never expires. When set, the minimum is 360. **A QR can be paid more than once until it expires.** | 600 (always set it, so the QR can't be paid twice later) |
| `numRef` | string | `^[0-9]{1,7}$`, default "0" | Same counter |
| `generateImage` | boolean | default false. True returns `qrImage` (base64 PNG), but it's slower. | false; render `qrString` ourselves |
| `bankAccountId` | string | as above | Never |
| `metadata` | object | as above | Same as push |

**Responses:**

- `201`: `{"id": "<IDC, Banxico>", "qrString": str, "qrImage": base64|null}`
- `400`: `INVALID_REQUEST`, `PEY_CONSISTENCY_ERROR`, `INVALID_STATE`, `INVALID_AMOUNT`, `INVALID_PARAMETER`
- `429`, `503`, `500` as in §1

A QR isn't a transaction. Its payments are listed by `GET /transaction/codi/qr/{id}` (§5). Because a QR can be paid
more than once, every QR payment after the first one that settles the order goes to `NEEDS_ATTENTION`.

## 3. `GET /transaction/{id}`: Get Transaction (P0, expiry check and live poll)

Path `id` = the `transactionId` returned by `/codi/pn`. It only returns transactions of our API key; anything else is a
404.

**200 response fields:**

| Field | Type / values |
|-------|---------------|
| `id` | ULID |
| `status` | `PENDING` or `PAID` |
| `amount` | number (MXN) |
| `amountBreakdown` | `{base, tip, fee}` |
| `currency` | ISO 4217 |
| `paymentMethod` | `CARD` or `CODI` |
| `payableType` | `PAYMENT_LINK`, `API_CODI_QR`, `API_CODI_PN` |
| `payableId` | id of the paid resource |
| `description` | concept |
| `applicationFee` | number |
| `dateCreated` | unix seconds |
| `datePaid` | unix seconds, present only once paid |
| `metadata` | see §7 |

**Errors:** `400` (`INVALID_REQUEST`, `INCOMPLETE_PARAMETERS`), `404 NOT_FOUND`, `429`, `500`.

**There's no `EXPIRED`, `REJECTED` or `FAILED` status.** "Still `PENDING` after `expiration`" is how we infer expiry.

## 4. `GET /transaction/api-key`: Get API Key Transactions (P1, reconciliation sweep)

Returns the transactions of the API key, 80 per page, newest first. Query `nextToken` for paging, and the response
gives `{items: [...same fields as §3...], nextToken: str|null}`. A reconciliation sweep uses it to find
payments we missed, matching on `metadata.externalMetadata.chargeId`. **Errors:** `400` (`INVALID_REQUEST`,
`INVALID_PARAMETERS`), `429`, `500`.

## 5. `GET /transaction/codi/qr/{id}`: Get CoDi QR Transactions (P1)

Path `id` = the QR IDC. Returns 20 per page, with `items[]` fields `id`, `status` (`PENDING`/`PAID`), `amount`,
`amountBreakdown`, `currency`, `paymentMethod` (`CODI`), `description`, `applicationFee`, `dateCreated`, `datePaid` and
`metadata`, plus `nextToken`. **Errors:** `400`, `404 NOT_FOUND`, `429`, `500`.

## 6. Payment links (P2 fallback only)

- **`POST /payment-link/create`**
  - Required: `amount` (> 0), `successUrl` (HTTPS), `backUrl` (HTTPS).
  - Optional: `hasTip` (default false), `clientReferenceId` (≤ 255), `metadata`, and `isMultiplePayments` (default
    false).
  - Returns `200 {id, url}`. The URL is a Pey-hosted page (CoDi, plus cards if the account has a card payment account).
  - Errors: `AUTH_ERROR`, `PEY_CONSISTENCY_ERROR`, `REQUEST_PARSING_ERROR`, `INCOMPLETE_PARAMETERS`, `INVALID_URL`,
    `INVALID_AMOUNT`, `INVALID_HAS_TIP`, `INVALID_CLIENT_REFERENCE_ID`.
- **`GET /payment-link/{id}`**
  - Returns `status` ∈ `PENDING`, `PROCESSING`, `PAID`, `PARTIAL`, plus `remainingAmount`, `transactionCount`, and
    `transactions[]` (`transactionId`, `paymentMethod`, `datePaid`, `amount`, `amountBreakdown`, `applicationFee`,
    `metadata`).
- **`POST /payment-link/update`**
  - Body: `paymentLinkId`, `amount`. It changes only the amount, and only while the link is `PENDING`. `409` means
    `PAYMENT_LINK_NOT_PENDING` or `CONCURRENT_UPDATE`.
- **Not used in the demo:** the demo is CoDi-first, and the hosted page takes the buyer away from the flow.

## 7. Webhooks (P0)

Docs: docs.pey.mx → Webhooks.

- **One webhook per API key** (portal, Dec 2, 2026): the ⚙ dialog holds a single URL; "Modificar webhook" changes it and
  regenerates the secret. An account can create several keys, so each integration that needs its own webhook gets its
  own key.
- **Setup.** In the portal, go to Developer → the gear icon on the API key → add the URL → "Create Webhook" → copy the
  **webhook secret** (it can be rotated there).
  - **One webhook per API key.** Webhooks are tied to the API key.
- **Signing.** Requests are signed with **Standard Webhooks**.
  - Verify with the official SDK (`pip install standardwebhooks`):
    `Webhook(secret).verify(raw_body, headers)`. Pass the **raw body string**, not parsed JSON.
  - The headers are `webhook-id` (**the idempotency key**), `webhook-timestamp` and `webhook-signature`
    (`v1,<sig>`), per the Standard Webhooks spec.
  - Delivery history is in the portal: Developer → gear → "Webhook Logs".
  - The retry policy isn't documented (Q-PEY-RETRY), so the endpoint must be idempotent and fast. Return 2xx after
    you enqueue.

### 7.1 `codi.pn.payment_received` (P0)

Sent when a push payment completes.

```json
{
  "amount": 100,
  "apiKeyId": "01M3QMMR6X9CBVDY1SF3G8QWNW",
  "bankAccountId": "01JBAVWE4NS5TGXHWGMX3KH23Q",
  "concept": "(dev) Order 45",
  "datePaid": 1790724758,
  "metadata": {
    "clabe": "000000000000000000",
    "bankCode": 40012,
    "accountType": 40,
    "description": "(dev) Order 45",
    "trackingKey": "XXXXXXXXXX",
    "externalMetadata": {"orderId": "12345", "customerEmail": "customer@example.com"}
  },
  "numRef": "4567",
  "transactionId": "01M3QR5E7XHXMNZDEPFH3JAWS0",
  "type": "codi.pn.payment_received"
}
```

Fields:

- `bankAccountId` is present only if we sent one, and we never do.
- `metadata.externalMetadata` = our `metadata`, with values as strings.
- `metadata.clabe` and `bankCode` belong to the **payer's** account, as observed by other builders and in Pey's
  `Metadata Response` type. Treat them as payer PII: don't log or store them.
- `trackingKey` is Banxico's tracking key. Store it for CEP lookup and support.

**Matching:** take `transactionId`, find the Charge (GSI `byTxn`), and assert three things:

- `externalMetadata.chargeId` equals the Charge's id
- `amount` equals the Charge's amount
- `apiKeyId` equals the receiving key's id (stored from the first event)

### 7.2 `codi.qr.payment_received` (P1)

The same fields plus `codiQrId` (the IDC). **Each payment of the same QR sends its own event with a new
`transactionId`.**

### 7.3 `payment_link.status_updated` (P2)

Sent when a link changes status (`pending`, `processing`, `paid`). It includes `clientReferenceId` and the settled
transactions. Read the docs page before you use it; we don't.

### 7.4 Bank-account-updated webhook

It exists for `/bank-account` registrations (`codiStatus` turns `ACTIVE`). We don't use `/bank-account`.

## 8. Endpoints we deliberately don't use

- `POST /bank-account` and `GET /bank-account/{id}`: registering CLABEs under one key would allow charges to accounts
  that the credential holder doesn't own. Also, docs and spikes note that **any key can register any CLABE**, so a
  leaked key could redirect money.
- `GET /transaction/bank-account/{id}`: only relevant with `/bank-account`.

## 9. Errors we've actually seen

| When (Mexico City) | Call | Response | Cause | Handling |
|------|------|----------|-------|----------|
| 2026-11-30 13:43 | `POST /codi/pn` `{"amount":0.01,"phoneNumber":"<10 digits>","concept":"Prueba hackaton","numRef":"1"}` | `400 {"error":{"message":"API key does not have CoDi enabled","type":"INVALID_STATE","requestId":"Hq3BfjXNoAMEaJg="}}` | The CoDi payment account (bank CLABE) linked to the key was still pending Banxico registration (up to 5 business days). | Map `INVALID_STATE` to `FAILED` with merchant-facing copy: "Tu cuenta CoDi en pey aún no está activa. Revisa Finanzas en portal.pey.mx." A merchant's onboarding self-test should catch this before go-live. |

Add every new live error here, with the `requestId` and with the phone redacted.

## 10. Gotchas (from the docs, other builders, and our tests)

1. **Always send `numRef`.** Charges without it were accepted by the API but declined by the payer's bank.
2. **Pey sends no event for rejected or expired pushes.** Silence until `expiration` means failure, so poll by
   `transactionId`.
3. **`concept` gets sanitized** (e.g. "pey-hackathon" became "peyhackathon"). Never reconcile on text.
4. The payer must have **CoDi enabled in their bank app**. Registration in the bank app can take time (it can sit
   "en validación"). The UI must say what to do when no push arrives: "Activa CoDi en tu app
   bancaria" plus a QR option.
5. A push needs only a phone number, so **push spam is possible**. Rate-limit per phone (max 3 requests per 10 min
   per shop, max 10 per day), and on the agent path push only to the mandate's verified phone.
6. **Test bank notifications before a demo.** Pushes can lag or be silent with phone
   do-not-disturb on.
7. Production access requires a legal entity, or a natural person with business activity, plus a CLABE they own.
   Pey handles requests in arrival order, with no guaranteed approval date, so request it early.
8. Account rules: one `codi` payment account and one card payment account per API key. The "Estado de cuenta"
   field in Finanzas should be the product name (it shows on bank statements).
9. What the payer sees, per the bank's CoDi terms: the charge appears as "Pago CoDi®" plus the merchant name. CoDi runs
   24/7, all year. Disputes about products go to the merchant, not the bank, so the merchant needs a refund policy.
10. **Dec 14, 2026:** Banxico Circulars 9/2026 and 10/2026 take effect and standardize the CoDi push and QR UX in every
    bank app. A push must clearly say a payment is being requested, with the beneficiary name and exact amount. Write
    our copy to match.

## 11. Client design (in `ar2p` Python package)

```python
class PeyClient:
    def __init__(
        self,
        api_key: SecretStr,
        *,
        base_url="https://api.pey.mx",
        timeout=8.0,
        max_live_amount=Decimal("0.01"),
        allowed_phones: set[str] | None = None,
    ): ...
    def create_push(
        self,
        *,
        amount: Decimal,
        phone: str,
        concept: str,
        num_ref: str,
        expiration: int = 360,
        metadata: dict[str, str],
    ) -> PushCreated: ...  # POST /codi/pn
    def create_qr(
        self,
        *,
        amount: Decimal,
        concept: str,
        num_ref: str,
        expiration: int,
        metadata: dict[str, str],
        generate_image: bool = False,
    ) -> QrCreated: ...  # POST /codi/qr
    def get_transaction(self, transaction_id: str) -> Transaction: ...  # GET /transaction/{id}
    def list_transactions(
        self, next_token: str | None = None
    ) -> TransactionPage: ...  # GET /transaction/api-key
    def list_qr_transactions(self, qr_id: str, next_token: str | None = None) -> TransactionPage: ...
```

- Pydantic models are **hand-written** (spike S1, `docs/spikes/S01-pey-models.md`, PR #3): the generator's output
  used floats for amounts and 147 numbered class names. A contract test checks every model field exists in the spec.
- Errors raise `PeyError(status, type, message, request_id)`, with subclasses `PeyRetryable` (429/5xx) and
  `PeyInvalidState`.
- Safety guards (`CLAUDE.md`, real money):
  - `amount > max_live_amount` raises unless the guard is disabled for `prod`.
  - When `allowed_phones` is set, any other phone raises.
- Timeouts: 8 s connect plus read.
- Retries: GETs retry on 429/5xx with jitter, max 3.
- **`POST /codi/pn` and `POST /codi/qr` aren't idempotent** (the spec has no idempotency key), so never blind-retry
  them:
  - A clean 429/503 response (request rejected) may be retried with backoff.
  - On a timeout, connection reset or other 5xx, first call `GET /transaction/api-key` and look for our `chargeId`
    in `metadata.externalMetadata`. Found: use it. Not found: raise `PeyOutcomeUnknown` and don't resend, until
    Q-PEY-PENDING confirms a PENDING push is listed there right away (then the client's
    `resend_after_lookup_miss=True` turns on the retry).
- Implemented in `packages/py/ar2p/src/ar2p/pey/` (see its `README.md` and [features/pey-client.md](../features/pey-client.md)).
