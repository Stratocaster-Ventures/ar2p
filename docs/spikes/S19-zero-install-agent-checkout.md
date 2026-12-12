# S19: can an agent pay with CoDi with nothing installed?

Date: Dec 12, 2026 · Time box: 2 h · Result: **partial**: discovery and cart need no install today (Shopify serves
them on every store); paying with CoDi with no install works only by handing the buyer the store's checkout link.
Our handler can't be advertised on Shopify's own UCP endpoint, so agent-completed CoDi still needs the AR2P connector.

## Question

Adding the AR2P MCP server and creating a mandate is adoption friction. Can an agent find a Shopify store, build an
order and pay with CoDi **without the user installing anything**, the way sites expose `llms.txt`, or through
auto-discovered connectors? Which options remove the install step, and what can we do before Dec 15?

## What we did

Read-only research, Dec 12, 2026. No deploys, no payments, no calls to Pey. Sources read today:

1. UCP 2026-08-25: [overview](https://ucp.dev/2026-08-25/specification/overview/) (discovery, profiles, handlers,
   Actions) and the [payment handler guide](https://ucp.dev/2026-08-25/specification/payment/guide/).
2. Shopify agent docs: [overview](https://shopify.dev/docs/agents), [UCP](https://shopify.dev/docs/agents/ucp),
   [Shop MCP](https://shopify.dev/docs/agents/shop-mcp), [checkout](https://shopify.dev/docs/agents/checkout),
   [Checkout MCP](https://shopify.dev/docs/agents/checkout/mcp),
   [Checkout WebMCP](https://shopify.dev/docs/agents/carts-and-checkout/checkout-webmcp),
   [trust tiers](https://shopify.dev/docs/agents/profiles/auth-and-rate-limiting),
   [Shop Pay handler](https://shopify.dev/docs/agents/carts-and-checkout/shop-pay-handler),
   [`agents.md.liquid`](https://shopify.dev/docs/storefronts/themes/architecture/templates/agents-md-liquid).
3. MCP: [SEP-2127 Server Cards](https://modelcontextprotocol.io/seps/2127-mcp-server-cards) and
   [the MCP Registry](https://modelcontextprotocol.io/registry/about).
4. Plain `GET`s of public discovery files: `/.well-known/ucp` and `/agents.md` on one large public Shopify store,
   `/.well-known/ucp` and `/agents.md` on our dev store, and `/.well-known/ucp`, `/llms.txt`, `/mcp/server-card` on
   `app.ar2p.dev`.
5. Our docs: `features/mcp-server.md`, `features/protocol.md`, and AR2P Checkout's `ucp-business-endpoint.md` and
   `reference/shopify.md` §4, §6, §10.

## Result

### What is verified

**Shopify already gives every store a zero-install agent surface.**

- Each store serves `/.well-known/ucp` (UCP 2026-08-25) with an MCP endpoint at `https://{shop}/api/ucp/mcp`, and
  `/agents.md` (mirrored at `/llms.txt` and `/llms-full.txt`) that tells agents to read the profile, connect to that
  endpoint and "follow returned statuses, messages, and handoff URLs when buyer action is required".
- Our dev store serves the profile too, even behind the storefront password. Its `payment_handlers` is **empty**:
  the store has only the manual method "Pagar con CoDi (pey)", and Shopify doesn't advertise manual methods as
  handlers. The public store we read lists three handlers, all Shopify-managed (a wallet, Shopify's card handler,
  Shop Pay).
- Agents are tiered: Token, Signed, Anonymous. All three can use catalog, cart and checkout tools. Only a Token-tier
  agent whose token "has been granted the required permission to complete purchases" can call `complete_checkout`.
  Everyone else sends the buyer to `continue_url`, "the merchant's prefilled checkout".
- "Shopify automatically advertises all UCP payment handlers on your behalf." We found no documented way for an app
  or a payment provider to add a handler to a store's profile, and no theme override for `/.well-known/ucp`.
- A theme can replace `/agents.md` with `templates/agents.md.liquid` (Markdown plus Liquid; only the `request` and
  `agents` objects). The custom file replaces Shopify's managed one for all three URLs.
- Checkout WebMCP: the checkout page registers UCP tools for agents that run in the buyer's browser. "The buyer
  chooses any other method on the checkout page": the agent can't pick a manual method, the buyer can.

**UCP handler rules that bound option (a).**

- The business "advertises available payment handlers" in its profile; the checkout response is authoritative.
- The business resolves instruments by intersecting the platform's advertised `available_instruments` with its own.
  Handler-specific Actions need a checkout extension, and "both the Business and Platform advertise that extension
  before those Actions are emitted". So a platform that has never heard of `dev.ar2p.codi_push` can't use it by
  discovery alone: it has to implement the handler and our `dev.ar2p.codi_approval` extension.
- Handler namespaces are bound to the schema origin (`dev.ar2p.*` must be served from `ar2p.dev`); ours are.

**MCP discovery is still pre-connection plumbing, not auto-install.**

- Server Cards (SEP-2127) are Final as an extension: a static card at `<mcp-url>/server-card`, optionally linked from
  `/.well-known/ai-catalog.json`. Client support is experimental (SDK pull requests, one open-source client).
- The MCP Registry is in preview and "is not intended to be directly consumed by host applications"; it feeds
  downstream marketplaces. Names are reverse-DNS and need DNS or HTTP proof of the domain.
- `app.ar2p.dev` serves our platform profile at `/.well-known/ucp`; `/llms.txt` and `/mcp/server-card` are 404.

### The options

| # | Option | Exists today | The agent or host must | We'd change | Effort | Risk |
|---|--------|--------------|------------------------|-------------|--------|------|
| a | Store's own Shopify UCP profile advertises `dev.ar2p.codi_push` | No. Shopify generates the profile; no documented hook for app handlers | Implement our handler and extension, and hold Shopify's permission to complete | Nothing we can ship; needs Shopify | n/a (a request to Shopify) | Not in our hands |
| a2 | Open our per-shop UCP endpoint (`/s/{shopKey}/ucp`) to any UCP platform, phone-only, no mandate | Endpoint exists but allows one platform profile and requires our signed authorization | Speak UCP REST, implement our handler and extension, find the endpoint (it isn't at `/.well-known/ucp`) | `ucp/auth.py`, `ucp/checkouts.py` in AR2P Checkout; per-phone rate limit (Q-UCP-RATE); request signatures (Q-UCP-AGENT-AUTH); protocol §1.5 already allows a plain-phone platform | 10–14 h | Touches money; unwanted pushes to third-party phones without the limits |
| b | Link-out: the agent builds the order on Shopify's endpoint and gives the buyer `continue_url`; the buyer picks "Pagar con CoDi (pey)" and approves in the bank app | Yes, with no code, if the manual method shows on that checkout (needs check) | Speak UCP over MCP to `/api/ucp/mcp` (anonymous tier is enough), or just produce a cart link | Nothing. One test and a line in the pitch | 1 h test | Low. No mandate, so no spend caps; the bank approval is the only consent |
| c | MCP Registry entry, a Server Card, a host's connector directory | Not published | Read a registry or card. Still a user-approved add | `server.json` (name under `dev.ar2p`, DNS proof), one static route for the card | 2–3 h | Low value now: it makes us findable, it doesn't remove the add |
| d | Agent instructions: an `agents.md.liquid` section on the store and `/llms.txt` on `app.ar2p.dev` | Hook exists (Shopify template); we publish neither | Read `agents.md` or `llms.txt` (Shopify's default already tells agents to) | A snippet in merchant onboarding docs; one static route in `services/mandate_web` | 2–3 h | The custom template replaces Shopify's managed file, so the merchant must keep it current. Agents treat store text as untrusted, so it only guides |
| e | Mandate created inline at the first payment (the first purchase's bank approval also verifies the phone) | No. `get_spending_rules` returns a link to `/m/new` | Have our connector already | `flows.py`, `web.py` in the mandate web, `pay_with_codi` in the MCP server, mandate lifecycle | 8–12 h | Touches money and the verification rule (ADR 004). Removes a step, not the install |

### Not verified (needs check)

- Whether the checkout behind `continue_url` shows manual payment methods (same unknown as Q-META in AR2P Checkout).
  It is the store's normal checkout, so we expect yes.
- Whether `/api/ucp/mcp` answers an anonymous agent on a password-protected dev store.
- Whether an app can write `templates/agents.md.liquid` (theme write access is restricted), or only the merchant.
- Which hosts read Server Cards or a registry and offer the connector mid-conversation. We found no primary source.
- How Shopify grants the permission to complete checkouts, and whether a non-Shopify handler could ever be listed.
- AP2 status (reported v0.2, now under a standards body): from a search summary of
  [ap2-protocol.org](https://ap2-protocol.org/), not read in full. No statement on request-to-pay rails found.

## Decision / recommendation

The feature freeze passed on Dec 10, so nothing that touches money ships before the deadline.

**Before Dec 15 (docs and one test, no money code):**

1. Run option **b** once on the dev store (≤ 1 h): a scripted anonymous UCP client creates a checkout on
   `/api/ucp/mcp`, opens `continue_url`, and we look for "Pagar con CoDi (pey)". Record it here and in Q-META. If it
   passes, the pitch gains a true line: *any UCP agent can already send a buyer to a CoDi checkout with nothing
   installed; AR2P adds the part no link gives you, spending rules and agent-completed payment.*
2. Option **d**, docs only: an `agents.md.liquid` snippet for merchant onboarding that keeps Shopify's defaults (built
   from the `agents` object) and adds a short "CoDi" section naming the payment method and the AR2P connector URL.
   Optional: `/llms.txt` on `app.ar2p.dev` (static text, same content as the landing).
3. Say plainly in the submission that the connector is the install step today and why (rules and consent live there).

**After the hackathon, in this order:**

1. OAuth 2.1 on the MCP server (already S20) plus option **e**: one sign-in and one bank approval replace "add
   connector, create mandate, paste code".
2. Option **a2**: let any UCP platform use `dev.ar2p.codi_push` on our per-shop endpoint, with request signatures
   and a per-phone limit, and point to it from `agents.md`.
3. Option **c**: registry entry and Server Card, once hosts consume them.
4. Option **a**: a draft request to Shopify for app-provided payment handlers in the store profile goes to
   `docs/drafts/` for the maintainer to send; we don't contact anyone.

Rejected for now: a hosted AR2P pay page as a second link-out (Shopify's checkout with the manual method already is
that page, and the order stays in Shopify).
