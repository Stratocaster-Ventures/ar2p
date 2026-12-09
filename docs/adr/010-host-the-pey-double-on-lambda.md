# 010: Host the Pey double on Lambda for dev

Status: accepted (Dec 8, 2026). Amends [ADR 009](009-pey-double-on-a-deployed-stage.md): the tunnel setup stays
as a fallback.

## Context

ADR 009 points the deployed dev stage at the Pey simulator. The simulator runs on the maintainer's laptop behind
two cloudflared quick tunnels: one for the platform key, one for the store's key (`scripts/sim_demo.py`). When the
laptop sleeps or a tunnel rotates, the dev demo breaks. Judges will try it after Dec 12, when nobody is watching.
The simulator must therefore run in AWS on non-prod stages, at free-tier cost, without a VPC or NAT.

What makes this harder:

- Each double signs its webhooks with the real webhook secret of the key it stands in for:
  - The platform's secret is `/{stage}/ar2p/pey-webhook-secret` in this stack.
  - The store's secret is a KMS-encrypted attribute in the checkout app's `Shops` table. Its key policy lets only
    the checkout Lambdas decrypt it, per attribute.
- The simulator's "pays after N s" was a `threading.Timer` in a long-lived process. ADR 009 rejected Lambda for
  that reason.

## Decision

- **One hosted double, in the platform stack, with two tenants.** `-c peySim=true` (non-prod only) adds
  `HostedPeySim` (`infra/ar2p_infra/hosted_sim.py`). It has its own HTTP API (5 rps, burst 10), a Lambda
  (`pey_sim.aws.handler`), an on-demand DynamoDB table (TTL 7 days), an SQS queue with a DLQ (alarmed) and two
  Secrets Manager secrets: the store secret copy and an access token. Requests under `/platform/…` stand in for the platform key. Requests under `/store/…`
  stand in for the dev store's key. A tenant sees only its own transactions, as two Pey keys would.
- **Platform tenant:** signs with the platform webhook secret through a `grant_read` in the same stack, and posts
  to this stack's `/webhooks/pey/platform`. The mandate web gets `PEY_BASE_URL=<sim>/platform` and
  `CODI_TEST_PHONE=0000000001`. It sends the double's access token (below), never the platform's Pey key.
- **Store tenant:** signs with a **sim-only copy** of the store's `whsec_`. The operator puts it into the stack's
  `PeySimStoreSecretArn` once, from a hidden prompt, as `sim_demo.py` already asks. It posts to
  `-c peySimStoreHookUrl=https://<app>/pey/webhooks/<shopKey>`. Without that URL, the stage has no store
  tenant. The checkout app deploys with `-c pey_base_url=<PeySimStoreUrl> -c peySimTokenSecretArn=<PeySimTokenSecretArn>`.
  Its key policy and Shops table don't change. Its only code change is the token (ar2p-checkout #33).
- **An access token guards the double.** Its API is public, and its store tenant signs with a copy of the store's
  real `whsec_`. With any bearer accepted (the fake key `sim-key-not-real` is public in this repo), anyone could
  `POST /store/codi/pn` with a chosen `chargeId` and amount and get a validly signed "paid" webhook. If the
  checkout app were on live Pey at that moment, it would mark a real order paid. So the stack generates a
  40-character token (`PeySimTokenSecretArn`). The double accepts only that bearer (constant-time compare), and
  the mandate web and the checkout app read it from Secrets Manager at runtime in place of the fake key. It is
  never in env vars, context values or logs: only its ARN is.
- **Tenants are built independently, on first use.** A tenant whose secret isn't a `whsec_` answers `503
  SIMULATOR_NOT_CONFIGURED` and doesn't take the other tenant down. For example, the store secret's random
  initial value before seeding only fails `/store/…`: the platform pages and their delayed approvals keep
  working. A failed build isn't cached, so seeding the secret fixes the next request.
- **"Pays after 8 s" is an SQS message with `DelaySeconds=8`** that comes back to the same function (batch size
  1):
  1. A conditional update moves the transaction `PENDING → PAID`. A redelivery keeps the first `datePaid` and
     `trackingKey`.
  2. The function posts the webhook with `webhook-id = msg_<transactionId>`.
  3. On a network error or a 5xx it raises. SQS retries up to 5 times, then the message goes to the DLQ
     (`PeySimDlq` alarm). A retry repeats the same `webhook-id`, so the receiver's dedupe drops it.
- **Never on prod and never with live Pey:**
  - Synth fails for `peySim` on prod, together with `peyLive`, together with `pey_base_url`, and for a
    `peySimStoreHookUrl` that isn't https.
  - The Lambda refuses to start with `STAGE=prod`.
  - The double never calls Pey. The only phone it can charge is the placeholder.
- The simulator code is shared. `server.dispatch` routes for both the local server and Lambda. State (`Store`)
  and the timer (`Schedule`) plug in: memory and `threading.Timer` locally, DynamoDB and SQS on Lambda. Every
  knob keeps working, with one exception. On Lambda, knob `0007` sends its two redeliveries before the create
  response instead of after it.

## Alternatives

| Option | Why not |
|--------|---------|
| (a) A double per stack, the store's inside the checkout stack, decrypting the real attribute | It adds a new principal to the store CMK's key policy, and that principal is a test double. The checkout stack would also have to bundle `tools/pey_sim`, which `vendor/ar2p` doesn't link. That means two deployments and two copies of the same infra. |
| (b) A sim-only secret, accepted by the receivers next to the real one | Every receiver would verify against a second secret on non-prod. That weakens the verification path the real Pey uses, and it changes the checkout app. |
| (c) One hosted double with an operator-seeded copy of the store secret and an access token (**chosen**) | Costs one manual seed per stage and supports one store per stage. The copy is a dev secret in a second place in the same account, readable only by the sim's role. The token costs a small change in each client. |
| (c′) Put the token in the URL path instead of a bearer header | No client code change, but the token would then live in Lambda env vars, CloudFormation templates and deploy commands. |
| (d) Keep the laptop, with a named tunnel for a stable URL | The laptop still has to stay awake. That is the failure we are fixing. |
| EventBridge Scheduler for the delay | It needs one schedule per payment plus a role. SQS `DelaySeconds` already gives retries and a DLQ in one queue. |

## Consequences

- Dev works 24/7 on the double. Switching to live is a redeploy without `peySim`, since `peyLive` and `peySim`
  are exclusive. That deletes the sim's resources, including the store secret copy and the token, so
  switching back means seeding the store secret again.
- **Teardown order matters.** The double must go before the checkout app goes back to live Pey: first deploy the
  platform without `peySim`, then the checkout app with `peyLive`. A store secret copy must never outlive the
  hosted setup.
- The store secret is generated with a random name, so turning the double off and on never collides with a
  secret that Secrets Manager still holds for deletion. Its initial value is refused (`check_secret`) until the
  operator seeds it. Until then the store tenant answers 503, the platform tenant keeps working, and the value
  is never logged.
- The sim's API is public, but without the token it only answers 401 (and `/healthz`). The stage throttle caps
  the cost of unauthenticated calls. Anyone holding the token can still make the double sign webhooks for both
  keys: today that means the mandate web's and the checkout app's roles, plus whoever can read the secret in
  the account.
- One store per stage. A second dev store would need a tenant per shop.
- Runbook: `reference/testing.md` §5c. `scripts/sim_demo.py` stays for local recordings.
