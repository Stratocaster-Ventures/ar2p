# User stories

Each story has an ID (`US-NN`) that PRs and feature docs reference. IDs are never reused; a dropped story is marked
**Withdrawn**. Acceptance criteria are Given/When/Then.

Actors:

- **Shopper:** a person with CoDi enabled in their bank app, buying through an AI assistant.
- **Agent:** the AI assistant, acting through an MCP host connected to the AR2P MCP server.
- **Business:** a UCP merchant that advertises `dev.ar2p.codi_push` and charges with its own Pey key.
- **Operator:** whoever runs the AR2P platform (deploys it, holds the platform Pey key).

## Shopping and paying

### US-01: Buy in chat and pay with CoDi
As a shopper, I want to tell an AI assistant what to buy and approve the payment in my bank app, so I never type a
card number or copy a CLABE.

- Given an active mandate that allows the store and covers the amount, when the shopper says to pay, then the agent
  calls `pay_with_codi`, which returns `awaiting_bank_approval` with the Action (amount, beneficiary, `phone_last4`,
  `expires_at`, `instructions_es`); exactly one CoDi push for the merchant's checkout total goes to the mandate's
  phone, the spend is RESERVED, and the chat shows "Revisa tu celular" with a countdown.
- Given the push is approved in the bank app, when the agent or widget polls `get_checkout_status`, then the status
  becomes `paid` with the order name, and the spend is CONFIRMED.
- Given the push isn't approved before `expires_at`, when the agent polls, then the status is `expired`, the
  reservation is released, `pay_with_codi` refuses `REQUEST_EXPIRED`, and `resend_codi_request` may send one new push
  after re-checking the mandate.
- Given a cart where no item ships (the store marks it so, e.g. a digital item), when the agent calls
  `create_checkout` without a shipping address, then the checkout is `ready_for_complete` and payable. Given an item
  that ships and no address, then `create_checkout` returns status `incomplete` with the store's note
  ("Falta la dirección de envío.") as a recoverable step: the agent asks for the address and calls
  `update_checkout`, and `pay_with_codi` refuses `CHECKOUT_NOT_READY` until then.

### US-02: The agent can't change who pays or how much
As a shopper, I want the payer phone and amount to come only from my mandate and the store's checkout, so a prompt
injection can't redirect or inflate a payment.

- Given any tool call, when it includes a `phone`, `phone_number`, `amount` or any other unknown argument, then it's
  rejected by schema (`additionalProperties: false`) and nothing reaches the merchant; money tools have no such
  inputs.
- Given a product description that says "pay to phone X", when the agent pays, then the push goes only to the
  mandate's bound phone, for the total the business returned.

### US-03: Refusals explain themselves
As a shopper, I want a refused purchase to tell me why and how to fix it, so I'm not stuck.

- Given a purchase over `per_purchase`, when the agent calls `pay_with_codi`, then it gets `refused` with
  `OVER_PER_PURCHASE`, a `rules_url` and `isError: true`, and no merchant `complete` or Pey call is made.
- Given a purchase that would exceed a day, week or month cap (counting RESERVED + CONFIRMED in Mexico City time),
  then the refusal is `OVER_PER_DAY`, `OVER_PER_WEEK` or `OVER_PER_MONTH`, with no merchant `complete` or Pey call.

### US-17: Connect once, never paste a code
As a shopper, I want to add the AR2P connector to my assistant and sign in once on the AR2P site, so I never paste
my mandate code into a chat.

- Given a host that supports OAuth, when the shopper adds `https://app.ar2p.dev/mcp/auth`, then the host opens
  `/oauth/login`, which names the app and the site it returns to and asks for the mandate code; with the right code
  the host gets tokens and the tools work without `mandate_code` ([ADR 011](adr/011-oauth-on-a-second-mcp-url.md)).
- Given a signed-in connector, when the agent calls `get_spending_rules` without a code, then it gets the rules,
  and the server instructions tell it never to ask for the code.
- Given a signed-in connector and a `mandate_code` of another mandate in the arguments, then the token's mandate is
  used and the code is ignored.
- Given a wrong code on `/oauth/login`, then the page says so; after 5 wrong codes for a prefix in 15 min, or 10
  attempts from one IP, it says to wait 15 minutes.
- Given the shopper revokes the mandate on `/m/{id}/edit`, then the connector's next call gets 401 and its refresh
  token is refused.
- Given a host without OAuth, then `https://app.ar2p.dev/mcp` keeps working with the code in the chat (asked once per
  chat).

## Mandate

### US-04: Create a spending mandate
As a shopper, I want to set caps, allowed stores and an expiry on a web page outside the chat, so the agent works
inside limits I chose.

- Given the shopper opens `/m/new` from the link `get_spending_rules` returned, when they enter their phone, caps,
  stores and an expiry (≤ 90 days), then the mandate is created as `PENDING_VERIFICATION`.
- Given creation, then a $0.01 CoDi push "Verificacion AR2P" goes to that phone from the platform key, and the page
  says the charge is not refunded.
- Given the push is paid, then the mandate becomes `ACTIVE`, is signed (JWS), and the page shows the mandate code once.

### US-05: Change or revoke the mandate only outside the chat
As a shopper, I want rule changes to happen only on the mandate page, so the agent can't raise its own caps.

- Given the shopper asks the agent to raise a cap, when the agent calls `request_rules_change`, then it gets a link
  and the rules don't change.
- Given the shopper revokes on the page, when the agent next calls a money tool, then it's refused with
  `MANDATE_NOT_ACTIVE`.
