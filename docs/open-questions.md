# Open questions

Technical unknowns, each with how we'll answer it and the **default** we build on until then, so no question blocks
work. When one is answered, record the answer here (or in an ADR if it's a decision) and update the docs that relied
on the default. Add new ones in the same PR that hits them.

## Pey API

| ID | Question | How we answer | Default until answered |
|----|----------|---------------|------------------------|
| Q-PEY-PENDING | Do PENDING push transactions appear in `GET /transaction/api-key` right away, and does `metadata`/`externalMetadata` round-trip there? The no-double-push retry rule depends on it. | Live L4 | No automatic resend after a timeout or lookup miss (`PeyOutcomeUnknown`). Show "Revisa tu app bancaria" plus a manual resend. |
| Q-PEY-401 | What body and status does Pey return for a missing or invalid bearer token? The spec documents no 401. | Observe on a live run | Treat 401 and 403 as non-retryable auth errors; the simulator returns its own `UNAUTHORIZED` body. |
| Q-PEY-WHID | Does a webhook redelivery reuse the same `webhook-id`? Dedupe relies on it (Standard Webhooks says it does). | Ask Pey support, observe live | Assume yes; amount checks and conditional state transitions still prevent a double effect. |
| Q-PEY-RETRY | Webhook retry policy (attempts, backoff) and ordering. | Ask Pey support, observe live | At-least-once, unordered, possibly never. Polling covers it. |
| Q-PEY-EXPIRY | What does the payer see when a push isn't approved, and does it expire on Pey's side? There's no expiry event. | Live L4 | Our own expiry plus a poll. |
| Q-PEY-CONCEPT | Exactly how Pey sanitizes `concept` (accents, ñ, symbols). | Live L1 | ASCII-only concept, built by us; never reconcile on it. |
| Q-PEY-KEY-ROTATION | When the platform key rotates: can the new key read the old key's transactions (`GET /transaction/{id}`), and can a webhook secret be regenerated without changing the webhook URL? | Ask Pey support, observe on the first rotation | Wait out open pushes (`PUSH_TTL`, 10 min) before switching; regenerate by changing the URL ([runbook](reference/runbook.md) §4). |
| Q-PEY-KEYS | **Answered (Dec 2, 2026, Pey portal):** one Pey account can hold several API keys, and each key has exactly one webhook URL (changing it regenerates the secret). So the platform uses its own key with its own webhook, and each store uses a separate key of its owner's account. | — | — |

## Protocol and UCP

| ID | Question | How we answer | Default until answered |
|----|----------|---------------|------------------------|
| Q-UCP-EXT | Naming convention for extension fields in UCP requests ([protocol.md](features/protocol.md) §3.5). Partly answered by S08: 2026-08-25 has no normative rule for vendor top-level checkout fields; UCP's own extensions use short names (`ap2`), while `reverse_domain_name.json` reserves reverse-domain names for "extension-contributed keys". | Re-read UCP `schema-authoring.md` and the extensions docs at the pinned version | Reverse-DNS-keyed object `dev.ar2p.spending_mandate` (`spec/mandate/extension.json`). |
| Q-SPEC-VERSION-PATH | Our schemas live at unversioned URLs (`https://ar2p.dev/handlers/codi_push/schema.json`). A breaking change would need a dated path, as UCP does (`/2026-08-25/schemas/`). Version the paths now, before first publish? | Maintainer decision before publishing | Unversioned for `2026-12-01`; any breaking change ships under `/<version>/` and the old files stay served. |
| Q-AJV-STRICT | `ajv` strict mode rejects keywords UCP schemas use (`name`, `version`, `ucp_request`, the `$defs/<handler name>` grouping). S08 validated with Python only. | TS SDK task | `ajv` with `strict: false` (or `addKeyword` for each), validating the same examples and vectors as `spec/tests`. |
| Q-UCP-FULFILLMENT | Shipping in UCP 2026-08-25 is the `dev.ucp.shopping.fulfillment` extension (methods → destinations → groups → options). `create_checkout` sends one `shipping` method with one `shipping_destination` and never selects a `groups[].selected_option_id`. Does the store auto-select an option and reach `ready_for_complete`, or must the platform pick one? | Test against the AR2P Checkout UCP endpoint | The business picks a default option; if it answers `incomplete`, `pay_with_codi` refuses `CHECKOUT_NOT_READY` and shows its messages. |
| Q-UCP-ITEM-ID | Our checkout `line_items[].item.id` is the catalog **variant** id from `POST /catalog/search`. UCP describes `item.id` as "the product identifier, often the SKU"; the catalog docs pair variants with checkout items. | Confirm with the AR2P Checkout UCP endpoint | Variant id. |
| Q-UCP-COMPLETE-FAIL | How does a business signal a refused `complete` (bad authorization, PSP 400): HTTP 200 with the checkout and an error message `payment_failed`, or a 4xx? | Align with the AR2P Checkout UCP endpoint | The MCP server handles both: 4xx → `MERCHANT_REFUSED`; 200 without `complete_in_progress` → `MERCHANT_REFUSED` with the message; 5xx or timeout → `OUTCOME_UNKNOWN` (never re-sent). |

## MCP server

| ID | Question | How we answer | Default until answered |
|----|----------|---------------|------------------------|
| Q-MCP-APPS | Do the target MCP hosts render our MCP Apps widget, and can the iframe call `get_checkout_status` through the host to poll? | Spike S6 | Text-only status; the agent polls. |
| Q-MCP-ORIGIN | Do remote-connector backends send an `Origin` header? `mcp` 2.3 answers 403 to any `Origin` not in `allowed_origins`, which S5 leaves empty (`test_any_origin_header_is_403`). Browser-based clients always send one. | Spike S6 against the deployed URL | Empty `allowed_origins`; if a host is refused with 403, add that exact origin (never a wildcard). |
| Q-MCP-STATELESS-GET | Stateless mode still opens a never-ending GET SSE stream for handshake-era clients (S5). We answer `GET /mcp` with 405. Does any target client break on that? The 2025-06-18 transport spec allows it. | Spike S6 | 405 on GET; POST-only JSON responses. |
| Q-MCP-COLDSTART | Real Lambda cold start of the MCP function (Python 3.12 arm64, 512 MB, Lambda Web Adapter, ~80 MB unzipped with precompiled `.pyc`). S5 measured ~0.6–0.7 s to "uvicorn accepting" in the Lambda image under Docker, not on Lambda. | First deploy + CloudWatch `Init Duration` | **Answered Dec 1** (deployed dev): Init Duration ~1545 ms, max memory used 141 MB, smoke test passed (10 tools). Stays at 512 MB; raise to 1024 MB if Init Duration > 3 s ([S05](spikes/S05-mcp-on-lambda.md)). |
| Q-MCP-REFUSAL-ISERROR | Refusals (`pay_with_codi` `refused`/`failed`) return `isError: true` *and* the structured `PayResult` (`status`, `reason`, `rules_url`, `add_store_url`), so no host can read a refusal as success. Do the target MCP hosts show `structuredContent` (and the widget) on an `isError` result? | Spike S6 | Keep `isError: true`; the text summary repeats the reason and the links. |

## Mandate

| ID | Question | How we answer | Default until answered |
|----|----------|---------------|------------------------|
| Q-MANDATE-CODE-LEN | Code length: the design said "10-char Crockford base32", but the example `MDT-7K2Q-9XD4` has 8 random chars (40 bits), and the 4-char `codePrefix` is stored in clear. | Maintainer decision | 8 random chars as in the example (`ar2p/mandate/codes.py`, one constant). The wrong-code rate limit (5 per 10 min per prefix) is still required. |
| Q-SPENDS-MODEL | The first data model gave `Spends` SK `ts#checkoutId`. `ar2p.mandate` (PR #6) uses `spend#<spendId>` plus per-period counter rows `cap#day#…`/`cap#week#…`/`cap#month#…`, so the cap check is one conditional transaction. | Maintainer review of PR #6 | The counter model ([architecture.md](architecture.md) §6 documents it). |
| Q-LATE-PAID | A push paid *after* its reservation was RELEASED (our expiry passed, the payer approved late): `confirm` refuses (`SpendStateError`), so the spend isn't counted toward caps. | Decide with the charge state machine | Log it for follow-up; decide whether to re-count it (it may push a period over its cap). |
| Q-STORE-ADD-CONCEPT | Should the store-approval push concept name the store (e.g. "Agregar Tienda X AR2P", ASCII, ≤ 40 chars) instead of the fixed "Agregar tienda AR2P", so the bank prompt itself says which store? | Check what the bank app shows on a live run (L1) and how Pey sanitizes it (Q-PEY-CONCEPT) | Fixed text "Agregar tienda AR2P"; the approval page names the store. |
| Q-CHANGE-CONCEPT | Is "Cambio reglas AR2P" clear enough in the bank prompt for a widening edit ([ADR 007](adr/007-widening-a-mandate-needs-bank-approval.md))? | Same live check as Q-STORE-ADD-CONCEPT | Fixed text "Cambio reglas AR2P"; the waiting page lists the proposed rules next to the current ones, and only the creating browser can start a widening. |
| Q-CODE-LOST | The mandate code is shown once. A user who loses it can't edit or revoke; they create a new mandate, and the old one lives until it expires. Should a bank-approved $0.01 push re-issue the code (and revoke the old)? | Maintainer decision after the demo | No recovery: the page says "Guárdalo"; the old mandate keeps its caps until `expires_at`. |
| Q-JWS-JCS | Mandate JWS payloads are `json.dumps(sort_keys, compact)` via `ar2p.jws.sign_compact`, not strict RFC 8785 JCS (which differs on non-ASCII and number formatting). Verifiers check the bytes as sent, so it only matters for anyone re-canonicalizing. | Decide with the TS SDK (P1) | Keep `sign_compact`; store names with accents are `\u`-escaped in the payload. |
| Q-WEB-FONTS | The pages load Geist from Google Fonts (CSP allows only `fonts.googleapis.com`/`fonts.gstatic.com`). Self-host for privacy and no third-party request? | Before the public launch | Google Fonts with system-font fallbacks. |
| Q-WEBHOOK-CONCURRENCY | The rules ask for reserved concurrency on the webhook Lambda; the platform webhook shares the mandate web Lambda, and new accounts often have a 10-concurrency limit (reserving would fail the deploy). | Check the account's concurrency quota before the first deploy | No reserved concurrency; throttling bounds it (stage default 10 rps / burst 20; the platform webhook route 20 / 40). |
| Q-RESERVATION-SWEEPER | A request nobody polls keeps its reservation until the mandate's next `pay_with_codi` or `get_spending_rules`, which reconcile up to 5 stale requests from the merchant. Add an EventBridge sweeper over `AgentCheckouts` (`AWAITING` past `expires_at`)? | Maintainer decision | Lazy reconciliation only. |
| Q-APPROVAL-SWEEPER | A verification or store-approval push whose webhook is lost and whose page is closed stays `SENT` (its store request `PUSH_SENT`): the $0.01 is paid but the mandate or store never activates. Add a 5-min EventBridge sweep that polls `GET /transaction/{id}` for `PUSH_SENT` approvals? | Maintainer decision | No sweeper; the page poll and the webhook settle it. |
| Q-BAD-CODE-WINDOW | The wrong-code limit was designed as "5 per 10 min per prefix, then a 15-min lock". The MCP server implements 5 failures per fixed 15-min window per prefix (`RateLimits`). The lock also blocks the right code until the window ends (a prefix-level denial of service by a guesser). | Maintainer decision | Fixed window as implemented. The mandate web also counts per mandate and never blocks revoke. |

## Infrastructure

| ID | Question | How we answer | Default until answered |
|----|----------|---------------|------------------------|
| Q-KILL-SWITCH | There's no runtime switch to stop platform pushes in prod or agent payments globally; dev turns pushes off only by a redeploy without `peyLive`/`pey_base_url`. Add a flag (env or table) checked per request? | Maintainer decision before prod | Reserved concurrency 0 on the function as the emergency stop ([runbook](reference/runbook.md) §5.2). |
| Q-SECRET-CACHE | The mandate web reads the Pey key and webhook secret once per execution environment (`deps.py` `from_env`), so a rotated value needs new environments. Re-read on auth or signature failure, or cache with a TTL? | Maintainer decision | Force new environments after `put-secret-value` ([runbook](reference/runbook.md) §4). |
| Q-OPERATOR-TOOLS | No operator script to revoke a mandate (code leak, user can't revoke) or to unlist a store (`register_merchant.py` only adds). | Maintainer decision | Conditional `aws dynamodb update-item` as in the [runbook](reference/runbook.md) §3.2 and §5.1. |
| Q-LOG-PEY-FIELDS | **Answered (Dec 8, #25):** whitelisted. `push.failed` now carries `peyType`, `peyStatus`, `requestId`, and the library's `ar2p.pey` / `ar2p.webhooks` events are formatted as JSON in both services. | — | — |
| Q-REGION | `us-east-1` or `mx-central-1`? A Mexico region helps latency and data residency, if Lambda, HTTP API, DynamoDB, EventBridge Scheduler, SQS, KMS and Secrets Manager are all available there. | `aws ssm get-parameters-by-path --path /aws/service/global-infrastructure/regions/mx-central-1/services` | **Decided Dec 1: `us-east-2`.** The AWS project uses the new AWS experience, which fixes one Region per project (us-east-2). All our services are on its free plan; cross-Region features are not. |
