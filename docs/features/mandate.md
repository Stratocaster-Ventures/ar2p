# Spending mandate: engine, codes, spends and store approval

| | |
|---|---|
| **Status** | Shipped (2026-12-08) |
| **Code** | `packages/py/ar2p/src/ar2p/mandate/` (`engine.py`, `spends.py`, `codes.py`, `README.md`); `services/mandate_web/` (pages, flows; [README](../../services/mandate_web/README.md) has routes, state machine and design tokens) |
| **Related** | [protocol.md](protocol.md) §3 (document, signing, evaluation table); [mcp-server.md](mcp-server.md); ADRs [004](../adr/004-allowlist-grows-only-by-bank-approval.md), [007](../adr/007-widening-a-mandate-needs-bank-approval.md), [008](../adr/008-live-pey-outside-prod-only-by-opt-in.md); stories US-02, US-03, US-05, US-06, US-07 to US-11, US-15; Q-MANDATE-CODE-LEN, Q-SPENDS-MODEL, Q-LATE-PAID, Q-PEY-KEYS, Q-STORE-ADD-CONCEPT |

A spending mandate limits which purchase requests an agent may send for a user: per-purchase and per-period caps, a
merchant allowlist, a bound phone and an expiry. It never moves money; the payer's bank approval still does. The
document format and the evaluation table are in [protocol.md](protocol.md) §3.

## 1. Evaluation (`engine.py`)

`evaluate(mandate, ledger, request, now) -> Decision` runs the [protocol.md](protocol.md) §3.6 checks in order, pure,
with time injected. The first failure returns its reason code: `MANDATE_NOT_FOUND`, `MANDATE_NOT_ACTIVE`,
`MANDATE_EXPIRED`, `CURRENCY_MISMATCH`, `MERCHANT_NOT_ALLOWED`, `HANDLER_NOT_ALLOWED`, `OVER_PER_PURCHASE`,
`OVER_PER_DAY`, `OVER_PER_WEEK`, `OVER_PER_MONTH`, `RATE_LIMITED`, else `ALLOW`. These codes are canonical; the
published vectors pin them.

How `pay_with_codi` uses it:

```python
m = lookup_by_prefix(code_prefix(code))  # Mandates GSI on codePrefix (not in this package)
mandate = m.rules if verify_code(code, m.code_hash if m else None) else None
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
- **Periods** are calendar periods in the mandate's `timezone` (America/Mexico_City): local day, ISO week from
  Monday, calendar month. `period_keys(ts, tz)` is the single definition the engine and the stores share, so a spend
  at 23:59 local (05:59Z next day) lands in the right day.
- **Rate limit:** at most 3 ledger rows (any state) in `(now − 10 min, now]`; a 4th request is `RATE_LIMITED`.
  Known limit: checked on the snapshot only, not inside the reserve transaction, so parallel requests can exceed 3 per
  10 minutes by the concurrency level. The caps are still atomic.

## 2. Spend accounting (`spends.py`)

`evaluate()` reads a snapshot, so two concurrent checkouts can both pass it. `reserve()` closes the race: one
DynamoDB transaction puts the spend row (`attribute_not_exists`) and adds the amount to a counter row per period,
each with `used <= cap − amount`. Concurrent transactions on one counter cancel with `TransactionConflict` and are
retried with jitter; a `ConditionalCheckFailed` on a counter is the cap refusal.

Table `Spends` (PK `mandateId`, SK `sk`):

| `sk` | Attributes |
|------|------------|
| `spend#<spendId>` | `ts`, `merchant`, `amountCentavos`, `state`, `expiresAt`, `periods` (the counter keys it touched) |
| `cap#day#2026-12-06`, `cap#week#2026-W49`, `cap#month#2026-12` | `used`: RESERVED + CONFIRMED centavos |

- `spendId` is the charge id, so `reserve` is idempotent per id: a retry doesn't count twice. A reused id with a
  different amount or merchant raises `SpendConflictError`.
- `RESERVED → CONFIRMED` on `completed`; `RESERVED → RELEASED` on expiry or failure. `release` subtracts from the
  counters the spend was *reserved* in, not today's.
- Forbidden transitions raise `SpendStateError`: releasing a CONFIRMED spend, confirming or re-reserving a RELEASED
  one. Counters are kept for uncapped periods too, so a later cap edit sees real usage.
- No TTL on the table: CONFIRMED rows are the history. Nothing here releases expired reservations by itself; the
  caller must call `release` on expiry.

