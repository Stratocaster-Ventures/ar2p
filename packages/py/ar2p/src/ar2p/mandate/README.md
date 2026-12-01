# `ar2p.mandate`: spending mandate engine

Implements the platform side of `OPEN_PROTOCOL.md` §3 (planning pack): decide whether an agent may *ask* for a
payment, and account for what it has asked for. It never moves money; the payer's bank approval still does.

| Module | What |
|--------|------|
| `engine.py` | `evaluate(mandate, ledger, request, now) -> Decision`: the §3.6 checks, pure, time injected |
| `spends.py` | `SpendStore`: RESERVED → CONFIRMED / RELEASED, with `InMemorySpendStore` and `DynamoSpendStore` |
| `codes.py` | Mandate codes `MDT-XXXX-XXXX`: generate, Argon2id hash + 4-char lookup prefix, constant-time verify |

## How a purchase is checked (`pay_with_codi`, MCP_SERVER.md §6)

```python
m = lookup_by_prefix(code_prefix(code))  # Mandates GSI on codePrefix (not in this package)
mandate = m.rules if m and verify_code(code, m.code_hash) else None
req = PurchaseRequest(
    merchant=co.handler_id, handler="dev.ar2p.codi_push", amount=co.total, currency=co.currency
)
d = evaluate(mandate, spends.entries(mandate.id) if mandate else [], req, now)  # first failing check wins
if d.allow:
    d = spends.reserve(mandate, charge_id, req.merchant, req.amount, now, expires_at)  # atomic cap re-check
# ... then the push; on `completed` spends.confirm(...), on expiry/failure spends.release(...)
```

- **The phone is not an input.** `PurchaseRequest` has no phone field and forbids extra fields, so an injected
  `phone` fails validation instead of being ignored. The payer is whoever the mandate is bound to.
- **Reason codes** are the §3.6 table (`Reason`), pinned by `spec/test-vectors/mandate_eval.json`. Every vector runs
  in `tests/test_mandate_vectors.py`.
- **Periods** are calendar periods in the mandate's `timezone` (America/Mexico_City): local day, ISO week from
  Monday, calendar month. `period_keys(ts, tz)` is the single definition both the engine and the stores use, so a
  spend at 23:59 local (05:59Z next day) lands in the right day.
- **Rate limit:** at most 3 ledger rows (any state) in the 10 minutes before `now`; a 4th request is
  `RATE_LIMITED`. The window is `(now − 10 min, now]`.

## Spend accounting

`evaluate()` reads a snapshot, so two concurrent checkouts can both pass it. `reserve()` closes the race: one
DynamoDB transaction puts the spend row (`attribute_not_exists`) and adds the amount to a counter row per period,
each with `used <= cap − amount`. Concurrent transactions on one counter cancel with `TransactionConflict` and are
retried with jitter; a `ConditionalCheckFailed` on a counter is the cap refusal.

Table `Spends` (PK `mandateId`, SK `sk`):

| `sk` | Attributes |
|------|------------|
| `spend#<spendId>` | `ts`, `merchant`, `amountCentavos`, `state`, `expiresAt`, `periods` (the counter keys it touched) |
| `cap#day#2026-12-06`, `cap#week#2026-W49`, `cap#month#2026-12` | `used`: RESERVED + CONFIRMED centavos |

- `spendId` should be the charge id: `reserve` is idempotent per id (a retry doesn't count twice).
- `release` subtracts from the counters the spend was *reserved* in, not today's.
- Forbidden transitions raise `SpendStateError`: releasing a CONFIRMED spend, confirming or re-reserving a
  RELEASED one. Counters are kept for uncapped periods too, so a later cap edit sees real usage.
- No TTL on the table: CONFIRMED rows are the history. Nothing here releases expired reservations by itself; the
  charge state machine must call `release` on expiry.

## Codes

`generate_code()` returns the code once as a `SecretStr` plus the `prefix` and `hash` to store. `verify_code`
normalizes what users paste (case, spaces, dashes, Crockford look-alikes `O/I/L`) and returns `False` on anything
malformed. Never log a code.

## Not here yet

JWS signing of the mandate and purchase authorization (§3.3, §3.5), the `Mandates` table repository, phone
verification (§3.4), and the wrong-code rate limit (MCP_SERVER.md §2).
