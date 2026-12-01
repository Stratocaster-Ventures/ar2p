# AR2P: Agent Request-to-Pay

Let AI agents buy for you, paid with a CoDi push you approve in your bank app, inside a spending mandate the agent
can't exceed.

- **`dev.ar2p.codi_push`**: a UCP payment handler for CoDi request-to-pay.
- **Spending mandate**: per-purchase and per-period caps, a merchant allowlist and a bound phone, enforced on the
  server, never by the model.
- **MCP server**: tools any MCP client can use to check out and pay.

Status: under construction for Hackatón México 2026.

## Develop

```sh
make install   # needs uv, lefthook, gitleaks, Node 22 (for the CDK CLI), Docker
make check     # lint, types, tests, cdk synth
make up        # DynamoDB Local + Pey API mock
```

Tests never touch real money. See `CLAUDE.md`.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