## 3. Mandate codes (`codes.py`) and lifecycle

- `generate_code()` returns the code once (`MDT-XXXX-XXXX`) as a `SecretStr`, plus the 4-char `prefix` (stored in
  clear for lookup) and the Argon2id `hash`. Code length: Q-MANDATE-CODE-LEN.
- `verify_code` normalizes what users paste (case, spaces, dashes, Crockford look-alikes `O/I/L`) and returns `False`
  on anything malformed. On a prefix miss, `verify_code(code, None)` still runs Argon2 against a dummy hash, so an
  unknown prefix and a wrong code take the same time.
- Wrong codes are rate-limited by the callers, not this package: 5 per fixed 15-min window per pasted prefix (MCP
  server and mandate web share the counter), plus per mandate on the web (ADR 007). Never log a code.
- Lifecycle (mandate web, `services/mandate_web/`):
  - `/m/new`: phone, caps (per purchase required; day, week, month optional; each ≥ per purchase), stores from the
    registry, expiry (tomorrow to 90 days, 23:59:59 Mexico City). The page says "Se te cobrará $0.01 para verificar tu
    número. Este cobro no se reembolsa." and needs a consent checkbox. Submit creates the mandate
    `PENDING_VERIFICATION` and sends a $0.01 push to the entered phone from the platform key (concept "Verificacion
    AR2P", [protocol.md](protocol.md) §3.4). A double submit (same form `nonce`) is one mandate and one push.
    If Pey refuses the push, the page asks the user to check the number. If our own live guard refuses it outside
    prod (not the test phone, or above the live cap), the page says this environment only charges $0.01 to an
    authorized test number and that nothing was charged.
  - Paid (webhook or `GET /transaction/{id}`) → `ACTIVE`, `payer.verified_at` set, JWS signed, `version` + 1. Unpaid
    after 10 min → the page offers another push (max 3).
  - The **code is generated when it's revealed**, once, by a POST from the browser that created the mandate (an
    HttpOnly owner cookie whose hash is on the row). Before that the row has no `codePrefix`, so the MCP server can't
    find it. A second reveal is refused (410); a lost code means a new mandate (Q-CODE-LOST).
  - `GET /m/privacidad`: the aviso de privacidad (Reglas §16, LFPDPPP), linked from every page's footer and from the MCP
    server's instructions. Who answers ARCO requests is deploy config (`-c privacyResponsible=… -c privacyContact=…`),
    required for prod.
  - `GET /`: the landing page, written for Shopify store owners in Mexico first, with its own dark layout (not
    `base.html`). The hero leads with the shift ("Tu tienda Shopify, lista para agentes de IA."; any UCP-compatible
    agent can already buy, the shopper pays with CoDi in their bank app without a card, the order marks itself paid)
    with "Pide tu enlace de instalación" (a `mailto:` to the maintainer, who generates the per-store install link) and
    "Conecta el servidor MCP" (→ `#abierto`). Under the hero, one checkout and two ways for agents: "Tu checkout" (Pagar con
    CoDi on the store's Shopify checkout works on its own, and an agent that only builds the cart lands there, spike
    S19); "Cualquier agente UCP" (the open tier: with nothing installed, the agent asks for the CoDi request; the
    merchant opts in, with caps and limits); "Agente con reglas AR2P" (spending rules and in-chat payment). Its visual
    is one story on one clock: a QR assembles on a phone, becomes a CoDi request, is approved, and the Shopify order
    row flips from Pendiente to Pagado on the same beat. Then: setup in five steps (the last, Hazte visible para agentes) next to a mock of the app's
    Configuración inicial; orders marked paid with the Tienda ↔ pey webhook log (a repeated webhook is ignored, an
    unapproved request expires with no charge); AI agents buying through UCP/MCP, with real screenshots of the pay
    widget; Tus clientes (bank approval, server-side spending rules, a refused purchase, a real screenshot of the
    rules page, and "¿Compras con un agente? Crea tus reglas" → `/m/new`); and Abierto with the MCP server URL
    (`MCP_URL`, else `https://{PLATFORM_HOST}/mcp`) and a Copiar button (the URL is selectable text without JS).
    When `pey-mode` is `double` paid examples say "Simulado · sin dinero real" and the hero and closing say "Demo:
    pagos simulados, sin dinero real"; otherwise paid examples say "Ejemplo". CSS and JS are `static/landing.css` and
    `static/landing.js` (the CSP allows no inline style or script); fonts (Geist, Geist Mono; OFL) and images
    (`static/img/*.webp`) are self-hosted. Under reduced motion the hero shows the approved, paid state without
    animation. Below the hero, a 25 s demo loop (`static/video/ar2p-sizzle-720.mp4`, ~3 MB so the Lambda response
    stays under its 6 MB cap after base64; served with range requests for Safari; CSP `media-src 'self'`) plays
    muted only while on screen and never under reduced motion; its caption says the payments are simulated.
    Source: `docs/video/sizzle/` in the hackathon workspace. The footer draws a mosaic of squares on a canvas; on
    screen some settle into a decorative QR-like block (finder squares plus seeded modules, no format bits, so it
    encodes nothing). Screenshots: `docs/features/img/landing/`.
  - `GET /m/pey-mode` → `{"pey": "off" | "double" | "live"}`: which Pey the stage talks to, nothing else.
    `scripts/dev_agent_run.py` checks it before creating a mandate, so it never pushes on a live stage.
  - Edit on `/m/{id}/edit` with the code: §5. Revoke with the code → `REVOKED` (final). `expires_at` passed → treated
    as expired everywhere (no sweeper flips the row yet). Every change re-signs the JWS and bumps `version`.

