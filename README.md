# AR2P: Agent Request-to-Pay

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

How it fits together: [docs/architecture.md](docs/architecture.md). All docs: [docs/README.md](docs/README.md).

Status: under construction for Hackatón México 2026.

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
