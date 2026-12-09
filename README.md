# AR2P: Agent Request-to-Pay

[![CI](https://github.com/JoseCToscano/ar2p/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JoseCToscano/ar2p/actions/workflows/ci.yml)

Let AI assistants buy for you, paid with a CoDi request you approve in your own bank app, inside a spending mandate
the assistant can't exceed.

## Why

**Mexico already pays by bank transfer.** SPEI is Banxico's real-time payment rail, and CoDi is request-to-pay on
top of it: a merchant sends a payment request to your phone, and you approve it in your bank app.

**Handing an AI assistant your card is scary and limiting.** A card number is a bearer secret: whoever holds it can
spend it. With CoDi, every payment is a request you approve in your own bank app. No card is stored, nothing for the
assistant to leak, and no PCI scope.

**The assistant is on a leash you control.** You set a spending mandate: a per-purchase cap, daily, weekly and
monthly caps, a merchant allowlist, and the phone that approves. The server enforces it, not the model. The assistant
keeps track of the allowlist and *asks* you before a new store gets added, and you confirm in your bank app. It can
never widen its own limits.

## What's in here

- **`dev.ar2p.codi_push`**: a UCP payment handler for CoDi request-to-pay, with JSON Schemas and an approval Action.
- **Spending mandate** (`dev.ar2p.spending_mandate`): caps, allowlist and bound phone, signed by the platform and
  enforced on the server.
- **MCP server**: tools any MCP client can use to find products, check out and pay.
- **`ar2p` Python library**: Pey client with real-money guards, Standard Webhooks verification, mandate engine.

## How a purchase works

```mermaid
sequenceDiagram
    actor U as You
    participant A as AI assistant (MCP host)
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
    P->>B: CoDi payment request
    U->>B: approve
    P-->>S: codi.pn.payment_received (signed webhook)
    S->>S: order marked paid
    A->>M: get_checkout_status → "Pagado ✓ Pedido #…"
```

The assistant never holds a payment method. It can only *ask*, and the server refuses anything outside your mandate
before any request is sent. A store that isn't allowed yet can only be *requested*, and you approve it with a
$0.01 CoDi request in your bank app ([ADR 004](docs/adr/004-allowlist-grows-only-by-bank-approval.md)).

How it fits together: [docs/architecture.md](docs/architecture.md). All docs: [docs/README.md](docs/README.md).

## Try it with an assistant

1. Create your spending rules at `https://<platform>/m/new`: your CoDi phone, limits and stores. A $0.01 CoDi
   request verifies the phone, and the page shows your rules code once.
2. Add the MCP server `https://<platform>/mcp` to your assistant (a remote MCP server or custom connector; no sign-in).
3. Ask it to buy something from an allowed store and give it your code. Approve the request in your bank app.

Hosts that support MCP Apps show a live card: "Revisa tu celular" changing to "Pagado ✓ Pedido #…".

## See the spending-rules flow locally (no money, no account)

With `make up` running, this drives the real services against the Pey simulator (a test double that never moves
money):

```sh
uv run --all-packages python scripts/mandate_web_e2e.py   # rules: create → $0.01 verified → add a store → edit → revoke
```

`docs/reference/testing.md` lists every scenario. §5b runs a full agent purchase on a deployed stage, with
the simulator behind a tunnel (`scripts/dev_agent_run.py`).

Status: built for Hackatón México 2026; in use on a dev deployment with a Shopify store.

## Quickstart

Needs uv, lefthook, gitleaks, Node 22 (for the CDK CLI) and Docker.

```sh
make install   # uv sync + git hooks
make up        # DynamoDB Local + a mock of the Pey API (no real money)
make check     # lint, types, tests, cdk synth
```

Tests never touch real money or the real Pey API. Contributors and coding agents: read [CLAUDE.md](CLAUDE.md) first.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
