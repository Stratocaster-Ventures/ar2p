# AR2P: Agent Request-to-Pay

[![CI](https://github.com/JoseCToscano/ar2p/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JoseCToscano/ar2p/actions/workflows/ci.yml)

Let AI assistants buy for you, paid with a CoDi request you approve in your own bank app, inside a spending mandate
the assistant can't exceed.

## See it work

- Video: (link added on submission)
- Pruebas en vivo (proof): real $0.01 CoDi payments by an AI agent on Dec 12, 2026, with redacted screenshots and
  masked logs, in [docs/live-runs.md](docs/live-runs.md#12-dic-2026-pruebas-en-vivo).
- Live dev deployment: the landing page at `https://PLATFORM_HOST/`, the mandate pages at
  `https://PLATFORM_HOST/m/new` and the MCP server at `https://PLATFORM_HOST/mcp` (the stack's `MandateWebUrl` and
  `McpUrl` outputs; the URL is added on submission).

![Landing page](docs/features/img/landing/landing-desktop.jpg)

| Phone verified by a $0.01 CoDi request | Store added after the user approved it in their bank app |
|---|---|
| ![Phone verified](docs/features/img/mandate-web/04-verified-desktop.png) | ![Store approved](docs/features/img/mandate-web/10-store-approved-desktop.png) |

## Why

**Mexico already pays by bank transfer.** SPEI is Banxico's real-time payment rail, and CoDi is request-to-pay on
top of it: a store sends a CoDi request to your phone, and you approve it in your bank app.

**Handing an agent your card is risky and limiting.** A card number is a bearer secret: whoever holds it can spend
it. With CoDi, every payment is a request you approve in your own bank app. No card is stored, nothing for the agent
to leak, and no PCI scope.

**You set the limits, the server enforces them.** Your spending mandate holds a per-purchase cap, daily, weekly and
monthly caps, a store allowlist and the phone that approves. The agent can only *ask* to add a store, and you
confirm it in your bank app. It can never widen its own limits.

## What's in here

- **`dev.ar2p.codi_push`**: a UCP payment handler for CoDi request-to-pay, with JSON Schemas and an approval Action.
- **Spending mandate** (`dev.ar2p.spending_mandate`): caps, allowlist and bound phone, signed by the platform and
  enforced on the server.
- **MCP server**: tools any MCP client can use to find products, check out and pay.
- **`ar2p` Python library**: Pey client with real-money guards, Standard Webhooks verification, mandate engine.

Which open standard each part implements (UCP, MCP and its skills extension, the AP2-style mandate, CoDi over SPEI,
Standard Webhooks): [docs/standards.md](docs/standards.md). Terms are defined once in
[docs/glossary.md](docs/glossary.md).

## How a purchase works

```mermaid
sequenceDiagram
    actor U as You
    participant A as Agent (MCP host)
    participant M as AR2P MCP server
    participant S as Store (UCP, e.g. AR2P Checkout)
    participant P as Pey (CoDi)
    participant B as Your bank app
    U->>A: "Cómprame …"
    A->>M: search_products, create_checkout
    M->>S: UCP catalog search, checkout session
    U->>A: "Sí, págalo"
    A->>M: pay_with_codi(checkout, mandate code)
    M->>M: check the mandate: cap, period limits, allowed store, bound phone
    M->>S: complete + signed purchase authorization
    S->>P: POST /codi/pn (the store's own Pey key)
    P->>B: CoDi request
    U->>B: approve
    P-->>S: codi.pn.payment_received (signed webhook)
    S->>S: order marked paid
    A->>M: get_checkout_status → "Pagado ✓ Pedido #…"
```

The agent never holds a payment method. It can only *ask*, and the server refuses anything outside your mandate
before any CoDi request is sent. A store that isn't allowed yet can only be *requested*, and you approve it with a
$0.01 CoDi request in your bank app ([ADR 004](docs/adr/004-allowlist-grows-only-by-bank-approval.md)).

How it fits together: [docs/architecture.md](docs/architecture.md). All docs: [docs/README.md](docs/README.md).

## Quickstart

Needs uv, lefthook, gitleaks, Node 22 (for the CDK CLI) and Docker.

```sh
make install   # uv sync + git hooks
make up        # DynamoDB Local + a mock of the Pey API (no real money)
make check     # lint, types, tests, cdk synth
```

Tests never touch real money or the real Pey API. Contributors and coding agents: read [CLAUDE.md](CLAUDE.md) first.

## Run the mandate flow locally (no money, no AWS account)

With `make up` running, this drives the real services against the Pey simulator (a test double that never moves
money):

```sh
uv run --all-packages python scripts/mandate_web_e2e.py   # create → $0.01 verified → add a store → edit → revoke
```

[docs/reference/testing.md](docs/reference/testing.md) lists every scenario. §5b runs a full agent purchase on a
deployed stage, with the simulator behind a tunnel (`scripts/dev_agent_run.py`).

## Try it with an agent

1. Create your spending mandate at `https://PLATFORM_HOST/m/new`: your CoDi phone, limits and stores. A $0.01 CoDi
   request verifies the phone, and the page shows your mandate code once.
2. Add the MCP server `https://PLATFORM_HOST/mcp` to your MCP host (a remote MCP server or custom connector; no
   sign-in). If your host signs in custom connectors with OAuth, add `https://PLATFORM_HOST/mcp/auth` instead and
   type your mandate code once on the AR2P sign-in page; then you never paste it into a chat
   ([ADR 011](docs/adr/011-oauth-on-a-second-mcp-url.md)).
3. Ask it to buy something from an allowed store (on `/mcp`, give it your mandate code once). Approve the CoDi
   request in your bank app.

Hosts that support MCP Apps show a live card: "Revisa tu celular" changing to "Pagado ✓ Pedido #…".

## Run your own

To deploy the platform to your own AWS account: [docs/reference/self-host.md](docs/reference/self-host.md). In short,
with AWS credentials in the environment:

```sh
make install && make check
scripts/deploy_clean.sh dev                      # no Pey: every push fails closed
scripts/deploy_clean.sh dev -c peySim=true       # a hosted Pey test double: no money moves
```

then set the platform's pey key and webhook secret in Secrets Manager, and register stores with
`scripts/register_merchant.py`. Store apps (such as AR2P Checkout) point at your platform with their
`ucp_platform_*` deploy flags.

**Real money, no sandbox.** pey has no test environment. Outside prod, live pey needs `-c peyLive=true
-c codiTestPhone=…`, and the client then refuses anything above 0.01 MXN or to another phone. Keep it that way
until you mean it.

## Roadmap

Built for Hackatón México 2026 and running on a dev deployment with a Shopify store. Not built yet:

- **TS SDK** (`@ar2p/sdk`): schema types, validators, the mandate evaluator and a UCP client
  ([protocol.md §5](docs/features/protocol.md)).
- **Cart widget** in the chat, next to the existing pay widget ([mcp-server.md §5](docs/features/mcp-server.md)).
- **Per-IP limits** (60 tool calls per minute) and Lambda Powertools metrics and tracing.
- **Platform registration endpoint** for store apps, replacing the operator script.
- **Strict JCS** canonicalization for mandate signatures (Q-JWS-JCS in [open-questions.md](docs/open-questions.md)).
- Remaining scripted scenarios (E5–E9, E13) and red-team prompts against a deployed stage.

Changes so far: [CHANGELOG.md](CHANGELOG.md).

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
