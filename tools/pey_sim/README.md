# Pey simulator (TEST DOUBLE)

**This is not Pey.** It is a local fake of the Pey CoDi API for tests and local runs. It never moves money,
never sends a real push, and never calls `api.pey.mx`. Every response carries `X-Pey-Simulator: true`, and so does
every webhook it sends. Never show its "payments" as real ones (demo video included).

Shapes come from `spec/pey-openapi.json` and [`docs/reference/pey-api.md`](../../docs/reference/pey-api.md) §1–4 (requests and responses) and §7
(webhooks). Spec: [`docs/reference/testing.md`](../../docs/reference/testing.md) §2.

## Run

```
make sim                                   # foreground on 127.0.0.1:8090
PEY_SIM_WEBHOOK_URL=http://127.0.0.1:9123/webhooks/pey \
PEY_SIM_WEBHOOK_SECRET="whsec_$(python -c 'import base64,os;print(base64.b64encode(os.urandom(24)).decode())')" \
  make sim
```

| Env var | Default | Meaning |
|---|---|---|
| `PEY_SIM_PORT` | `8090` | Listen port (binds 127.0.0.1 only) |
| `PEY_SIM_WEBHOOK_URL` | unset | Where signed webhooks go. Unset: events are dropped (logged) |
| `PEY_SIM_WEBHOOK_SECRET` | random per run | Standard Webhooks secret (`whsec_` + base64). Never logged |
| `PEY_SIM_PAY_AFTER_SECONDS` | `3` | Delay before a payable request is paid |
| `PEY_SIM_SLOW_SECONDS` | `15` | How long knob `0006` stalls its first response |

Not in docker compose: it would need its own image for no gain over `make sim`.

## Routes

All except `/healthz` need `Authorization: Bearer <anything>`; without it the simulator answers `401` with its
own `UNAUTHORIZED` error envelope (real Pey answers from an API Gateway authorizer; see the client's defensive
401 handling).

| Route | Notes |
|---|---|
| `POST /codi/pn` | Validates `amount` (>0, ≤1,000,000), `phoneNumber` (10 digits), `expiration` (≥360), `numRef` (1–7 digits), `metadata` (≤50 keys, keys ≤40, scalar values ≤500). `200 {transactionId, codiId}` |
| `POST /codi/qr` | `amount` ≥0, `concept` ≤40, `expiration` 0 or ≥360. `201 {id, qrString, qrImage: null}` (no PNG rendering; the spec allows null) |
| `GET /transaction/{id}` | `PENDING`/`PAID`, `404 NOT_FOUND` otherwise. `metadata` has `externalMetadata` (values as strings), plus `description`/`trackingKey` |
| `GET /transaction/api-key` | 80 per page, newest first, `nextToken` (bad token → `400 INVALID_PARAMETERS`) |
| `GET /healthz` | No auth |

State is in memory and resets on restart.

## Hosted on Lambda (non-prod stages, ADR 010)

`pey_sim.aws.handler` serves the same routes under `/platform/…` and `/store/…` (one tenant per Pey key). It keeps
state in DynamoDB and pays through an SQS message delayed `PEY_SIM_PAY_AFTER_SECONDS` (8). A delivery that fails
(network error or 5xx) raises, so SQS retries with the same `webhook-id`. Deploy it with `-c peySim=true` on the
platform stack (`docs/reference/testing.md` §5c). On Lambda, knob `0007` sends its redeliveries before the create
response, not after it.

## Knobs (last 4 digits of `phoneNumber`; for `/codi/qr`, of `numRef`, since a QR has no phone)

| Suffix | Behaviour |
|---|---|
| `0001` (and any other suffix) | Paid after `PEY_SIM_PAY_AFTER_SECONDS`, one webhook |
| `0002` | Never paid, no webhook (expiry path) |
| `0003` | QR only: paid twice, two events, each with its own `transactionId` (push: same as `0001`) |
| `0004` | `429 CALL_LIMIT_REACHED`, nothing created |
| `0005` | `503 SERVICE_UNAVAILABLE`, nothing created |
| `0006` | First request per phone: the transaction **is created**, then the response stalls `PEY_SIM_SLOW_SECONDS` (client times out). Later requests answer at once. A blind retry makes a second transaction; lookup-before-retry finds the first one in `/transaction/api-key` |
| `0007` | Paid at once. The same `webhook-id` is delivered 3×, and the first delivery arrives **before** the create response returns (out of order with the client's own state) |
| `0008` | Paid after the delay, webhook never sent (only polling sees it) |

Test phones look like `0000000001` … `0000000008`. Never use a real number.

## Webhooks

Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,…`) signed with the
configured secret; payload fields exactly as in PEY_API §7.1 / §7.2, with the docs' all-zero payer CLABE.
`ar2p.webhooks.verify_and_parse` verifies them (round-trip test in `tests/test_pey_sim.py`). One delivery attempt,
no retries.
