# Pey webhooks and the Pey simulator

| | |
|---|---|
| **Status** | Shipped (2026-12-01) |
| **Code** | `packages/py/ar2p/src/ar2p/webhooks.py`; simulator `tools/pey_sim/` (`src/pey_sim/server.py`, `README.md`), `make sim` |
| **Related** | [reference/pey-api.md](../reference/pey-api.md) §7; [mandate.md](mandate.md) §3, §4; stories US-09, US-14, US-15; Q-PEY-WHID, Q-PEY-RETRY |

Pey signs webhooks with Standard Webhooks and documents no retry policy, so handlers verify the raw body, dedupe by
`webhook-id`, and answer fast. Pey sends no event for unpaid or expired pushes, so every flow also polls.

## Behavior

### Verify and parse: `verify_and_parse(secret, body, headers) -> VerifiedWebhook`

- Verifies the signature over the **raw body** with the official `standardwebhooks` package (headers
  `webhook-id`, `webhook-timestamp`, `webhook-signature`, case-insensitive; any of several `v1,` signatures may match;
  stale timestamps are rejected).
- Parses with `parse_float=Decimal`, so amounts never pass through `float`.
- Handled types: `codi.pn.payment_received`, `codi.qr.payment_received` (typed models with only the fields in
  [pey-api.md](../reference/pey-api.md) §7). A signed event of any other type returns `event=None`: acknowledge it and
  move on.
- The payer's `clabe`, `bankCode` and `accountType` in `metadata` are **not modelled** (payer PII), so they're dropped
  on parse and never stored or logged.
- Any failure raises `WebhookError`: answer 4xx and never mark anything paid. The log line carries the `webhook-id`
  and the reason, never the secret.

### Dedupe: `process_once(store, webhook_id, effect) -> Outcome`

| Claim | Meaning | HTTP answer |
|-------|---------|-------------|
| `ACQUIRED` | This caller owns the event for a 60 s lease and runs the effect | 2xx (`PROCESSED`) |
| `DONE` | Already processed | 2xx (`DUPLICATE`) |
| `IN_FLIGHT` | Another handler holds a live lease | retryable (409/503), so Pey redelivers |

- If the effect raises, the claim is released so a redelivery runs at once. A crash mid-effect leaves a lease that
  expires, then a redelivery reclaims it.
- `DynamoDedupeStore` uses one conditional put on table `Events` (PK `eventKey`, `state`, `leaseUntil`, `receivedAt`,
  `ttl` = 7 days). `InMemoryDedupeStore` is for tests.
- Matching a payment to our record is the caller's job: find it by `transactionId`, then assert
  `externalMetadata.chargeId`, `amount` and `apiKeyId` match. A mismatch never marks paid.

### Platform webhook (`POST /webhooks/pey/platform`, mandate web)

The platform's own key (phone verification, store approval, widening edits) has one endpoint in the mandate web
service. It verifies the Standard Webhooks signature (secret in Secrets Manager `/{stage}/ar2p/pey-webhook-secret`),
handles only `codi.pn.payment_received`, finds the push by `metadata.externalMetadata.chargeId` (= `Approvals`
`approvalId`), and runs the effect through `process_once` (table `Events`). The effect checks amount = 0.01 and the
transaction id, then applies the transition in [mandate.md](mandate.md) with a conditional write, so a redelivery or a
different `webhook-id` for the same payment applies once. Unknown `chargeId` → 200 "ignored"; bad signature → 400. The
platform key has its own webhook (Q-PEY-KEYS, answered Dec 2); if a delivery is lost, the pages' poll of
`GET /transaction/{id}` settles it.

### Pey simulator (test double, `tools/pey_sim`)

**Not Pey.** A local fake of the CoDi API: never moves money, never calls `api.pey.mx`, binds 127.0.0.1, and marks
every response and webhook with `X-Pey-Simulator: true`. Run it with `make sim` (port 8090).
For a recorded demo on the deployed dev stage, `scripts/sim_demo.py` runs two of them behind cloudflared quick
tunnels, signing with the stage's real webhook secrets so the deployed endpoints verify them unchanged; the
Lambdas send them a fake key ([ADR 009](../adr/009-pey-double-on-a-deployed-stage.md), `reference/testing.md` §5b).
`-c peySim=true` hosts the same simulator on Lambda instead, so dev works without a laptop. Its "pays after 8 s"
is an SQS delay, and a redelivered approval repeats the same `webhook-id` ([ADR 010](../adr/010-host-the-pey-double-on-lambda.md),
§5c).

- Routes: `POST /codi/pn`, `POST /codi/qr`, `GET /transaction/{id}`, `GET /transaction/api-key`, `GET /healthz`, with
  the spec's shapes and validation. Without `Authorization: Bearer …` it answers 401 with its own `UNAUTHORIZED`
  envelope.
- Sends signed Standard Webhooks to `PEY_SIM_WEBHOOK_URL` with `PEY_SIM_WEBHOOK_SECRET` (random per run if unset,
  never logged). One delivery attempt.
- Knobs by the last 4 digits of `phoneNumber` (for `/codi/qr`, of `numRef`):

| Suffix | Behavior |
|---|---|
| `0001` (and any other) | Paid after `PEY_SIM_PAY_AFTER_SECONDS` (3), one webhook |
| `0002` | Never paid, no webhook (expiry path) |
| `0003` | QR only: paid twice, two events with different `transactionId` |
| `0004` | `429 CALL_LIMIT_REACHED`, nothing created |
| `0005` | `503 SERVICE_UNAVAILABLE`, nothing created |
| `0006` | First request: transaction created, response stalls `PEY_SIM_SLOW_SECONDS` (15) so the client times out |
| `0007` | Paid at once; same `webhook-id` delivered 3×, the first before the create response returns |
| `0008` | Paid after the delay, webhook never sent (only polling sees it) |

Test phones look like `0000000001` … `0000000008`. Never use a real number, and never show simulator payments as real.

## Edge cases

- Duplicate, out-of-order or early webhooks (knob `0007`): one effect. An event for a `transactionId` we haven't
  stored yet (it arrived before the create response) must not be acknowledged as unknown: the effect raises, the
  claim is released and the answer is retryable, and the poll path is the backstop.
- Webhook never arrives (knob `0008`): the poll path marks it paid.
- Redelivery with a new `webhook-id` (Q-PEY-WHID): dedupe misses it, so state transitions must also be conditional.

## Tests

PR #2: `packages/py/ar2p/tests/test_webhooks.py` (valid signature, wrong secret, tampered body, old timestamp,
missing headers, multiple signatures, unknown type acknowledged, malformed event rejected, secret never logged, exact
`Decimal` amounts, same webhook twice → one effect, failed effect releases the claim, crash mid-effect uses the
lease, DynamoDB conditional put), `tools/pey_sim/tests/test_pey_sim.py` (routes, knobs, signed round trip through
`verify_and_parse`).