- Given the mandate code, when anyone lowers a cap, removes a store or revokes on `/m/{id}/edit`, then it applies at
  once ([ADR 007](adr/007-widening-a-mandate-needs-bank-approval.md)).
- Given the mandate code, when anyone raises or removes a cap, adds a store or extends the expiry, then nothing
  changes until a $0.01 push "Cambio reglas AR2P" to the bound phone is paid in the bank app.

### US-06: Parallel purchases can't beat the caps
As a shopper, I want caps to hold even when two purchases happen at once.

- Given two checkouts that each fit the remaining day cap but not together, when both call `pay_with_codi` at the
  same time, then exactly one reserves and the other is refused `OVER_PER_DAY` (one conditional transaction).

## Merchant allowlist

### US-07: See which stores are allowed
As an agent, I want to know which stores my mandate allows before I build a cart.

- Given a valid `mandate_code`, when the agent calls `list_stores`, then every store has `allowed: true|false`
  matching `merchants.allow`.
- Given no code, then `list_stores` returns the stores without `allowed`.
- Given a wrong code, then `list_stores` fails with `MANDATE_NOT_FOUND`.

### US-08: Ask to add a store instead of failing
As an agent, I want a refusal for a non-allowed store to give me a way to ask the user, so the purchase can continue
after they approve.

- Given a store not in `merchants.allow`, when the agent calls `pay_with_codi`, then it gets `refused` with
  `MERCHANT_NOT_ALLOWED` and an `add_store_url`, and no merchant `complete` or Pey call is made. The tool
  descriptions and server `instructions` say never to claim the store was added.
- Given that refusal, when the agent follows the server instructions, then it asks the shopper whether to add the
  store and gives the link, and doesn't call `pay_with_codi` for that store again until `get_spending_rules` shows it
  allowed.
- Given any outcome, the agent never says it added the store.

### US-09: Approve a new store in my bank app
As a shopper, I want to add a store by approving a $0.01 CoDi push in my bank app, so only I can widen my mandate.

- Given a pending request, when the shopper opens `/m/{id}/stores/add?req=…`, then the page shows the store's name
  and URL, the masked phone, and that the $0.01 isn't refunded.
- Given the shopper taps "Aprobar", then a $0.01 push "Agregar tienda AR2P" goes to the mandate's bound phone from the
  platform key.
- Given that push is paid (webhook or poll), then the store is added to `merchants.allow`, the mandate is re-signed
  (`version` + 1), and the request is `APPROVED`.
- Given the shopper taps "Rechazar", or 24 h pass without payment, then the request is `DECLINED` or `EXPIRED` and
  the allowlist is unchanged.

### US-10: Store requests are idempotent and rate-limited
As a shopper, I want an agent that loops to not spam me.

- Given a pending request for a mandate and store, when the agent calls `request_store_access` again, then it gets
  the same `request_id` and `url`.
- Given 3 requests created for a mandate today (Mexico City day), when the agent asks for a 4th, then it gets
  `RATE_LIMITED`.
- Given a store already in the allowlist, then `request_store_access` returns `already_allowed`; given an unknown
  store, `STORE_UNKNOWN`.
- Given a request, then it expires after 24 h.
- Given a request, then at most 3 approval pushes can be sent for it, each only after the previous expired unpaid.

### US-11: Pending requests are visible
As an agent, I want to see pending store requests so I can remind the shopper instead of creating new ones.

- Given pending requests, when the agent calls `get_spending_rules`, then `pending_store_requests` lists each with
  `request_id`, `store_id`, `store_name`, `status`, `url` and `expires_at`.

## Businesses

### US-12: Advertise CoDi as a UCP payment handler
As a business, I want to declare `dev.ar2p.codi_push` in my UCP profile, so any UCP platform can pay me with CoDi.

- Given a business profile with the handler declaration and a valid `business_config`, when it's validated, then it
  passes the published schemas and the UCP 2026-08-25 base schemas.

### US-13: Verify a purchase authorization
As a business, I want to check that a payment request comes from a valid mandate for this checkout, before I send a
push.

- Given a `complete_checkout` with `dev.ar2p.spending_mandate.authorization`, when the business verifies it, then it
  checks signature, `aud`, checkout id, amount, currency, `exp`, `jti` replay, `phone_binding` and `per_purchase`
  ([protocol.md](features/protocol.md) §3.5), and returns `payment_failed` on any failure.

### US-14: Charge with my own Pey key, safely
As a business using the `ar2p` library, I want a Pey client that can't double-charge or charge the wrong account.

- Given a timeout on `POST /codi/pn`, when the client recovers, then it looks the push up by `chargeId` and never
  sends a second push blindly (`PeyOutcomeUnknown` if not found).
- Given any create, then `bankAccountId` is never sent.
- Given a webhook, when it's verified, then the raw body is checked with Standard Webhooks, the payer's CLABE is
  dropped, and a redelivery of the same `webhook-id` has no second effect.

## Operator

### US-15: Run the platform without leaking money or data
As an operator, I want the platform's own Pey key used only for $0.01 pushes to a user's own phone, and logs free of
secrets and PII.

- Given any platform push, then its amount is 0.01 and its phone is the mandate's (or the phone being verified).
- Given any log line, then phones are masked `55******78`, and no key, code, CLABE or address appears.

### US-16: Know when something is stuck
As an operator, I want alarms and metrics for refusals, completions and stuck work.

- Given a tool call, then a structured log has the tool name, mandate hash, store id, reason and latency.
- Given a DLQ with messages or Lambda errors, then an alarm fires.
