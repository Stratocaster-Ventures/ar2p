# 004: The merchant allowlist grows only by approval in the bank app

Status: accepted (Dec 1, 2026). The maintainer approved the $0.01-per-store cost.

## Context

A spending mandate limits what an agent may *ask* for: caps, a bound phone and a merchant allowlist
(`merchants.allow`, [protocol](../features/protocol.md) §3.2). The evaluation refuses a store that isn't on the
list with `MERCHANT_NOT_ALLOWED`. Users discover new stores in the chat, so the agent needs a way to get a store
added without leaving the user stuck, and without being able to widen its own limits.

The constraint that decides it: **the user pasted the mandate code into the chat, so the agent holds it.** Anything
the code alone unlocks, the agent can do by itself, including when a product page or store content carries a prompt
injection. The one approval the agent doesn't have is the user's bank app.

Stories: US-07, US-08, US-09, US-10, US-11 ([user stories](../user-stories.md)). Feature docs:
[mandate](../features/mandate.md) §4, [MCP server](../features/mcp-server.md) §4.

## Decision

- The agent can **request** a store, never add it. `request_store_access {store_id, mandate_code}` creates a pending
  store request (24 h TTL) and returns a link to the mandate web page.
- On `/m/{id}/stores/add?req=…` the user sees the store's name and URL. "Aprobar" sends a **$0.01 CoDi push to the
  mandate's bound phone** from the platform's own Pey key, concept "Agregar tienda AR2P".
- Only when that push is paid (webhook or `GET /transaction/{id}`) does the platform add the store to
  `merchants.allow`, re-sign the mandate (new JWS, `version` + 1) and mark the request `APPROVED`.
- Decline or expiry ends the request (`DECLINED` / `EXPIRED`); the allowlist doesn't change.
- The mandate schema doesn't change: `merchants.allow` already exists. Only platform behavior does.

## Alternatives

| Option | Why not |
|--------|---------|
| The agent adds the store with the mandate code | Rejected. The agent holds the code, so this lets the agent widen its own limits, and a prompt injection can do the same. |
| The mandate code plus a web form | Rejected for the same reason: the agent has the code and can fill the form (or fetch the URL itself). A page click proves nothing about who clicked. |
| Passkey (WebAuthn) on the mandate page | Good fit, no cost per store. P2 (S19); it needs passkey enrollment at mandate creation. Revisit then. |
| OAuth-bound mandate (no code in chat) | P2 (S20). Even with OAuth, the agent holds the token, so a user-present step is still needed for changes. |

## Consequences

- **$0.01 per added store, not refunded.** The UI says so before the push, as for phone verification.
- About 30 s of user time per store (open the link, tap Aprobar, approve in the bank app).
- Push spam is bounded: at most 3 pending requests per mandate per day, and at most 3 pushes per request. Anyone
  holding the link (the agent included) can trigger a push, but only the phone owner can pay it.
- The platform key now sends two kinds of $0.01 push: phone verification and store approval. This amends
  [ADR 002](002-each-merchant-uses-its-own-pey-key.md) ("used only for the phone-verification push"). It also
  relies on a platform key separate from any store's key, which Pey allows (Q-PEY-KEYS, answered Dec 2, 2026).
- Re-signing changes the mandate JWS. Purchase authorizations already issued stay valid until their own `exp`
  (≤ 600 s); new ones carry the new mandate version.
- The MCP server `instructions` change: when a store isn't allowed, ask the user whether to add it and give the link;
  don't call `pay_with_codi` again until `get_spending_rules` shows the store allowed; never claim to have added it.
