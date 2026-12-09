# 009: A deployed non-prod stage may point at a Pey double

Status: accepted (Dec 4, 2026); amended by [ADR 010](010-host-the-pey-double-on-lambda.md) (the double runs on Lambda)

## Context

The first live test on dev (Dec 4) reached Pey, which refused the push with `INVALID_STATE`: the receiving CoDi
account was still pending its Banxico registration (up to 5 business days). The demo still has to be recorded
in a way that shows the real deployment, a real Shopify store and a real MCP host. Until now only a local run
could use the Pey simulator, and the deployed stage had no way to reach a double.

## Decision

- `-c pey_base_url=https://…` on a non-prod stage sets `PEY_BASE_URL` on the mandate web, plus
  `CODI_TEST_PHONE=0000000001` (the simulator's "pays after N s" placeholder). The checkout app's
  `pey_base_url` context does the same for its worker and UCP API.
- Outside prod, any `PEY_BASE_URL` makes the client send the fake key `sim-key-not-real`. A real key never goes
  to a double, so it never crosses the tunnel either.
- Synth fails for a non-https URL, for any `pey.mx` host, or when `peyLive=true` is set as well. Prod ignores the
  context.
- The simulator runs on the maintainer's machine behind a tunnel and signs its webhooks with the stage's webhook
  secrets, which it reads at start-up and never logs. Run book: `docs/reference/testing.md` §5b.
- Every frame of a video that shows a simulated payment says so (the simulator's own rule).

## Alternatives

| Option | Why not |
|--------|---------|
| Record only the local scripted run | Shows neither the real store nor a real agent host; a weak demo. |
| Host the simulator on Lambda | Its "pays after N s" timer and webhook sender need a long-lived process; a rewrite for a demo. |
| Let the double keep the real key | The key would cross a third-party tunnel. No gain, since the simulator accepts any key. |

## Consequences

- Switching dev between live and the double is a redeploy (`peyLive` or `pey_base_url`, never both).
- While the double is on, dev can't charge anyone: the only phone it allows is a placeholder.
- A quick tunnel's URL changes on every start, so each recording session redeploys once.
