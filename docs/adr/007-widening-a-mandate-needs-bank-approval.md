# 007: The mandate code narrows; widening a mandate needs bank approval

Status: accepted (Dec 1, 2026). Extends [ADR 004](004-allowlist-grows-only-by-bank-approval.md) from "adding a
store" to every edit that lets the agent do more.

## Context

The user pastes the mandate code into the chat, so **the agent holds it** (ADR 004). Before this ADR,
[mandate.md](../features/mandate.md) §3 said "Edit on `/m/{id}/edit` with the code". That lets the agent (or a
prompt injection that reaches it) raise its own caps, remove a cap, extend the expiry, or add a store through the edit
form instead of the store-request flow. The one approval the agent doesn't have is the user's bank app. Stories:
US-05, US-09 ([user stories](../user-stories.md)).

## Decision

An edit on `/m/{id}/edit` always needs the mandate code. Then:

- **Narrowing applies at once with the code alone**: lower `per_purchase` or a period cap, add a cap where there was
  none, remove stores, move the expiry earlier. **Revoking** also needs only the code. Narrowing can only reduce what
  the agent may ask for, so an agent doing it on its own harms nobody.
- **Widening needs the creating browser and a $0.01 CoDi push to the mandate's bound phone**, paid in the bank app,
  from the platform key, concept `Cambio reglas AR2P`. The browser check (the HttpOnly owner cookie whose hash is on
  the mandate) means the agent can't even start a widening push and then talk the user into paying an unexplained
  $0.01. The waiting page lists the proposed rules next to the current ones. Widening is any of: a higher `per_purchase`; a higher period cap; removing a period
  cap (`null` = no limit); adding a store; a later `expires_at`. One push covers the whole edit; an edit that mixes
  narrowing and widening is a widening.
- The proposed rules are stored with the push (`Approvals.proposed`) together with the mandate `version` they were
  made against. When the push is paid (webhook or `GET /transaction/{id}`), they're applied only if the mandate is
  still `ACTIVE` and still at that `version`; otherwise nothing changes and the page asks the user to edit again.
  Applying re-signs the JWS and bumps `version`.
- Wrong codes count against two counters: the MCP server's (per pasted prefix) and one per mandate, so varying the
  prefix doesn't dodge it. 5 wrong in the window lock edits for the rest of it. Argon2 always runs (no timing hint
  about the prefix). **Revoke ignores the lock** (a correct code still revokes): otherwise whoever holds the mandate
  id could keep the owner from revoking by spamming wrong codes, and revoking can only narrow.

The rule lives in one pure function, `widens(old, new)` in `services/mandate_web/src/ar2p_mandate_web/rules.py`.

## Alternatives

| Option | Why not |
|--------|---------|
| The code alone may change anything (the original plan) | The agent holds the code: it could widen its own mandate, which ADR 004 rejected for stores. |
| Every edit needs the bank push, narrowing too | Costs $0.01 and 30 s to *lower* a cap, which users should be able to do instantly when they're worried. Narrowing can't hurt them. |
| A browser session cookie from creation instead of the code | Ties edits to one device and proves nothing about who's at the keyboard; the agent could also be driving a browser. |
| Passkey (WebAuthn) on edit | The right long-term answer (P2, S19, as in ADR 004): free per edit, user-present. Needs enrollment at creation. |

## Consequences

- $0.01 per widening edit, not refunded; the edit page says so before submit.
- Widening only works from the browser that created the mandate (a lost or cleared cookie means narrowing and
  revoking still work, widening needs a new mandate). Accepted until passkeys (S19).
- A widening whose push expires changes nothing; the user can submit again (rate limits: 6 platform pushes per phone
  per Mexico City day, 10 per IP per hour).
- A third platform push concept, `Cambio reglas AR2P` (ASCII, ≤ 40 chars); open question Q-CHANGE-CONCEPT.
- Tests: `services/mandate_web/tests/test_web_edit_store.py` (`test_the_code_alone_cannot_widen` for each widening
  kind, `test_widens_is_exhaustive`, stale edit, redelivered webhook).
