# `ar2p_mcp`: the agent-facing MCP server

Spec: `docs/features/mcp-server.md`. Decision on payment idempotency:
`docs/adr/006-one-payment-request-per-checkout.md`.

| Module | What |
|--------|------|
| `server.py` | `create_app` (stateless Streamable HTTP at `/mcp`, Host allowlist, `GET /mcp` → 405), the server `instructions`, the UCP platform profile at `/.well-known/ucp` (public JWK) |
| `tools.py` | The 10 P0 tools: descriptions, annotations, `isError` + `reason` mapping, unknown arguments refused |
| `service.py` | Non-money tools: mandate code check (Argon2, wrong-code lock), stores, catalog, cart, rules, store requests |
| `payments.py` | `pay_with_codi`, `resend_codi_request`, `get_checkout_status`: evaluate, claim, reserve, sign, `complete`, reconcile |
| `stores.py` / `dynamo.py` | Records, store interfaces, in-memory and DynamoDB implementations |
| `deps.py` | Wiring: DynamoDB + KMS on Lambda, in-memory + local key elsewhere (refused in prod) |

The library side is in `packages/py/ar2p/src/ar2p/`: `ucp.py` (UCP REST client), `jws.py` (ES256 compact JWS,
`LocalSigner`/`KmsSigner`), `mandate/authorization.py` (purchase authorization sign + business verify).

## Money path invariants

- The payer phone is decrypted from the stored mandate (`phoneEnc`, KMS, encryption context = mandate id) and
  checked against the mandate's `phone_binding`. The amount is the merchant's checkout total. No tool has a phone or
  amount input, and unknown arguments are rejected by schema.
- A refusal never calls the merchant. The spend is reserved before `complete`, confirmed only when the merchant says
  `completed` with an order, released on expiry, failure or cancel.
- One live request per checkout (ADR 006). Retries replay the stored Action.
- If the merchant total differs from the total the user was shown, `pay_with_codi` refuses with `PRICE_CHANGED`.

## Run locally

Unit, contract and property tests: `make test` (store tests also run against DynamoDB Local when
`DYNAMODB_ENDPOINT` answers).

Agentic run (real server over HTTP, two fake UCP merchants, the Pey simulator, DynamoDB Local):

```bash
export AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AWS_DEFAULT_REGION=us-east-1
export DYNAMODB_ENDPOINT=http://localhost:8011            # any DynamoDB Local
uv run python scripts/local_tables.py --endpoint $DYNAMODB_ENDPOINT --prefix "e2e-$(date +%s)-" > /tmp/t.env
# Pey simulator (tools/pey_sim): PEY_SIM_PORT=8095 PEY_SIM_PAY_AFTER_SECONDS=2 python -m pey_sim
(set -a; . /tmp/t.env; PLATFORM_HOST=127.0.0.1 STAGE=local uv run uvicorn ar2p_mcp.server:app --port 8770) &
uv run python scripts/fake_ucp_merchant.py --port 8771 --platform-profile http://127.0.0.1:8770/.well-known/ucp \
  --pey-sim http://127.0.0.1:8095 &
uv run python scripts/fake_ucp_merchant.py --port 8772 --handler-id codi_push_tienda_dos --name "Tienda Dos" \
  --platform-profile http://127.0.0.1:8770/.well-known/ucp --pey-sim http://127.0.0.1:8095 &
(set -a; . /tmp/t.env; MCP_URL=http://127.0.0.1:8770/mcp STORE1_URL=http://127.0.0.1:8771 \
  STORE2_URL=http://127.0.0.1:8772 uv run python scripts/mcp_agentic.py)
```

## Seams left for later PRs

- **Widgets (MCP Apps):** results are pydantic models; bind `ui://ar2p/cart.html` to `create_checkout`/`update_checkout`
  and `ui://ar2p/pay.html` to the money tools and `get_checkout_status` in `tools.py` (`@apps.tool`).
- **Mandate web:** owns `Mandates` writes (code hash, `phoneEnc` via `KmsPhoneCipher.encrypt`) and `StoreRequests`
  status changes (`PENDING → PUSH_SENT → APPROVED|DECLINED|EXPIRED`); links are built in `Service.*_url`.
- **OAuth (S20, ADR 011, shipped):** `/mcp/auth` runs the same tools behind a bearer token (`oauth.py` provider,
  `oauth_web.py` routes and login page). Tools get the mandate through `Service.mandate_for(code)`: the token's
  subject wins, else the code is verified. `create_app(..., oauth_issuer=...)` turns it on (`OAUTH_ISSUER`, plus
  `OAUTH_TABLE` on Lambda).
