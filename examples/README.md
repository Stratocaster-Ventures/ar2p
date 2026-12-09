# Examples

## Connect an MCP client

The AR2P MCP server is a remote MCP server over Streamable HTTP at `https://PLATFORM_HOST/mcp`, with no sign-in
([mcp-server.md §10](../docs/features/mcp-server.md#10-setup-in-mcp-clients)).
[`mcp-client-config.json`](mcp-client-config.json) is the `mcpServers` block that clients with a JSON config
accept; replace `PLATFORM_HOST`. In chat apps, add the same URL as a custom connector with no authentication.

The server holds no payment method. The user gives the assistant their spending-rules code (`MDT-XXXX`, shown once
when the rules are created) and the assistant passes it as `mandate_code` to the money tools. Treat the code as a
secret.

## Scripted purchase

[`scripted_purchase.py`](scripted_purchase.py) runs one purchase with the official `mcp` client: `search_products`
→ `create_checkout` → you confirm → `pay_with_codi` → `get_checkout_status` until it ends.

```sh
# a local server (see scripts/mcp_smoke.py for how to start one)
AR2P_MANDATE_CODE=MDT-XXXX uv run --all-packages python examples/scripted_purchase.py \
    http://127.0.0.1:8765/mcp STORE_ID "sudadera"
```

It refuses a non-local URL unless `AR2P_EXAMPLE_ALLOW_REMOTE=1`: on a deployment that talks to live Pey,
`pay_with_codi` sends a real CoDi request to the phone bound to the mandate. For a read-only check of a server, use
`scripts/mcp_smoke.py`.
