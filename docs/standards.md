# Standards AR2P builds on

A one-page map for newcomers: each open standard AR2P uses, what it is, and which part of AR2P implements it. Terms
are in the [glossary](glossary.md). Why we chose UCP and MCP, in plain words: [understanding-ucp-and-mcp.md](understanding-ucp-and-mcp.md).

| Standard | What it is | Where AR2P uses it |
|----------|------------|--------------------|
| [UCP](#ucp-2026-08-25) `2026-08-25` | Universal Commerce Protocol: how agents and stores exchange catalog, checkout and order data | Our payment handler `dev.ar2p.codi_push`; the store's checkout |
| [MCP](#mcp-2026-07-28-skills-and-apps) `2026-07-28` | Model Context Protocol: how an AI host calls tools on a server | The AR2P MCP server, its skills and its `ui://` widgets |
| [OAuth 2.1 for MCP](#oauth-21-for-mcp) | MCP's authorization profile: OAuth 2.1 with PKCE, resource indicators and discovery documents | Signing in the connector at `/mcp/auth`, so no mandate code in the chat |
| [AP2, in spirit](#the-spending-mandate-in-the-spirit-of-ap2) | Agent Payments Protocol: user-signed mandates that bound what an agent may buy | The spending mandate `dev.ar2p.spending_mandate` |
| [CoDi over SPEI](#codi-over-spei-via-the-pey-api) | Banxico's request-to-pay on its real-time transfer rail | Every payment, sent through the pey API |
| [Standard Webhooks](#standard-webhooks) | An open spec for signing and verifying webhooks | pey's payment notifications |

## How they fit together

```mermaid
flowchart LR
  A["AI agent<br/>(MCP host)"] -- "MCP tools" --> M["AR2P MCP server<br/>skills + spending mandate"]
  M -- "UCP checkout +<br/>signed authorization" --> S["Shopify store<br/>AR2P Checkout app"]
  S -- "CoDi request<br/>(store's own pey key)" --> P["pey API<br/>CoDi over SPEI"]
  P -- "CoDi request" --> B["Payer's bank app"]
  B -- "approve" --> P
  P -- "payment webhook<br/>(Standard Webhooks)" --> S
  M -. "get_checkout_status" .-> S
```

The agent never holds a payment method. The mandate check happens on the MCP server before the store is asked to
charge, and the payer's approval in their bank app is what moves money.

## Two ways to pay

The checkout itself needs no agent: a shopper pays with CoDi like any payment method. For agents, not every one
supports UCP or MCP, and not every MCP host supports skills or widgets, so AR2P works two ways:

1. **Zero install.** Shopify serves every store's UCP profile at `/.well-known/ucp`, with an MCP endpoint and an
   `agents.md`. An agent that speaks UCP can find products and build the cart there, then hand the shopper the
   checkout link (`continue_url`). The shopper picks **Pagar con CoDi (pey)** and approves in their bank app. The
   shopper pays; the agent can't complete the purchase itself, because Shopify doesn't list our handler in its own
   profile and a manual payment method is the shopper's choice on the checkout page
   ([spike S19](spikes/S19-zero-install-agent-checkout.md)). The store's `agents.md` section (AR2P Checkout's step
   *4 · Hazte visible para agentes*) tells agents the store takes CoDi. If the merchant opts in to the open tier
   (below), the agent can also complete on the app's UCP endpoint with the buyer's CoDi phone alone.
2. **With the AR2P MCP server.** The user adds `https://{PLATFORM_HOST}/mcp` to an MCP host and creates a spending
   mandate. The agent then pays in the chat: the server checks the mandate (caps, allowed stores, bound phone), signs
   a purchase authorization, and completes the checkout on the store's AR2P UCP endpoint. The user approves the CoDi
   request in their bank app, and hosts that support MCP Apps show the status live.

## Trust levels

The handler spec defines **two** trust levels ([protocol.md §1.6](features/protocol.md)). In both, money moves only
when the payer approves the CoDi request in their bank app.

| Level (handler spec) | Who | What the business checks |
|----------------------|-----|--------------------------|
| **Open (tier 0)** | Any UCP agent, with or without a `UCP-Agent` profile, mandate or `dev.ar2p.codi_approval` | The `codi_phone` instrument alone. Bank approval is the only consent, so the business caps each order and rate-limits per phone (MUST), and in our reference app also per shop and checkout. Off unless the merchant opts in. An agent whose profile the business fetched and validated (UCP 2026-08-25) is still at this level: the profile is a rate-limit and log key, never a reason to raise caps. |
| **Mandate** | The AR2P platform | An ES256 purchase authorization under the user's spending mandate (caps, store allowlist, bound phone), checked before any request is sent. |

Our MCP server adds a third, **signed-in** level on its own side: OAuth on `/mcp/auth`
([ADR 011](adr/011-oauth-on-a-second-mcp-url.md)), where the token's subject picks the mandate a connected agent acts
for, instead of a pasted mandate code. That is how an agent reaches the mandate level through our platform; it is
not a level of the handler spec, and a business never sees it.

## UCP 2026-08-25

**What it is.** Per [Shopify's explainer](https://www.shopify.com/blog/how-agentic-commerce-works) (Nov 30, 2026), UCP is "a standard that lets AI shopping platforms and
merchants exchange product, checkout, and order information". Shopify and Google developed it together. Stores
publish a profile at `/.well-known/ucp` that lists their capabilities and **payment handlers**: pluggable payment
methods with a published spec and JSON Schemas. Spec: <https://ucp.dev/2026-08-25/>.

**In AR2P.**

- `dev.ar2p.codi_push` is a UCP payment handler for CoDi request-to-pay, following the UCP payment handler guide,
  with two checkout extensions of ours: `dev.ar2p.codi_approval` (the "approve in your bank app" Action) and
  `dev.ar2p.spending_mandate`. Spec, schemas and error mapping: [features/protocol.md](features/protocol.md); the
  files are in [`spec/`](../spec/README.md).
- The platform serves its own UCP profile at `https://{PLATFORM_HOST}/.well-known/ucp`, with the public key that
  verifies its purchase authorizations ([mcp-server.md §8](features/mcp-server.md#8-platform-profile)).
- On Shopify, the handler lives on the AR2P Checkout app's per-shop UCP endpoint
  (`https://{APP_HOST}/s/{shopKey}/ucp/profile`), not on the store's own `/.well-known/ucp`, which only Shopify
  controls ([protocol.md §4](features/protocol.md#4-relationship-to-other-standards-for-the-readme-and-the-pitch)).

## MCP 2026-07-28, skills and Apps

**What it is.** The Model Context Protocol lets an AI host call tools and read resources on a server. Revision
2026-07-28 is stateless (no handshake or session), which fits Lambda. Spec: <https://modelcontextprotocol.io>.

**In AR2P.** The MCP server (`services/mcp/`, Python `mcp>=2.3`) is a remote server at `https://{PLATFORM_HOST}/mcp`
over Streamable HTTP, with no sign-in, and at `/mcp/auth` with OAuth sign-in (next section;
[features/mcp-server.md](features/mcp-server.md)).

- **Tools:** search, checkout, pay with CoDi, payment status, spending rules and store requests (§4).
- **Skills:** the official Skills extension `io.modelcontextprotocol/skills`
  ([SEP-2640](https://modelcontextprotocol.io/seps/2640-skills-extension)) ships three skills as `skill://`
  resources: `comprar-con-codi` (buy and pay), `pedir-acceso-a-tienda` (add a store) and
  `aceptar-pagos-de-agentes` (for merchants). Hosts without the extension find the same URIs in the server
  instructions ([§3a](features/mcp-server.md#3a-skills-skill-resources-skills-over-mcp)).
- **MCP Apps:** a `ui://ar2p/pay.html` widget shows the payment status in the chat on hosts that support MCP Apps;
  other hosts get text only ([§5](features/mcp-server.md#5-mcp-apps-widgets-ui-resources)).

## OAuth 2.1 for MCP

**What it is.** MCP 2026-07-28's authorization spec: a remote server is an OAuth 2.1 resource server; a host that
gets a 401 discovers the authorization server and signs the user in once. It builds on OAuth 2.1 (PKCE S256),
Protected Resource Metadata (RFC 9728), Authorization Server Metadata (RFC 8414), resource indicators (RFC 8707),
the `iss` response parameter (RFC 9207), Client ID Metadata Documents (CIMD) and Dynamic Client Registration
(RFC 7591, deprecated in 2026-07-28 but still widely used). Spec: <https://modelcontextprotocol.io>.

**In AR2P.** `/mcp/auth` runs the same tools as `/mcp` behind a bearer token; the token's subject is the user's
mandate, so the agent never asks for the mandate code. The person signs in on our `/oauth/login` page by typing the
code there. Opaque tokens, hashes only at rest, rotating refresh tokens. `/mcp` stays authless for hosts without
sign-in ([ADR 011](adr/011-oauth-on-a-second-mcp-url.md), [features/mcp-server.md](features/mcp-server.md) §2).

## The spending mandate, in the spirit of AP2

**What it is.** AP2 (Agent Payments Protocol) bounds what an agent may buy with mandates the user signs. UCP carries
it as `dev.ucp.common.payment.ap2_mandate`.

**In AR2P.** `dev.ar2p.spending_mandate` is a lighter mandate in the same spirit, not an AP2 implementation: the user
sets per-purchase, daily, weekly and monthly caps, a store allowlist and the phone that approves, and the platform
signs each purchase authorization as a compact JWS (ES256). The agent can't widen it: a new store or any edit that lets it do
more needs a $0.01 approval in the user's bank app.

- Engine, codes, spends and store approval: [features/mandate.md](features/mandate.md).
- Decisions: [ADR 004](adr/004-allowlist-grows-only-by-bank-approval.md) (allowlist grows only by bank approval),
  [ADR 007](adr/007-widening-a-mandate-needs-bank-approval.md) (widening needs bank approval).
- Document and signing format: [protocol.md §3](features/protocol.md#3-spending-mandate-devar2pspending_mandate).
  Issuing it as an AP2 checkout mandate is future work.

## CoDi over SPEI, via the pey API

**What it is.** SPEI is Banxico's real-time interbank transfer rail. CoDi is Banxico's request-to-pay on top of it: a
merchant sends a payment request to the payer's phone, and the payer approves it in their bank app. No card, no
stored credential.

**In AR2P.** Every payment is a CoDi push request sent through the pey API (`POST /codi/pn`), with the **merchant's
own** pey key, into the merchant's own account ([ADR 002](adr/002-each-merchant-uses-its-own-pey-key.md)). The
platform's own key sends only $0.01 requests to the user's own phone (phone verification, store approval).

- Endpoints and fields we use: [reference/pey-api.md](reference/pey-api.md) (pinned `spec/pey-openapi.json`).
- Client and its real-money guards: [features/pey-client.md](features/pey-client.md).

## Standard Webhooks

**What it is.** An open spec for webhook signatures (`webhook-id`, `webhook-timestamp`, `webhook-signature`, an
HMAC over the raw body). Spec: <https://www.standardwebhooks.com>.

**In AR2P.** pey signs its payment notifications with Standard Webhooks. The platform and the store app verify them
with the official `standardwebhooks` package over the raw body, and dedupe on `webhook-id`
([features/webhooks.md](features/webhooks.md), [pey-api.md](reference/pey-api.md)). The pey simulator signs the
same way.