## 4. Store approval: the allowlist grows only by bank approval

Decision and alternatives: [ADR 004](../adr/004-allowlist-grows-only-by-bank-approval.md). Why: the agent holds the
mandate code, so the code alone can't be what adds a store. The approval the agent doesn't have is the user's bank
app.

### 4.1 Requests

A **store request** asks to add one store (a `Merchants` row, by `store_id` = handler id) to one mandate's
`merchants.allow`. It's created by the MCP tool `request_store_access` ([mcp-server.md](mcp-server.md) §4) and stored
in `StoreRequests` ([architecture.md](../architecture.md) §6).

```mermaid
stateDiagram-v2
  [*] --> PENDING: request_store_access
  PENDING --> PUSH_SENT: user taps "Aprobar" (POST /codi/pn $0.01)
  PUSH_SENT --> APPROVED: push paid (webhook or GET /transaction/{id})
  PUSH_SENT --> PENDING: push expired unpaid (may tap Aprobar again, max 3 pushes)
  PENDING --> DECLINED: user taps "Rechazar"
  PUSH_SENT --> DECLINED: user taps "Rechazar"
  PENDING --> EXPIRED: 24 h TTL
  PUSH_SENT --> EXPIRED: 24 h TTL and last push unpaid
  APPROVED --> [*]
  DECLINED --> [*]
  EXPIRED --> [*]
```

Rules:

- **Idempotent create.** For the same mandate and store, `request_store_access` returns the existing `PENDING` or
  `PUSH_SENT` request (same `request_id` and `url`) instead of creating a new one.
- **Already allowed.** If the store is already in `merchants.allow`, no request is created; the tool says so.
- **Rate limit.** At most 3 requests created per mandate per day (Mexico City day); a 4th returns `RATE_LIMITED`.
  Returning an existing request doesn't count.
- **Push limit.** At most 3 approval pushes per request, and a new push only after the previous one expired unpaid.
- **Only known stores.** `store_id` must be a `Merchants` row that advertises `dev.ar2p.codi_push`; an unknown id
  returns `STORE_UNKNOWN`. The agent can't add an arbitrary URL.
- **Mandate must be usable.** `MANDATE_NOT_FOUND`, `MANDATE_NOT_ACTIVE` and `MANDATE_EXPIRED` refuse as in §1.
- **Unguessable id.** `requestId` is random (≥ 128 bits). The page shows the store and the masked phone, nothing else.

### 4.2 The approval page `/m/{id}/stores/add?req=…`

- Shows the store's name and URL, the masked phone (`55******78`), and in Spanish: what approving does, and that
  "Se te cobrará $0.01 para confirmar. Este cobro no se reembolsa."
- **Aprobar**: the platform sends `POST /codi/pn` for $0.01 to the **mandate's bound phone** (decrypted from the
  mandate, never from the request) from the platform's own Pey key, concept "Agregar tienda AR2P", a `numRef` from the
  platform counter, and `metadata.chargeId` = the request id. The page then shows "Revisa tu celular" and polls.
- **Rechazar**: the request becomes `DECLINED`. No push.
- Opening the page or tapping Aprobar is not the consent; anyone with the link can do that. Paying the push in the
  bank app is.

### 4.3 On payment

