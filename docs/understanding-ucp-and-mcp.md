# Understanding UCP and MCP

AR2P builds on two open standards that do different jobs. In one line each:

- **UCP** (Universal Commerce Protocol) is how an AI agent talks to a **store**: find products, build a checkout,
  pay it with one of the store's payment handlers.
- **MCP** (Model Context Protocol) is how an AI assistant calls **tools** on a server, here the AR2P server that
  holds the shopper's spending rules.

AR2P adds CoDi to both. The detailed map (versions, fields, where each lives in the code) is in
[standards.md](standards.md); this page explains why we chose them.

## UCP: the store side

**What it is.** A standard, developed by Shopify and Google, that lets AI shopping platforms and merchants exchange
product, checkout and order information. Each store publishes a profile at `/.well-known/ucp` listing what it can do,
including its **payment handlers**: pluggable payment methods with a published spec and JSON Schemas
([UCP 2026-08-25](https://ucp.dev/2026-08-25/)).

**Why we built on it.**

- **Shopify stores already speak it.** Shopify serves every store's UCP profile, so an agent that speaks UCP already
  knows how to search a store and build a checkout. We didn't invent an API for agents to learn.
- **Payments plug in as a handler.** CoDi is the UCP payment handler `dev.ar2p.codi_push`
  ([protocol.md](features/protocol.md), schemas at [ar2p.dev](https://ar2p.dev/spec)). An agent that knows UCP pays
  with it the same way it would pay with any other handler.
- **So the agent installs nothing.** On a store with AR2P Checkout, any UCP agent can ask for the CoDi charge with
  the buyer's phone alone (the open tier); the buyer approves in their bank app. Real run: order **#1022**, Dec 14,
  2026, paid by an agent with nothing from AR2P installed ([live-runs.md](live-runs.md)).
- **Open and vendor-neutral.** The handler spec, schemas and test vectors are Apache-2.0 in [`spec/`](../spec/README.md).
  Any store platform that speaks UCP can implement it, not only Shopify.

## MCP: the agent side

**What it is.** A protocol that lets an AI assistant (the MCP host) discover and call tools on a server. Many
assistants let a user add a server by URL as a custom connector.

**Why we built on it.**

- **One URL, many assistants.** The user adds `https://app.ar2p.dev/mcp` to an assistant that accepts remote MCP
  servers. The agent gets tools like `list_stores`, `search_products`, `create_checkout`, `pay_with_codi` and
  `get_checkout_status` ([mcp-server.md](features/mcp-server.md)).
- **The server enforces the rules, not the model.** Before `pay_with_codi` sends anything, the server checks the
  shopper's spending mandate: the cap per purchase and per period, the allowed stores, and the verified phone. A
  prompt can't widen it; new stores and higher limits need the shopper's approval in their bank app
  ([mandate.md](features/mandate.md)). Real run: order **#1013**, Dec 12, 2026, paid in the chat; then a $159 item
  was refused by the test cap without sending a charge ([live-runs.md](live-runs.md)).
- **Payment inside the chat.** The server ships skills (how to shop with CoDi) and, in hosts that support MCP Apps,
  a live payment card: "Revisa tu celular", "Aprueba en tu banco", "Pagado".
- **Sign-in without pasting codes.** MCP's OAuth profile lets the shopper connect on our page, so no mandate code
  goes through the chat ([standards.md](standards.md#oauth-21-for-mcp)).

## How they fit

| | UCP only | UCP + AR2P's MCP server |
|---|---|---|
| What the agent needs | Nothing from AR2P | The AR2P connector (one URL) |
| Who checks limits | The store: a cap per order and rate limits per phone | The AR2P server: the shopper's own spending rules |
| Proof | #1022 (Dec 14, 2026) | #1013 (Dec 12, 2026) |

In both, the agent never holds a payment method. It can only ask for a charge; money moves only when the payer
approves the CoDi request in their bank app.

## Try it

- A store's UCP profile: `https://ar2p-demo-mx.myshopify.com/.well-known/ucp` (the demo store has a password; see the
  submission's test instructions).
- The MCP server: add `https://app.ar2p.dev/mcp` as a custom connector and ask *"¿Qué tiendas aceptan pagos con CoDi?"*.
- Go deeper: [standards.md](standards.md), [features/protocol.md](features/protocol.md),
  [features/mcp-server.md](features/mcp-server.md).
