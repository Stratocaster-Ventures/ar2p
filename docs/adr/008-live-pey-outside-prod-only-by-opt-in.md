# 008: Live Pey outside prod only by explicit opt-in

Status: accepted (Dec 2, 2026)

## Context

Pey has no sandbox: every call to `https://api.pey.mx` can move real money and ring a real phone. Until now every
non-prod stage got either the local simulator or a `NoPey` stub, so the deployed dev stack could never reach Pey.
That was safe, but it also meant the $0.01 phone verification ([mandate.md](../features/mandate.md), US-02) and the
store approval push ([ADR 004](004-allowlist-grows-only-by-bank-approval.md)) could not be tried end to end before a
prod stage exists. The maintainer chose (Dec 2) a dev opt-in over standing up prod early.

## Decision

- A non-prod stage reaches live Pey only when deployed with `-c peyLive=true -c codiTestPhone=<10 digits>`. The stack
  then sets `PEY_LIVE=1` and `CODI_TEST_PHONE` on the mandate web Lambda. Without `peyLive`, nothing changes:
  `NoPey` fails every push closed.
- `peyLive=true` without a 10-digit `codiTestPhone` fails `cdk synth`; `PEY_LIVE=1` without `CODI_TEST_PHONE` fails
  client construction. The phone is passed at deploy time and never committed.
- The `PeyClient` non-prod guards stay on: at most $0.01 per request and only `CODI_TEST_PHONE` as payer.
- Turning it on is the maintainer's "go live"; turning it off is a redeploy without the flag.
- Prod is unchanged. The checkout app (`ar2p-checkout`) mirrors the same flag for its worker.

## Alternatives

| Option | Why not |
|--------|---------|
| Deploy a prod stage now | No $0.01 cap or phone allowlist; new URLs and app config. Right for the final demo, too much risk for first live tests. |
| Live tests only from a laptop script | Doesn't exercise the deployed Lambdas, IAM, secrets and webhooks. |
| Raise the cap on dev | Not needed for verification pushes ($0.01). A cap change stays a separate explicit decision. |

## Consequences

- The dev stack can run the live checklist (`reference/testing.md` §live) against the real deployment.
- The test phone sits in the Lambda environment and the CloudFormation template of the maintainer's own AWS account
  (not in git). Logs keep masking it.
- Real-amount demos still need prod or an explicit cap change.
