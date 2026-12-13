# Architecture

AR2P is the platform side of agentic CoDi payments: an MCP server agents talk to, a mandate web app users talk to,
and a Python library that any store or platform can use (a TS SDK is on the [Roadmap](../README.md#roadmap)). Stores
are reached only over the public protocol (UCP REST plus `dev.ar2p.codi_push`). A Shopify app, AR2P Checkout,
consumes this library and is one such store; it lives in its own repo and this repo never depends on it. Terms:
[glossary.md](glossary.md).

Protocol details are in [features/protocol.md](features/protocol.md); decisions in [adr/](adr/).

## 1. Repo layout

```
packages/py/ar2p/        pip package: Pey client, money/phone, mandate engine, webhooks
services/mcp/            MCP server (Lambda)
services/mandate_web/    mandate pages + platform Pey webhook (Lambda, server-rendered HTML)
spec/                    handler + mandate JSON Schemas, shared test vectors, pinned pey-openapi.json
tools/pey_sim/           Pey simulator (test double)
infra/                   CDK (Python) stack AR2PPlatform-{stage}
```

**Dependency direction:** apps (such as AR2P Checkout) depend on `ar2p` (the Python package, pinned to a git tag;
later PyPI). Never the reverse. The MCP server talks to every merchant, including that app, the same way.

## 2. Components

```mermaid
flowchart LR
  AG["MCP host<br/>(agent)"]
  subgraph Core["AR2P platform (AWS, CDK)"]
    MCP["MCP server<br/>API GW + Lambda (Py)"]
    MW["Mandate web<br/>API GW + Lambda (Py)"]
    MDB[("DynamoDB<br/>Mandates, Spends, Merchants,<br/>AgentCheckouts, StoreRequests,<br/>RateLimits, Approvals, Events")]
    SCH["Published schemas<br/>ar2p.dev"]
  end
  MER["UCP business<br/>(merchant, own Pey key)"]
  PEY["Pey API<br/>api.pey.mx"]
  BANK["User's bank app<br/>(CoDi request)"]

  AG -->|MCP Streamable HTTP| MCP
  MCP --> MDB
  MW --> MDB
  MCP -->|UCP REST + codi_push| MER
  MER -->|POST /codi/pn| PEY
  MW -->|$0.01 verification / store-approval push| PEY
  PEY -->|push| BANK
  PEY -->|codi.pn.payment_received| MW
```

| Component | Runtime | Responsibility | Doc |
|-----------|---------|----------------|-----|
| MCP server | Lambda (Py) + HTTP API, `mcp>=2.3` stateless Streamable HTTP via Lambda Web Adapter | Agent tools, mandate checks, calls merchant UCP endpoints, MCP Apps widgets; `/mcp` (authless, code in arguments) and `/mcp/auth` (OAuth 2.1 bearer) plus the small authorization server behind it (`/authorize`, `/token`, `/register`, `/revoke`, `/oauth/login`, RFC 8414 and RFC 9728 metadata) | [mcp-server](features/mcp-server.md), [ADR 011](adr/011-oauth-on-a-second-mcp-url.md) |
| Mandate web | Lambda (Py) + HTTP API, server-rendered HTML | Create, edit, revoke mandates; phone verification and store approval by $0.01 CoDi request; shows the mandate code | [mandate](features/mandate.md) |
| `ar2p` Py lib | library | Pey client, Standard Webhooks verify, mandate engine, handler models, money and phone utils | [pey-client](features/pey-client.md), [webhooks](features/webhooks.md), [mandate](features/mandate.md) |
| `@ar2p/sdk` | library (TS) | Schema types and validators, mandate evaluator, UCP + codi_push client | [protocol](features/protocol.md) §5 |
| Published schemas | static files | Handler, mandate and extension JSON Schemas under `dev.ar2p` | [protocol](features/protocol.md) §2 |

## 3. Credentials

- **Each merchant uses its own Pey key** and is paid into its own account; `bankAccountId` is never sent
  ([ADR 002](adr/002-each-merchant-uses-its-own-pey-key.md)).
- **The platform has its own Pey key**, used only for $0.01 pushes to the user's own phone: phone verification and
  store approval ([ADR 004](adr/004-allowlist-grows-only-by-bank-approval.md)). It should be separate from any store's
  key, since Pey allows one webhook per key. One account can hold several keys (Q-PEY-KEYS, answered Dec 2), so the
  platform key has its own webhook (`/webhooks/pey/platform`); the pages still poll `GET /transaction/{id}` as a backup.
  Live Pey outside prod only by explicit opt-in ([ADR 008](adr/008-live-pey-outside-prod-only-by-opt-in.md)).
- **Connector sign-in (OAuth 2.1, [ADR 011](adr/011-oauth-on-a-second-mcp-url.md)):** on `/mcp/auth` the agent holds
  an opaque bearer token whose subject is the mandate id, never the mandate code. The issuer is `OAUTH_ISSUER`
  (`https://<custom domain>`, else the execute-api host); tokens and codes are stored only as SHA-256 hashes.
- Secrets at rest: platform key in Secrets Manager `/{stage}/ar2p/pey-api-key`; encrypted DynamoDB attributes use a
  KMS CMK per stage. Locally the key is read from `PEY_API_KEY` and never printed.

## 4. Flows

### 4.1 Agent path

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant AG as MCP host (agent)
  participant MCP as MCP server (AR2P)
  participant MER as UCP business (merchant)
  participant PEY as Pey API
  participant BK as Bank app
  U->>AG: "Buy the black hoodie M, ship to Zapopan"
  AG->>MCP: search_products / create_checkout
  MCP->>MER: POST /catalog/search ; POST /checkout-sessions
  MER-->>MCP: checkout {status: ready_for_complete, totals, payment_handlers: codi_push}
  MCP-->>AG: cart widget (total $649.00)
  U->>AG: "Pay with CoDi"
  AG->>MCP: pay_with_codi(checkout_id, mandate_code)
  MCP->>MCP: evaluate mandate (cap/period/allowlist/expiry), refuse if over; reserve spend
  MCP->>MER: POST /checkout-sessions/{id}/complete {payment.instruments:[codi_push{phone}], mandate JWS}
  MER->>MER: verify mandate signature + amount + merchant
  MER->>PEY: POST /codi/pn (numRef = checkout ref)
  MER-->>MCP: {status: complete_in_progress, actions: {dev.ar2p.codi_approval.await_bank_approval: [...]}}
  MCP-->>AG: widget "Revisa tu celular" + countdown
  PEY->>BK: push
  U->>BK: Pagar
  PEY-->>MER: codi.pn.payment_received
  MER->>MER: complete the order
  AG->>MCP: get_checkout_status (widget polls via host)
  MCP->>MER: GET /checkout-sessions/{id}
  MER-->>MCP: {status: completed, order: {id, name: "#1042"}}
  MCP-->>AG: "Pagado ✓ Pedido #1042"
  MCP->>MCP: spend CONFIRMED
```

### 4.1a Connecting a host with OAuth (`/mcp/auth`)

```mermaid
sequenceDiagram
  participant H as MCP host
  participant B as Browser
  participant MCP as MCP server (AS + RS)
  participant DB as OAuthGrants / Mandates
  H->>MCP: POST /mcp/auth (no token)
  MCP-->>H: 401 WWW-Authenticate resource_metadata=…/.well-known/oauth-protected-resource/mcp/auth
  H->>MCP: GET PRM, GET /.well-known/oauth-authorization-server
  H->>MCP: POST /register (DCR), or a CIMD client_id URL
  H->>B: open /authorize (PKCE S256, state, resource=…/mcp/auth)
  B->>MCP: GET /authorize → 302 /oauth/login?tx=…
  B->>MCP: POST /oauth/login (mandate code, CSRF)
  MCP->>DB: Argon2id check + lockout, mandate usable, code#sha256 (5 min)
  MCP-->>B: 303 redirect_uri?code&state&iss
  H->>MCP: POST /token (code_verifier, resource)
  MCP->>DB: conditional delete of the code; at#/rt# (1 h / 30 d)
  H->>MCP: POST /mcp/auth (Bearer) tools/call pay_with_codi {checkout_id}
  MCP->>DB: token → family not revoked → mandate not REVOKED
  Note over MCP: same tools as /mcp; the mandate is the token's subject
```

Refresh tokens rotate; a reused one revokes its family. Revoking the mandate on `/m` turns its tokens into 401s at
the next call. `/mcp` never reads a token.

### 4.2 Mandate creation and phone verification

1. The agent calls `get_spending_rules` with no code, or `request_rules_change`, and returns a link:
   `https://{PLATFORM_HOST}/m/new` (or `/m/{id}/edit`).
2. On the page, the user enters:
   - their CoDi phone
   - caps: per purchase, per day, week and month
   - allowed merchants, from the list of known UCP merchants that advertise `codi_push`
   - an expiry date (max 90 days)
3. The platform sends `POST /codi/pn` for **$0.01** with concept "Verificacion AR2P" from the platform key. The page
   polls. Once it's paid (webhook or `GET /transaction/{id}`), the mandate turns `ACTIVE`.
4. The page shows the **mandate code** once (format `MDT-XXXX-XXXX`, stored only as an Argon2id hash; see
   Q-MANDATE-CODE-LEN). The user pastes it into the chat once. OAuth replaces this later (S20).
5. The platform signs the mandate as a compact JWS (ES256). The public key is in the platform profile. Merchants
   verify the purchase authorization on `complete_checkout` ([protocol](features/protocol.md) §3).

### 4.3 Adding a store to the allowlist

The agent requests, the user approves in the bank app, the platform adds. Full design in
[features/mandate.md](features/mandate.md) §4 and [ADR 004](adr/004-allowlist-grows-only-by-bank-approval.md).

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant AG as MCP host
  participant MCP as MCP server
  participant MW as Mandate web
  participant PEY as Pey API
  participant BK as Bank app
  AG->>MCP: pay_with_codi → refused MERCHANT_NOT_ALLOWED (+ add_store_url)
  AG->>MCP: request_store_access(store_id, mandate_code)
  MCP-->>AG: {request_id, url, message_es}
  AG-->>U: "¿Agregar Tienda X? Abre este enlace"
  U->>MW: open /m/{id}/stores/add?req=…  → "Aprobar"
  MW->>PEY: POST /codi/pn $0.01 to the mandate's phone, "Agregar tienda AR2P"
  PEY->>BK: push
  U->>BK: Pagar
  PEY-->>MW: codi.pn.payment_received (or poll GET /transaction/{id})
  MW->>MW: add store to merchants.allow, re-sign JWS, request APPROVED
  AG->>MCP: get_spending_rules → store allowed → pay_with_codi
```

## 5. Money, phone, references

- **Money.** UCP uses integer minor units; Pey takes a JSON number in MXN. Convert once with `Decimal`:
  `centavos = int((Decimal(s) * 100).quantize(Decimal(1), ROUND_HALF_UP))`. Send Pey `centavos / 100` with 2
  decimals. Never `float`.
  - Reject any currency other than MXN.
  - Reject amounts ≤ 0 or > 1,000,000 MXN (the Pey max for `/codi/pn`).
- **Phone.** Normalize to the 10 national digits Pey requires (`^[0-9]{10}$`): strip spaces and dashes, a leading
  `+52` or `52`, and a legacy `1` after 52. Reject anything else. Store it only where needed (KMS-encrypted), log it
  masked as `55******78`.
- **numRef** (Pey, 1–7 digits). **Always send it**: banks have rejected charges without it. Use an atomic counter per
  Pey key (mod 10^7, skipping 0).
- **concept.** Pey sanitizes it, so build it from ASCII letters, digits and spaces, ≤ 40 chars. Never reconcile by
  concept; use `transactionId` and `metadata`.
- **metadata** sent to Pey: scalars only, no PII. Always includes `chargeId` (the id we look the push up by after a
  timeout; for platform pushes, the verification or store-request id).

## 6. Data model (DynamoDB, on-demand, PITR in prod)

| Table | PK | SK | Key attributes |
|-------|----|----|----------------|
| `Mandates` | `mandateId` (`mdt_…`) | — | `codeHash` (Argon2id), `codePrefix` (first 4 chars, GSI for lookup; absent until the code is revealed), `phoneEnc`†, `phoneMasked`, `ownerHash` (creating browser), `status` (`PENDING_VERIFICATION`/`ACTIVE`/`REVOKED`/`EXPIRED`), `rules` (JSON, [protocol](features/protocol.md) §3.2), `jws`, `version`, `lastApproval`, `createdAt`, `expiresAt`. Written only by the mandate web; the MCP server reads it |
| `Spends` | `mandateId` | `spend#<spendId>` and one counter row per period: `cap#day#2026-12-06`, `cap#week#2026-W49`, `cap#month#2026-12` | spend rows: `ts`, `merchant`, `amountCentavos`, `state` (`RESERVED`/`CONFIRMED`/`RELEASED`), `expiresAt`, `periods`; counter rows: `used` = RESERVED + CONFIRMED centavos, updated in the same transaction as the spend with a `≤ cap` condition (PR #6) |
| `Merchants` | `merchantId` (handler id) | — | `name`, `profileUrl`, `ucpEndpoint`, `handlerId`, `url`, `verified` (written by `scripts/register_merchant.py`; the MCP server may only read it) |
| `AgentCheckouts` | `checkoutId` (the merchant's) | — | one per cart made by `create_checkout`: `doc` (JSON record: store, `quoted_total`, state, attempt, spend id, UCP idempotency key, Action), `version` (conditional writes), `state` (`NEW`/`PAYING`/`AWAITING`/`PAID`/`EXPIRED`/`FAILED`/`CANCELED`), `mandateId` (set at the first claim; sparse GSI `byMandate`), TTL 30 d. MCP server only ([ADR 006](adr/006-one-payment-request-per-checkout.md)) |
| `StoreRequests` | `requestId` (random, 192 bits) | — | `mandateId`, `storeId`, `storeName`, `status` (`PENDING`/`PUSH_SENT`/`APPROVED`/`DECLINED`/`EXPIRED`), `pushCount`, `createdAt`, `expiresAt` (24 h after creation), `ttl` (`expiresAt` + 7 d); GSI `byMandate` (mandateId, createdAt). Also one pointer item per (mandate, store), `requestId = active#<mandateId>#<storeId>` with `current` = the live request id and the same `ttl`, written in the same transaction so creates are idempotent |
| `RateLimits` | `key` (the window is part of the key, e.g. `badcode#<prefix>#<window>`, `pay#<mandateId>#<day>`) | — | `n` (count), `ttl` (window end) |
| `Approvals` | `approvalId` (= Pey `metadata.chargeId`) | — | one per platform $0.01 push: `doc` (`kind` verify/store/change, `status` CLAIMED/SENT/PAID/EXPIRED/FAILED, `txnId`, proposed rules for `change`), `version`, TTL 30 d; plus the item `counter#numref` (platform `numRef` counter). Mandate web only |
| `Events` | `eventKey` (`pey#<webhook-id>`) | — | webhook dedupe lease (`ar2p.webhooks`), TTL 7 d. Mandate web only (platform key webhook) |
| `OAuthGrants` | `pk`: `client#<id>`, `tx#<sha256>`, `code#<sha256>`, `at#<sha256>`, `rt#<sha256>`, `fam#<family>`, `cimdfail#<sha256 of the URL>` | — | `doc` (JSON: the DCR client without secret, the pending authorize request, the code or token with its `family` and `subject` = mandate id), `used` (refresh token spent), `ttl` (tx 10 min, code 5 min, access 1 h, refresh and family 30 d; clients 90 d, refreshed on use; a refused CIMD URL 60 s). Every read checks `ttl` itself. MCP server only ([ADR 011](adr/011-oauth-on-a-second-mcp-url.md)) |

† = KMS envelope-encrypted attribute.

**Spend accounting.**

- A purchase *reserves* its amount before the push (`RESERVED`, expiring with the charge).
- It becomes `CONFIRMED` on `completed`, and `RELEASED` on expiry or failure.
- Period caps count `RESERVED + CONFIRMED` inside the period window, in Mexico City time.
- The reservation is one conditional transaction, so two parallel requests can't both pass a cap.

## 7. Environments and deployment

Optional custom domain: `-c customDomain=<host>` adds a second entry point to the platform API (certificate, API
Gateway custom domain, mapping); `PLATFORM_HOST` is unchanged. See [reference/custom-domain.md](reference/custom-domain.md).

| Stage | Purpose | Pey |
|-------|---------|-----|
| `local` | unit + contract tests, Pey simulator, DynamoDB Local | mock only |
| `dev` | deployed CDK stack | off by default (`NoPey`: every push fails closed). `-c peyLive=true -c codiTestPhone=…`: live, $0.01 and that phone only ([ADR 008](adr/008-live-pey-outside-prod-only-by-opt-in.md)). `-c pey_base_url=https://…`: the simulator behind a tunnel, fake key, phone `0000000001` only ([ADR 009](adr/009-pey-double-on-a-deployed-stage.md)). `-c peySim=true`: the same simulator hosted in the stack (`HostedPeySim`: its own HTTP API, Lambda, SQS delay queue + DLQ, TTL table; tenants `/platform` and `/store`), never on prod ([ADR 010](adr/010-host-the-pey-double-on-lambda.md)) |
| `prod` | public platform | live |

- One AWS account, region `us-east-2` (Q-REGION, decided Dec 1), CLI profile `ar2p`. AWS budget alarm.
- Custom domain optional; otherwise the API Gateway default URL.
- CI (GitHub Actions): lint, type checks, unit and contract tests, `cdk synth`, gitleaks. Deploys are manual
  by a maintainer with `scripts/deploy_clean.sh <stage>`: a fresh detached worktree of `origin/main`, `make check`
  on it, then `cdk deploy` with the stack tagged `commit=<sha>` (never from a working tree).

## 8. Observability

- Now: structured JSON logs from stdlib `logging` with a whitelist formatter (`ar2p_mcp.deps.JsonFormatter`). Phones
  masked, no codes, keys or CLABEs. Log groups keep 14 days; on prod they survive a stack delete (`RETAIN`), on dev
  they go with the stack.
- MCP server: per tool call, log the tool name, the store id, the reason code and the latency; refusals also log a
  hash of the mandate id ([mcp-server](features/mcp-server.md) §9).
- Alarms (`platform_stack.py` `_alarms`, all to the SNS topic `ar2p-{stage}-alerts`; the operator subscribes an email by
  hand): API 5xx > 0 in 5 min (`Api5xx`; behind the Web Adapter an app exception is an HTTP 500, not a Lambda
  error); Lambda errors (crashes, timeouts) > 0 in 5 min on the MCP server (`McpServerErrors`) and the mandate web
  (`MandateWebErrors`);
  metric filters on the mandate web's JSON logs: `push.needs_attention` > 0 (`PushNeedsAttention`) and
  `webhook.rejected` > 5 in 5 min (`WebhookRejected`, namespace `AR2P/{stage}`). With `peySim`, the double's
  DLQ holding any message (`PeySimDlq`): a simulated payment whose webhook never landed.
- Throttling: stage default 10 rps / burst 20; `POST /webhooks/pey/platform` has its own route setting (20 / 40):
  an explicit, higher limit for Pey's deliveries.
- Not built yet ([Roadmap](../README.md#roadmap)): Lambda Powertools metrics and tracing (`PayRequested`, `PayRefused{reason}`, `PayCompleted`,
  `SecondsToPaid`) and the mandate hash on every tool-call log.