When the push is paid (Pey `codi.pn.payment_received` on the platform webhook, or `GET /transaction/{id}` returns
`PAID`), in one conditional update on the mandate's `version`:

1. Check the payment matches the request's current push (`transactionId`, amount 0.01).
2. Add `{id, name, profile}` from the `Merchants` row to `merchants.allow`.
3. Re-sign the mandate (new JWS), `version` + 1.
4. Mark the request `APPROVED`.

Redelivered webhooks and concurrent polls are deduped (`webhook-id`, then the request's state). Two store approvals
for one mandate landing at once both apply: the loser of the `version` condition re-reads and retries.

## 5. Editing: the code narrows, the bank widens

Decision: [ADR 007](../adr/007-widening-a-mandate-needs-bank-approval.md). Every edit needs the mandate code (checked
with the MCP server's wrong-code lock). Then `widens(old, new)` decides:

| Edit | Needs |
|------|-------|
| Lower `per_purchase` or a period cap, add a cap, remove a store, earlier expiry | Code only; applied at once |
| Revoke | Code only |
| Higher `per_purchase` or period cap, remove a cap, add a store, later expiry (any one of them) | Code **and** the creating browser (owner cookie) **and** a $0.01 push "Cambio reglas AR2P" to the bound phone, paid in the bank app; the waiting page shows the proposed vs current rules |

The proposed rules are kept with the push and applied when it's paid, only if the mandate is still `ACTIVE` and at the
same `version`; otherwise nothing changes ("Tus reglas cambiaron mientras esperábamos tu aprobación"). Adding a store
through the edit form is a widening like any other; the store-request flow (§4) is the agent-initiated path.

## Edge cases

- **Agent claims it added a store.** It can't; the server `instructions` forbid the claim, and `get_spending_rules` is
  the only truth.
- **Agent loops `request_store_access`.** Same request returned; new ones capped at 3 per mandate per day.
- **Agent opens the link and taps Aprobar itself.** A push goes to the user's phone; nothing changes unless the user
  pays it. Bounded by 3 pushes per request.
- **Malicious store requested via prompt injection.** Only registry stores can be requested, and the page and bank
  prompt name what's being approved. The push concept is fixed text; whether to add a store short name is
  Q-STORE-ADD-CONCEPT.
- **Late payment** (push paid after the request `EXPIRED`): money proves bank approval, so the store is added unless
  the request was `DECLINED`. Paid after `DECLINED`: not added, logged for follow-up; the $0.01 isn't refunded.
- **Mandate revoked or expired while a request is pending:** the request can't be approved; payment is logged, the
  allowlist isn't touched.
- **Platform webhook delivery lost:** the page's poll of `GET /transaction/{id}` settles it. There is no
  sweeper yet: if the tab is closed too, the request stays `PUSH_SENT` (Q-APPROVAL-SWEEPER). (The platform key does have its own webhook: Q-PEY-KEYS, answered Dec 2.)
- **Purchase authorizations already issued** stay valid until their own `exp` (≤ 600 s); they don't depend on the
  allowlist change.

## Tests

- PR #6: `test_mandate_engine.py` (every evaluation row), `test_mandate_vectors.py` (all shared vectors),
  `test_mandate_spends.py` (reserve/confirm/release, idempotency, concurrency on one counter), `test_mandate_codes.py`.
- Mandate web (`services/mandate_web/tests/`): `test_web_create.py` (create → verify → code once, double submit,
  webhook twice, bad signature/amount, webhook before the create response, guards, CSRF, rate limits, headers, no
  phone in logs), `test_web_edit_store.py` (narrow, every widening kind refused without the bank, stale edit, wrong
  code lock, revoke, store approve/decline/late payment/expiry/retries, two approvals landing), `test_web_dynamo.py`
  (repos on memory and DynamoDB Local; the MCP reader reads what the web writes), `test_web_landing.py` (`/`: CTA,
  MCP URL from config, demo labels only against a Pey double, no inline style or script for the CSP). E2E: `scripts/mandate_web_e2e.py`.
- Store approval (planned list, now covered as above): create twice → one request; 4th request in a day → `RATE_LIMITED`; unknown store →
  `STORE_UNKNOWN`; paid webhook delivered twice → one allowlist entry and one `version` bump; decline then late
  payment → not added; two approvals racing on one mandate → both stores present; no Pey call on any refusal.
- End to end: E6 to E9 and E13 in [reference/testing.md](../reference/testing.md).
