# Pey client, money and phone primitives

| | |
|---|---|
| **Status** | In PR #3 (`feat/pey-client`), with spike S1 (`docs/spikes/S01-pey-models.md`). |
| **Code** | `packages/py/ar2p/src/ar2p/pey/` (`client.py`, `models.py`, `errors.py`, `concept.py`, `README.md`), `packages/py/ar2p/src/ar2p/money.py`, `packages/py/ar2p/src/ar2p/phone.py` |
| **Related** | [reference/pey-api.md](../reference/pey-api.md); ADR [002](../adr/002-each-merchant-uses-its-own-pey-key.md); stories US-13, US-14; Q-PEY-PENDING, Q-PEY-401 |

The one place that talks to the Pey API. It turns our `Decimal` amounts and free-form phones into exactly what Pey
accepts, and keeps the real-money guards in code so a caller can't forget them. Fields come only from
`spec/pey-openapi.json` and [reference/pey-api.md](../reference/pey-api.md).

## Behavior

| Call | Endpoint | Returns |
|------|----------|---------|
| `create_push(...)` | `POST /codi/pn` | `PushCreated(transactionId, codiId)` |
| `create_qr(...)` | `POST /codi/qr` | `QrCreated(id, qrString, qrImage)` |
| `get_transaction(id)` | `GET /transaction/{id}` | `Transaction` |
| `list_transactions(next_token)` | `GET /transaction/api-key` | `TransactionPage` |
| `list_qr_transactions(qr_id, next_token)` | `GET /transaction/codi/qr/{id}` | `TransactionPage` |
| `find_by_charge_id(...)` | pages `GET /transaction/api-key` | `Transaction \| None` |

- Helpers: `ar2p.money` (`to_centavos`, `from_centavos`, `pey_amount`), `ar2p.phone` (`normalize_phone`, `mask_phone`,
  the only phone masker to use in logs), `sanitize_concept` (ASCII letters, digits and single spaces, ≤ 40 chars).
- Models are hand-written (spike S1): the generator's output used floats for amounts and numbered class names. Only
  fields that exist in the spec (a contract test enforces it), amounts as `Decimal`, unknown fields ignored and logged
  by name.

### Errors

| Exception | When | Retry? |
|-----------|------|--------|
| `PeyGuardError` | A local guard refused before sending: live URL without `live=True`, amount above `max_live_amount` outside `stage="prod"`, phone not in `allowed_phones` | No: fix config |
| `PeyRetryable` | 429, 5xx, network error (after the client's own 3 attempts) | Later, with backoff |
| `PeyInvalidState` | `INVALID_STATE`, e.g. "API key does not have CoDi enabled" | No |
| `PeyOutcomeUnknown` | A create may have gone out and the lookup couldn't confirm it | **No.** Reconcile by `chargeId` |
| `PeyError` | Any other 4xx, or a response that doesn't match the model | No |

Every `PeyError` carries `status`, `type`, `message` and `request_id`; never the body or headers. The API key is a
`SecretStr` that only lives in the httpx client's default headers: not in `repr`, exceptions or logs. 401 and 403 are
non-retryable auth errors (Q-PEY-401: the spec documents no 401).

### Safety guards

- `base_url` pointing at `api.pey.mx` (the default, any case, with or without a trailing dot) raises unless
  `live=True`. Forgetting `base_url` fails closed.
- Outside `stage="prod"`: amounts above `max_live_amount` (default `0.01`, env `PEY_MAX_LIVE_AMOUNT`) and any phone
  not in `allowed_phones` are refused. No allowlist means no phone is allowed. In prod, `allowed_phones` still
  applies when given.
- `metadata` must carry `chargeId` (used to find the push again) and respect the spec limits.
- `bankAccountId` is never sent: charges only go to the key holder's own account.

### The no-blind-retry rule

`POST /codi/pn` sends a real push to a real phone and the spec has no idempotency key. A second POST can mean a
second charge the payer may approve. So:

1. **Pey's own rejection** (429 `CALL_LIMIT_REACHED`, 503 `SERVICE_UNAVAILABLE`/`FLAGS_UNAVAILABLE`, the types in
   the spec): the request wasn't processed, so it's resent with jittered backoff (max 3 attempts).
2. **Timeout, connection error, any other 5xx, or a 429/503 without Pey's envelope** (a proxy page proves nothing):
   the outcome is unknown. The client pages `GET /transaction/api-key` (newest first, stopping at transactions older
   than the call) for a transaction with our `chargeId` in `metadata.externalMetadata`, the same `payableType` and the
   same amount.
   - Found: return it (`PushCreated(transactionId, codiId=None)`). No second POST.
   - Not found: raise `PeyOutcomeUnknown`. **No resend after a timeout**: `resend_after_lookup_miss=True` would
     resend, and stays off until Q-PEY-PENDING confirms a PENDING push shows up in that list immediately.
   - Lookup itself fails: raise `PeyOutcomeUnknown`.
3. **2xx with an unreadable body**: `PeyOutcomeUnknown` (it was created; don't retry).
4. **Deadline**: the whole create (POSTs, lookup pages, backoff) is bounded by `create_deadline` (default 20 s, under
   the 29 s API Gateway / Lambda budget). Each request's timeout shrinks to the time left. Past it:
   `PeyOutcomeUnknown(DEADLINE_EXCEEDED)`.

**Callers: `PeyOutcomeUnknown` means "reconcile by `chargeId`", never "retry".** Record the charge as unknown, let the
poll or reconcile sweep find it, and catch it in the handler and return normally, so an async Lambda retry, an SQS
redelivery or an API Gateway client retry can't call `create_push` again for the same charge.

`/codi/qr` follows the same path. A QR only becomes a transaction once paid, so a lookup hit means a payment already
exists and raises `PeyOutcomeUnknown(QR_PAYMENT_EXISTS)`.

GETs are safe and retry 429/5xx/network errors with jitter, max 3 attempts.

## Edge cases

- Phone with `+52`, spaces or dashes → normalized; anything that isn't 10 digits after that → rejected.
- Amount as `float` or with more than 2 decimals → rejected; ≤ 0 or > 1,000,000 → rejected.
- Concept with accents or emoji → stripped to ASCII (Pey sanitizes too; never reconcile on it, Q-PEY-CONCEPT).
- Simulator knob `…0006` (create succeeds, response stalls) → lookup finds the first transaction, no second push.

## Tests

PR #3: `test_pey_client.py` (respx: guards, retries, lookup-before-retry, deadline), `test_pey_contract.py`
(`openapi-core` against the pinned spec; every model field exists in the spec), `test_pey_prism.py` (real client
against the Prism mock; marked `prism`, skips when Prism is down), `test_money.py`, `test_phone.py`,
`test_pey_concept.py`. End to end: E11, E12 in [reference/testing.md](../reference/testing.md).
