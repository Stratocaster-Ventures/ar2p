# `ar2p.pey`: the Pey API client

Purpose: the one place that talks to the Pey API (`spec/pey-openapi.json`, [`docs/reference/pey-api.md`](../../../../../../docs/reference/pey-api.md)). It turns our
`Decimal` amounts and free-form phones into exactly what Pey accepts, and keeps the real-money guards in code so a
caller can't forget them.

## Public API

```python
from decimal import Decimal
from pydantic import SecretStr
from ar2p.pey import PeyClient

with PeyClient(SecretStr(key), base_url="https://pey.test", allowed_phones={"0000000000"}) as pey:
    push = pey.create_push(
        amount=Decimal("0.01"),
        phone="0000000000",
        concept="Tienda Pedido 1042",
        num_ref="1042",
        expiration=360,
        metadata={"chargeId": "ch_1", "shop": "demo", "ref": "1042"},
    )
    txn = pey.get_transaction(push.transactionId)  # status PENDING | PAID; no EXPIRED exists
```

| Call | Endpoint | Returns |
|------|----------|---------|
| `create_push(...)` | `POST /codi/pn` | `PushCreated(transactionId, codiId)` |
| `create_qr(...)` | `POST /codi/qr` | `QrCreated(id, qrString, qrImage)` |
| `get_transaction(id)` | `GET /transaction/{id}` | `Transaction` |
| `list_transactions(next_token)` | `GET /transaction/api-key` | `TransactionPage` |
| `list_qr_transactions(qr_id, next_token)` | `GET /transaction/codi/qr/{id}` | `TransactionPage` |
| `find_by_charge_id(...)` | pages `GET /transaction/api-key` | `Transaction \| None` |

Shared helpers outside this package: `ar2p.money` (`to_centavos`, `from_centavos`, `pey_amount`) and
`ar2p.phone` (`normalize_phone`, `mask_phone`, the only phone masker to use in logs). `sanitize_concept` keeps
ASCII letters, digits and single spaces, at most 40 chars.

Models are hand-written (spike S1, `docs/spikes/S01-pey-models.md`): only fields that exist in the spec (a contract
test enforces it), amounts as `Decimal`, unknown fields ignored and logged by name.

## Errors

| Exception | When | Retry? |
|-----------|------|--------|
| `PeyGuardError` | A local guard refused before sending: live URL without `live=True`, amount above `max_live_amount` outside `stage="prod"`, phone not in `allowed_phones` | No: fix config |
| `PeyRetryable` | 429, 5xx, network error (after the client's own 3 attempts) | Later, with backoff |
| `PeyInvalidState` | `INVALID_STATE`, e.g. "API key does not have CoDi enabled" | No |
| `PeyOutcomeUnknown` | A create may have gone out and the lookup couldn't confirm it | **No.** Reconcile by `chargeId` |
| `PeyError` | Any other 4xx, or a response that doesn't match the model | No |

Every `PeyError` carries `status`, `type`, `message` and `request_id`; never the body or headers. The API key is a
`SecretStr` and only lives in the httpx client's default headers: it's not in `repr`, exceptions or logs.

## Safety guards

- `base_url` pointing at `api.pey.mx` (the default, any case, with or without a trailing dot) raises unless
  `live=True`. Forgetting `base_url` fails closed.
- Outside `stage="prod"`: amounts above `max_live_amount` (default `0.01`) and any phone not in `allowed_phones`
  are refused. No allowlist means no phone is allowed. In prod, `allowed_phones` still applies when given.
- `metadata` must carry `chargeId` (used to find the charge again) and respect the spec limits.
- `bankAccountId` is never sent (charges only go to the key holder's own account, ARCHITECTURE §3).

## The no-blind-retry rule

`POST /codi/pn` sends a real push to a real phone and the spec has no idempotency key. A second POST can mean a
second charge the payer may approve. So:

1. **Pey's own rejection** (429 `CALL_LIMIT_REACHED`, 503 `SERVICE_UNAVAILABLE`/`FLAGS_UNAVAILABLE`, the types in
   the spec): the request wasn't processed, so it is resent with jittered backoff (max 3 attempts).
2. **Timeout, connection error, any other 5xx, or a 429/503 without Pey's envelope** (a proxy or gateway page proves
   nothing): the outcome is unknown. Before anything else the client pages
   `GET /transaction/api-key` (newest first, stopping at transactions older than the call) for a transaction with
   our `chargeId` in `metadata.externalMetadata`, the same `payableType` and the same amount.
   - Found: return it (`PushCreated(transactionId, codiId=None)`). No second POST.
   - Not found: raise `PeyOutcomeUnknown`. With `resend_after_lookup_miss=True` it resends instead. Keep that off
     until OPEN_QUESTIONS **Q-PEY-PENDING** confirms a PENDING push shows up in that list immediately; until then a
     miss may only mean "not listed yet".
   - Lookup itself fails: raise `PeyOutcomeUnknown`.
3. **2xx with an unreadable body**: `PeyOutcomeUnknown` (it was created; don't retry).
4. **Deadline**: the whole create (POSTs, lookup pages, backoff) is bounded by `create_deadline` (default 20 s,
   under the 29 s API Gateway / Lambda budget). Each request's timeout shrinks to the time left. Past the deadline
   it raises `PeyOutcomeUnknown(DEADLINE_EXCEEDED)`.

**Callers: `PeyOutcomeUnknown` means "reconcile by `chargeId`", never "retry".** Record the charge as unknown, let
the poll/reconcile sweep find it, and make sure no automatic retry resends the create: catch it in the handler and
return normally, so an async Lambda retry, an SQS redelivery or an API Gateway client retry can't call
`create_push` again for the same charge.

`/codi/qr` follows the same path. A QR only becomes a transaction once paid, so a lookup hit means a payment
already exists and raises `PeyOutcomeUnknown(QR_PAYMENT_EXISTS)`.

GETs are safe and retry 429/5xx/network errors with jitter, max 3 attempts.

## Tests

`packages/py/ar2p/tests/test_pey_*.py`: respx unit tests, contract tests with `openapi-core` against the pinned
spec, and `test_pey_prism.py` against the Prism mock (`make up`; marked `prism`, skips when Prism is down).
