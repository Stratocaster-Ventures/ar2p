# 006: One live payment request per checkout, claimed before anything is sent

Status: proposed (Dec 1, 2026, PR feat/mcp-p0-tools). Numbered 006 because the docs branch (#7) already uses 004 and
005; renumber if those land differently.

## Context

`pay_with_codi` is called by a model. Models retry: on a slow answer, on a context reset, or in a loop. Every retry
that reaches the merchant's UCP `complete` can send a CoDi push to the payer's phone. A Lambda can also die between
"merchant sent the push" and "we saved that it did". The tool has no amount or phone input, so a retry can only
repeat the same request, but two pushes for one cart is still a double payment if the user approves both.

## Options

| Option | Trade-off |
|--------|-----------|
| A. Rely on the merchant's UCP `Idempotency-Key` only | Needs a stable key per checkout we don't have without state; concurrent first calls race; trusts every merchant to dedupe. |
| B. Spend reservation as the lock (`spend#<checkoutId>`) | `Spends` is keyed by mandate; a second mandate could pay the same checkout; no place for the Action to replay. |
| **C. An `AgentCheckouts` record per checkout, claimed with a version-conditional write before the reservation and before `complete`** | One more table. Every retry finds the claim and replays the stored Action. |

## Decision

C, plus A as a second layer:

- `create_checkout` writes `AgentCheckouts{checkoutId, storeId, quotedTotal, state=NEW, version}`. Only checkouts
  created through this server can be paid.
- `pay_with_codi` evaluates the mandate, then claims the record (`NEW|FAILED → PAYING`, condition on `version`)
  with a fresh spend id (`<checkoutId>#<attempt>`) and a fresh UCP `Idempotency-Key`. A loser of the race, or any
  later retry, gets the stored Action (`AWAITING`) or `IN_PROGRESS`; it never calls `complete`.
- A `complete` that times out leaves the claim and the reservation in place (`OUTCOME_UNKNOWN`). Only
  `get_checkout_status` reconciles it from the merchant (`GET /checkout-sessions/{id}`); a claim older than 60 s
  whose checkout is still `ready_for_complete` is released as `FAILED`.
- A new request only via `resend_codi_request`, only from `EXPIRED`, with a new attempt, spend id and key.

## Consequences

- At most one push per attempt even with concurrent calls (tested: 5 parallel `pay_with_codi` → 1 `complete`).
- A `complete` that landed after the 60 s lease (never seen in practice; Lambda times out at 28 s) could leave a
  push out with its reservation released; the merchant still completes the order and we confirm late (Q-LATE-PAID).
- The table has a 30-day TTL; spend history lives in `Spends`.
