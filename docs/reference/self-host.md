# Run your own AR2P platform

How to deploy the AR2P platform (MCP server, spending-rules pages `/m`, landing, platform pey webhook) to your own
AWS account. Day-2 operations are in the [runbook](runbook.md). The Shopify side is a separate app, AR2P Checkout,
with its own self-host guide in its repo.

> **Real money, no sandbox.** pey has no test environment: a live call moves real money and sends a real CoDi request
> to a real phone. Outside prod the platform fails closed: with no Pey flag every push fails, and with
> `-c peyLive=true` the Pey client refuses any amount above 0.01 MXN (`max_live_amount`, default `0.01`) and any phone
> but `codiTestPhone`. The platform's own key only ever sends $0.01 requests (phone verification and store approval).
> Keep it that way until you mean it.

## 1. What depends on what

- This repo is the open core. Apps depend on it, never the reverse.
- **AR2P Checkout** (the Shopify app) bundles the `ar2p` library from a local checkout of this repo, and its UCP
  endpoint trusts purchase authorizations signed by your platform. Give it your platform's profile URL, issuer and
  public key (its `ucp_platform_*` flags, §5).
- Without a store app the platform still runs: the mandate pages and the MCP server work, but `list_stores` is empty
  until you register a store (§5).

## 2. Prerequisites

- An **AWS account** with credentials in the environment, and CDK bootstrapped once in your Region
  (`npx aws-cdk@2.1149.0 bootstrap`).
- **Python 3.12** and **uv**; **lefthook** and **gitleaks** (git hooks); **Docker** (for `make up`).
- **Node 22**, only for the CDK CLI (`npx aws-cdk@2.1149.0`). No Node code is deployed.
- A **pey account** with CoDi enabled and an API key for the platform, separate from any store's key: pey allows one
  webhook URL per key (request access from pey).

## 3. Clone, install, check

```sh
git clone https://github.com/Stratocaster-Ventures/ar2p
cd ar2p
make install   # uv sync + lefthook hooks
make check     # lint, types, tests, cdk synth -c stage=dev (no AWS credentials needed)
make up        # optional: DynamoDB Local + a Pey mock, for local runs (no real money)
```

## 4. Deploy

Deploy only with the script, never from a working tree:

```sh
scripts/deploy_clean.sh <stage> [-c key=value ...]
```

`<stage>` is `dev` or `prod` (stack `AR2PPlatform-<stage>`). The script makes a fresh detached worktree of
`origin/main`, runs `make check`, synthesizes, uploads missing assets, deploys with `--require-approval broadening`,
tags the stack `commit=<sha>` and removes the worktree. It sets `stage` and `gitSha` itself; don't pass them. A change
that broadens IAM or KMS stops without a TTY after printing its diff; rerun with `CDK_REQUIRE_APPROVAL=never` only
after reading it.

### Context flags

All values are public; secrets stay in Secrets Manager. A redeploy needs every flag the stack runs with.

| Flag | What it does |
|------|--------------|
| `peyLive=true` + `codiTestPhone=<10 digits>` | Non-prod only: live pey, $0.01 and that phone only ([ADR 008](../adr/008-live-pey-outside-prod-only-by-opt-in.md)). Synth fails without the phone |
| `pey_base_url=https://…` | Non-prod only: a pey test double behind a tunnel; fake key, phone `0000000001` only, no money moves ([ADR 009](../adr/009-pey-double-on-a-deployed-stage.md)). Exclusive with `peyLive` |
| `peySim=true` | Non-prod only: host that double in the stack ([ADR 010](../adr/010-host-the-pey-double-on-lambda.md)). Optional `peySimStoreHookUrl=https://…` gives its store tenant a webhook target. Exclusive with `peyLive` and `pey_base_url` |
| `customDomain=<host>` | A second entry point (certificate, API Gateway custom domain) for the landing, `/m` and `/mcp`. `PLATFORM_HOST` stays the execute-api host, so store apps' flags don't change ([custom-domain.md](custom-domain.md)) |
| `privacyResponsible`, `privacyAddress`, `privacyContact` | Who answers privacy (ARCO) requests, shown on the privacy notice. Required on prod |

With no Pey flag, a non-prod stack has no Pey (every push fails closed). Prod is live by stage: it ignores `peyLive`
and `pey_base_url` and refuses `peySim`.

## 5. After the first deploy

1. **Set the platform's pey secrets.** CDK creates `/<stage>/ar2p/pey-api-key` and `/<stage>/ar2p/pey-webhook-secret`
   with placeholder values; set the real ones by hand without echoing them ([runbook §4.1](runbook.md#41-set-a-value-without-echoing-it)).
2. **Point the platform key's webhook** in portal.pey.mx at the `PlatformWebhookUrl` output
   (`https://<PLATFORM_HOST>/webhooks/pey/platform`), then store its `whsec_…` secret (step 1).
3. **Note the outputs:** `McpUrl` (add it to an MCP host), `MandateWebUrl` (where users create spending rules),
   `MerchantsTable`, `AlertsTopicArn` (subscribe to it).
4. **Give store apps your platform identity.** For AR2P Checkout:
   - `ucp_platform_profile` = `https://<PLATFORM_HOST>/.well-known/ucp`
   - `ucp_platform_issuer` = `https://<PLATFORM_HOST>`
   - `ucp_platform_jwks` = `{"keys":[…]}`, the `keys[]` of that profile (the ES256 public key)
5. **Register each store** so the MCP server lists it. The script writes it `verified` only if the store's UCP profile
   advertises `dev.ar2p.codi_push` with that handler id ([mcp-server.md §7](../features/mcp-server.md#7-merchant-registry)):

   ```sh
   uv run --all-packages python scripts/register_merchant.py --id <handler id> --name "<store name>" \
     --url https://<store> --profile-url https://<APP_HOST>/s/<shopKey>/ucp/profile --table <MerchantsTable>
   ```

Check what's running: `aws cloudformation describe-stacks --stack-name AR2PPlatform-<stage> --query 'Stacks[0].Tags'`.
