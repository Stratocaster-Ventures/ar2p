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
  (`pey_sim.aws.handler`), an on-demand DynamoDB table (TTL 7 days), an SQS queue with a DLQ (alarmed) and a
  Secrets Manager secret. Requests under `/platform/…` stand in for the platform key. Requests under `/store/…`
  stand in for the dev store's key. A tenant sees only its own transactions, as two Pey keys would.
- **Platform tenant:** signs with the platform webhook secret through a `grant_read` in the same stack, and posts
  to this stack's `/webhooks/pey/platform`. The mandate web gets `PEY_BASE_URL=<sim>/platform` and
  `CODI_TEST_PHONE=0000000001`. As in ADR 009, it sends the fake key.
- **Store tenant:** signs with a **sim-only copy** of the store's `whsec_`. The operator puts it into the stack's
  `PeySimStoreSecretArn` once, from a hidden prompt, as `sim_demo.py` already asks. It posts to
  `-c peySimStoreHookUrl=https://<app>/pey/webhooks/<shopKey>`. The checkout app deploys unchanged with
  `-c pey_base_url=<PeySimStoreUrl>`. Its key policy, code and Shops table don't change.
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
| (c) One hosted double with an operator-seeded copy of the store secret (**chosen**) | Costs one manual seed per stage and supports one store per stage. The copy is a dev secret in a second place in the same account, readable only by the sim's role. |
| (d) Keep the laptop, with a named tunnel for a stable URL | The laptop still has to stay awake. That is the failure we are fixing. |
| EventBridge Scheduler for the delay | It needs one schedule per payment plus a role. SQS `DelaySeconds` already gives retries and a DLQ in one queue. |

## Consequences

- Dev works 24/7 on the double. Switching to live is a redeploy without `peySim`, since `peyLive` and `peySim`
  are exclusive. That deletes the sim's resources, so switching back means seeding the store secret again.
- The store secret is generated with a random name, so turning the double off and on never collides with a
  secret that Secrets Manager still holds for deletion. Its initial value is refused (`check_secret`) until the
  operator seeds it. The failure shows up as an HTTP 500 on the store's first push, and the value is never logged.
- The sim's API is public (like a tunnel URL). Anyone who finds it can only create fake payments that pay fake
  pushes on a dev stage. The stage throttle caps the cost.
- One store per stage. A second dev store would need a tenant per shop.
- Runbook: `reference/testing.md` §5c. `scripts/sim_demo.py` stays for local recordings.
