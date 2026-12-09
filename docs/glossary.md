# Glossary

The words AR2P uses, one English term per concept. Docs and code comments use the **Term** column; Spanish UI copy
uses the last column. When a doc says "merchant" or "business" it means a **store** in the UCP role it plays.

| Term | Meaning | In code | Spanish UI term |
|------|---------|---------|-----------------|
| **Agent** | The AI model acting for the user inside an MCP host. It can search, build a checkout and *ask* to pay; it never holds a payment method and can't change the mandate. | MCP client of `services/mcp` | asistente |
| **User** | The person who owns the spending mandate, approves CoDi requests in their bank app and approves store requests. Also called the shopper or payer. | `payer` in the mandate document | tú |
| **Store** | A business that sells through UCP and accepts the `dev.ar2p.codi_push` handler, with its own Pey key ([ADR 002](adr/002-each-merchant-uses-its-own-pey-key.md)). Registered in the merchant registry. | `store_id` (= handler id), `MerchantRecord`, table `Merchants` | tienda |
| **Spending mandate** | The user's signed rules: per-purchase, daily, weekly and monthly caps, the store allowlist, the bound phone and an expiry. The server enforces it before every payment, not the model. | `Mandate`, `dev.ar2p.spending_mandate`, table `Mandates` | reglas de gasto, tus reglas |
| **Mandate code** | The secret code (`MDT-XXXX-XXXX`) shown once when a mandate is created. The user gives it to the agent, which passes it as `mandate_code`. Stored as a prefix plus an Argon2id hash. | `generate_code()`, `mandate_code` | código de reglas |
| **Allowlist** | The stores a mandate may pay. It only grows through a store approval ([ADR 004](adr/004-allowlist-grows-only-by-bank-approval.md)). | `merchants.allow` | tiendas permitidas |
| **Spend** | One checkout's amount counted against the mandate's caps. States: `RESERVED` → `CONFIRMED` (paid) or `RELEASED` (expired, failed, canceled). | `SpendState`, table `Spends` | — |
| **Reservation** | A spend in `RESERVED`: written atomically with the period counters before the CoDi request goes out, so two checkouts can't both fit under one cap. | `spends.reserve()` | — |
| **Store request** | A pending ask, made by the agent, to add one store to one mandate's allowlist. Expires after 24 h; at most 3 new requests per mandate per day. | `request_store_access`, `StoreRequestStatus`, table `StoreRequests` | Agregar tienda |
| **Store approval** | The user approving a store request by paying a $0.01 CoDi request in their bank app; only then is the store added. The same $0.01 check verifies the phone at creation and approves widening edits ([ADR 007](adr/007-widening-a-mandate-needs-bank-approval.md)). | `PUSH_SENT` → `APPROVED` | Aprobar |
| **CoDi request** | A request-to-pay sent to the user's phone; the user approves it in their bank app and the money moves over SPEI. Pey's API calls it a push notification. | `POST /codi/pn`, "push" in logs and states | solicitud CoDi, solicitud de cobro |
| **CoDi** | Banxico's request-to-pay scheme on top of SPEI. | — | CoDi |
| **SPEI** | Banxico's real-time interbank transfer rail. CoDi payments settle over it. | — | SPEI |
| **Pey** | The API provider AR2P uses to send CoDi requests and receive payment webhooks. No sandbox: every live call can move real money. | `ar2p.pey`, `tools/pey_sim` (test double) | — |
| **Handler** | A UCP payment handler. Ours, `dev.ar2p.codi_push`, declares that a store accepts CoDi requests and defines the instrument (the payer's phone) and the approval Action. | `CODI_PUSH`, `spec/handlers/codi_push/` | — |
| **UCP checkout** | A checkout session on the store, created and completed through UCP (`2026-08-25`). Its total, not tool input, is the amount paid. | `create_checkout`, `complete_checkout`, `Checkout`, table `AgentCheckouts` | carrito |
| **Purchase authorization** | An ES256 JWS that the platform signs for one checkout and one amount after the mandate allows it (valid at most 10 minutes), sent with `complete_checkout` so the store can verify it. | `sign_purchase_authorization()` | — |
| **Action** | The UCP checkout action `dev.ar2p.codi_approval.await_bank_approval` the store returns once the CoDi request is out: amount, beneficiary, last digits of the phone, expiry. The agent shows it and polls; it means "not paid yet". | `ActionOut`, `CheckoutRecord.action` | Revisa tu celular |

See also: [architecture.md](architecture.md), [features/protocol.md](features/protocol.md),
[features/mandate.md](features/mandate.md).
