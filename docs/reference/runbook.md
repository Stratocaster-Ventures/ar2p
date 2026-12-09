# Operator runbook (platform)

What to do when an alarm fires, a push is stuck, a mandate code leaks, a secret must rotate, or a store must go.
Every step names the code it relies on. Where no control exists, the step says so and gives the real fallback;
those gaps are also in [open-questions.md](../open-questions.md).

Ground rules for every step:

- AWS commands run with a maintainer's credentials (`--profile <profile>`), in the project's selected Region.
  `<stage>` is `dev` or `prod`; the stack is `AR2PPlatform-<stage>` (`infra/app.py`).
- Never print a secret. Check a value exists with `test -n "$VAR" && echo set`; never `echo`, `env` or `printenv`.
- Never paste a log line, mandate id, approval id, phone or code into a public issue or PR.
- No step here calls Pey with money. Polling a transaction (`GET /transaction/{id}`) is a read.

## 0. Find the resources

Log groups and tables have CloudFormation-generated names. List them once per stage:

```sh
aws cloudformation describe-stack-resources --stack-name AR2PPlatform-<stage> \
  --query "StackResources[?ResourceType=='AWS::Logs::LogGroup' || ResourceType=='AWS::DynamoDB::Table'].[LogicalResourceId,PhysicalResourceId]" \
  --output table
```

- `McpServerLogs…`: the MCP server (`services/mcp`). `MandateWebLogs…`: the mandate pages and the platform Pey
  webhook (`services/mandate_web`). Both keep 14 days (`platform_stack.py`).
- Tables: `Mandates…`, `Approvals…`, `StoreRequests…`, `Merchants…` and others (`platform_stack.py` `_tables`).
  The stack also outputs `MerchantsTable` and `AlertsTopicArn`.

Both services log one JSON object per line. Only whitelisted keys are written:

- Always: `level`, `message`, `logger`, and `exc_type` when there's an exception.
- MCP server (`ar2p_mcp.deps.JsonFormatter`): `event`, `tool`, `mandate`, `store`, `reason`, `ms`, `checkout`,
  `state`, `error`, plus the library's keys below.
- Mandate web (`ar2p_mandate_web.web.WebJson`, which *replaces* the MCP list): `event`, `mandate`, `chargeId` (the
  approval id), `transactionId`, `kind`, `via`, `reason`, `phone` (masked), `status`, `path`, `peyType`,
  `peyStatus`, `requestId` (Pey's, on `push.failed`), `attempt`, `fields`, `webhookId`.
- Both services also format the library's loggers (`ar2p.pey`: `pey.push.create`, `pey.create.outcome_unknown`,
  `pey.create.recovered`, `pey.retry`, `pey.unknown_fields`; `ar2p.webhooks`), keys `chargeId`, `transactionId`,
  `phone` (masked), `path`, `status`, `attempt`, `fields` (names only), `webhookId`.

`mandate` is a 12-hex hash of the mandate id (`mandate_hash`), not the id. In Logs Insights, always name the fields
you want. Don't select `phone` or `@message`, so no masked phone or free text ends up in a screenshot.

**Gap:** `_push` passes `peyType`, `peyStatus` and `requestId` on `push.failed`, but `WebJson` drops them (not
whitelisted), so the log says only `reason` (`PeyError` or `PeyGuardError`). Pey's status and request id for a
refused push aren't in the logs today. `path` is whitelisted but nothing logs it.

## 1. Alarms

All alarms are in `infra/ar2p_infra/platform_stack.py` `_alarms`. Each fires when the metric is above its threshold
in one 5-minute period. Missing data counts as OK. Every alarm notifies the SNS topic `ar2p-<stage>-alerts`.

**Gap:** the topic has no subscription in code (`_alarms` docstring). Check one exists, or alarms reach no one:

```sh
aws sns list-subscriptions-by-topic --topic-arn <AlertsTopicArn output> --query 'Subscriptions[].Protocol'
```

| Alarm | Fires when | Log group to open first |
|-------|------------|-------------------------|
| `Api5xx` | HTTP API 5xx > 0 | both (no request path is logged; check each) |
| `McpServerErrors` | MCP Lambda errors > 0 | `McpServerLogs…` |
| `MandateWebErrors` | Mandate web Lambda errors > 0 | `MandateWebLogs…` |
| `PushNeedsAttention` | log event `push.needs_attention` > 0 | `MandateWebLogs…` (section 2) |
| `WebhookRejected` | log event `webhook.rejected` > 5 | `MandateWebLogs…` |

### Api5xx

Both Lambdas run behind the Lambda Web Adapter, so an app exception becomes an HTTP 500 and not a Lambda error
(comment in `_alarms`). Check:

1. Errors the app logged, by event:

   ```
   fields @timestamp, level, event, reason, exc_type
   | filter level = "ERROR" or ispresent(exc_type)
   | sort @timestamp desc
   | limit 50
   ```

2. Unhandled exceptions. Uvicorn prints these as plain-text tracebacks, outside the JSON formatter. Find the
   stream first, then read the traceback in the console. Don't copy it anywhere public.

   ```
   fields @timestamp, @logStream
   | filter @message like /Traceback/
   | sort @timestamp desc
   | limit 20
   ```

3. A 500 on every mandate web request right after a deploy or a cold start usually means `from_env()` failed
   (`services/mandate_web/src/ar2p_mandate_web/deps.py`). For example, a missing table env var on a deployed stage,
   a secret it can't read, or `PEY_LIVE=1` without `CODI_TEST_PHONE`.

### McpServerErrors / MandateWebErrors

These are crashes, timeouts and out-of-memory, not app exceptions. The MCP timeout is 28 s and the mandate web
timeout is 20 s, both with 512 MB (`platform_stack.py`).

```
fields @timestamp, @requestId, @duration, @maxMemoryUsed
| filter @type = "REPORT"
| sort @duration desc
| limit 20
```

```
fields @timestamp, @requestId
| filter @message like /Task timed out/
| limit 20
```

A mandate web timeout is often a slow Pey call. A push create has an 8 s client timeout (`platform_stack.py`
comment). Its outcome is then unknown: the code logs `push.outcome_unknown` and never resends (`flows.py`
`_push`).

### WebhookRejected

The platform webhook returns 400 and logs `webhook.rejected` when the Standard Webhooks signature doesn't verify
(`app.py` `webhook`). A single rejection is usually a scanner, which is why the threshold is 5.

```
fields @timestamp, event
| filter event = "webhook.rejected"
| stats count() by bin(5m)
```

- A spike right after a secret change means the Lambda holds a different secret than Pey signs with (section 4).
- Steady rejections with no change on our side means Pey may have regenerated the secret. Changing the webhook URL
  in the Pey portal does that (Q-PEY-KEYS).
- Payments still settle while webhooks fail. The waiting page polls Pey (`flows.py` `refresh`). Pushes nobody polls
  stay unsettled (section 2.2).
- Also check `webhook.unknown_charge`: a signed event whose `chargeId` isn't in `Approvals`.

## 2. Pushes that need a human

### 2.1 `push.needs_attention` (payment mismatch)

`Flows.settle` (`services/mandate_web/src/ar2p_mandate_web/flows.py`) logs it at error level and **applies
nothing** when a paid push:

- has an amount other than $0.01 (`AMOUNT`), or
- has a transaction id that differs from the one stored on the approval.

The approval keeps its status, so it isn't marked `PAID` and the mandate isn't activated, extended or changed.

1. Get the approval id and the transaction:

   ```
   fields @timestamp, chargeId, transactionId, kind, via
   | filter event = "push.needs_attention"
   | sort @timestamp desc
   ```

2. Read the approval. The record is JSON in `doc`; `txn_id`, `status`, `kind` and `mandate_id` are inside
   (`dynamo_repo.py` `DynamoApprovals`):

   ```sh
   aws dynamodb get-item --table-name <Approvals table> --key '{"approvalId":{"S":"<chargeId>"}}' \
     --projection-expression 'doc' --output json
   ```

3. Compare it with the transaction in the Pey portal (amount, status, `metadata.chargeId`).
   - **Different transaction id, same $0.01:** a second payment for the same approval. Nothing was applied twice.
     The user retries from the page if the first payment didn't settle.
   - **Wrong amount:** treat it as suspicious. The effect stays unapplied, which is the safe outcome.
4. Money: the Pey API has no refund endpoint (`spec/pey-openapi.json`). Any refund is a manual transfer outside
   AR2P.
5. Don't edit the approval by hand to force `PAID`. A forced `PAID` would skip the check that the money proves
   the user's approval (ADR 004, ADR 007).

### 2.2 Approvals that never settle (Q-APPROVAL-SWEEPER)

A verification, store or rules-change push settles in two ways: the webhook, or `refresh` when someone opens the
waiting page. Nothing else polls (Q-APPROVAL-SWEEPER: no sweeper). If the webhook is lost and the page is closed,
the approval stays `SENT` and its store request stays `PUSH_SENT`, even though the $0.01 was paid.

1. Ask the user to reopen the waiting page, `/m/<mandateId>/a/<approvalId>`. Its status poll is
   `GET /m/<mandateId>/a/<approvalId>/status` (`app.py` `wait_status`). Each load calls `refresh`, which reads
   `GET /transaction/{id}` and settles a `PAID` transaction. An operator can call the same URL; it isn't limited to
   the owner and only reads Pey.
2. If the approval has no `txn_id`, the create's outcome was unknown (`push.outcome_unknown`). Polling can't settle
   it. Only the webhook can, even after the approval is `EXPIRED`, because `settle` accepts `EXPIRED`.
3. An unpaid push becomes `EXPIRED` 10 minutes after it was created (`PUSH_TTL`). An expired store push returns its
   request to `PENDING`, so the user can tap Aprobar again (at most 3 pushes, `MAX_PUSHES`).
4. Approvals have a 30-day TTL (`APPROVAL_TTL`). After that the record is gone and a late webhook logs
   `webhook.unknown_charge`.

## 3. Revoking a mandate

### 3.1 The user revokes

The real flow is `POST /m/<mandateId>/edit` with `action=revoke` and the mandate code (`app.py` `edit_post` →
`Flows.revoke`).

1. The user opens `/m/<mandateId>/edit` (the link on their rules page), types the code and chooses to revoke.
2. Revoking needs the code but not the creating browser. Wrong-code attempts never block revoking (`lock=False`).
3. The row becomes `REVOKED`. Revoking twice is a no-op. The MCP server reads the row status as the truth
   (`ar2p_mcp.stores.MandateRecord.mandate`), so the next money tool refuses with `MANDATE_NOT_ACTIVE` (US-05).

A user who lost the code can't revoke (Q-CODE-LOST). The mandate keeps its caps until `expires_at`.

### 3.2 A mandate code leaks

What a leaked code can and can't do:

- It can't widen the mandate. Widening needs the creating browser and a paid $0.01 push to the bound phone
  (`Flows.edit`, ADR 007).
- It can't add a store. That needs a paid push too (ADR 004).
- Every purchase is still a CoDi push to the bound phone, which the user must approve in their bank app, within the
  caps.

Steps:

1. Tell the user to revoke (3.1) and create new rules. That's the supported path.
2. **Gap: there is no operator revoke.** If the user can't revoke and abuse is ongoing, the fallback is a direct
   write of the row status. Get the mandate id from the user's page URL (`/m/mdt_…`). Bump `version` so any
   in-flight web write fails its condition (`DynamoMandates.save`):

   ```sh
   aws dynamodb update-item --table-name <Mandates table> \
     --key '{"mandateId":{"S":"<mandateId>"}}' \
     --update-expression 'SET #s = :revoked ADD #v :one' \
     --condition-expression '#s = :active' \
     --expression-attribute-names '{"#s":"status","#v":"version"}' \
     --expression-attribute-values '{":revoked":{"S":"REVOKED"},":active":{"S":"ACTIVE"},":one":{"N":"1"}}'
   ```

   This doesn't re-sign the stored mandate document. Its `jws` still says active, but every AR2P check reads the
   row status. Record it in the incident notes.
3. Never ask the user to send you the code.

## 4. Rotating the platform secrets

Two secrets, both created by CDK under the stage's data CMK (`platform_stack.py` `_mandate_web`):

| Secret | Holds | Read by |
|--------|-------|---------|
| `/<stage>/ar2p/pey-api-key` | The platform Pey API key (only $0.01 pushes, ADR 004) | `deps.py` `pey_client`, only in prod or with `PEY_LIVE=1` |
| `/<stage>/ar2p/pey-webhook-secret` | The `whsec_…` of that key's webhook | `deps.py` `from_env`, on every deployed stage |

Values are set by hand, never in code or CDK context. Until someone sets them, CDK's generated value is in place.
On a live stage, that means pushes fail auth and webhooks are rejected.

**How the Lambda picks up a new value.** Both secrets are read once, in `from_env()`. Uvicorn builds the app at
start-up (`run.sh`, `app.py` `__getattr__`), so each value is cached for the life of an execution environment.
There's no refresh or TTL. A new value applies only to new execution environments. Warm ones keep the old value
until Lambda recycles them. A `cdk deploy` with no change doesn't recycle them.

### 4.1 Set a value without echoing it

```sh
read -rs "NEW_VALUE?value: "        # zsh; in bash: read -rs -p "value: " NEW_VALUE
test -n "$NEW_VALUE" && echo set
# via stdin: the value never appears in the process list, and printf adds no trailing newline
printf %s "$NEW_VALUE" | aws secretsmanager put-secret-value --secret-id /<stage>/ar2p/pey-webhook-secret \
  --secret-string file:///dev/stdin
unset NEW_VALUE
```

Then force new execution environments. Either deploy a change to the function, or update its configuration, for
example its description (`aws lambda update-function-configuration --function-name <MandateWeb function>
--description "rotated <date>"`). The next `cdk deploy` resets that drift.

### 4.2 Webhook secret

1. In the Pey portal, regenerate the platform key's webhook secret. Changing its URL does that (Q-PEY-KEYS).
2. Set the new value right away (4.1) and recycle the environments.
3. Watch `WebhookRejected`. Deliveries in the gap are rejected. Pages that poll still settle (2.2).

### 4.3 API key

A Pey account can hold several keys, and each key has its own webhook URL and secret (Q-PEY-KEYS). Rotating the
key therefore rotates the webhook secret too.

1. In the Pey portal, create a new key and point its webhook at `https://<platform host>/webhooks/pey/platform`
   (stack output `PlatformWebhookUrl`).
2. Wait until no push from the old key is still open: about 10 minutes after the last `push.sent` (`PUSH_TTL`).
   Whether the new key can read the old key's transactions is unknown (Q-PEY-KEY-ROTATION).
3. Set both secrets (4.1), then recycle the environments once.
4. Check with a page that sends a push (only on a stage where that's allowed; section 6). A `push.failed` with
   `reason` `PeyError` right after the switch points at the key (Pey's status isn't logged; section 0).
5. Remove the old key in the Pey portal. If it may have been exposed, do this first and accept the gap (2.2).

If a key is exposed anywhere (a log, a commit, a transcript), stop and treat it as needing rotation. Don't rewrite
git history (`.claude/rules/secrets.md`).

## 5. Stores and stopping payments

### 5.1 Remove a store from the MCP store list

`scripts/register_merchant.py` only adds or updates stores (`verified=true`). **Gap: there's no remove script.**
The MCP server shows and uses only `verified` stores (`service.py` `store` and `list_stores`). It reads `Merchants`
on every call with no cache, so a change applies to the next tool call.

```sh
aws dynamodb update-item --table-name <MerchantsTable output> \
  --key '{"merchantId":{"S":"<store id>"}}' \
  --update-expression 'SET verified = :f' \
  --condition-expression 'attribute_exists(merchantId)' \
  --expression-attribute-values '{":f":{"BOOL":false}}'
```

- Effect: `list_stores` hides the store. Search, checkout, `pay_with_codi` and `get_checkout_status` for it refuse
  with `STORE_UNKNOWN`, including checkouts already open.
- Mandates that allow it keep the entry, but it can't be used.
- A store push paid later still adds the entry (`Flows._add_store` doesn't check `verified`). That's harmless,
  because the store stays unusable.
- To restore the store, run `register_merchant.py` again. It re-checks the UCP profile.
- Prefer this over `delete-item`, which `_add_store` would report as `store_unknown`.
- CoDi pushes the store already sent are charged with the store's own Pey key (ADR 002) and can't be stopped from
  here.

### 5.2 Disabling payments

`GET /m/pey-mode` reports which Pey the mandate web talks to: `off`, `double` or `live` (`app.py` `pey_mode`). It
exposes no key, URL or phone.

- **Platform pushes (dev):** `off` is the default. Without `peyLive`, `pey_base_url` or `peySim`, `pey_client` returns `NoPey`
  and every push fails closed (`deps.py`). To turn pushes off, redeploy dev without those contexts.
- **Platform pushes (prod):** always live (`deps.py`). **Gap: there's no runtime switch (Q-KILL-SWITCH).**
- **Agent payments:** the MCP server never calls Pey. The store's own app charges with its own key (ADR 002). To
  stop agent payments to one store, remove it (5.1).

Emergency fallback for prod, or for everything at once: stop the function with
`aws lambda put-function-concurrency --function-name <function> --reserved-concurrent-executions 0`.

- On the MCP server, this stops every tool.
- On the mandate web, it stops every page and the webhook. Pey redelivers on its own schedule (Q-PEY-RETRY).
- Undo it with `aws lambda delete-function-concurrency --function-name <function>`.

## 6. Pey modes

| Mode | How to get it | `/m/pey-mode` | Key sent | Phones allowed | Amount cap |
|------|---------------|---------------|----------|----------------|------------|
| Off (dev default) | `cdk deploy -c stage=dev` | `off` | none (`NoPey`) | none | n/a |
| Simulator double ([ADR 009](../adr/009-pey-double-on-a-deployed-stage.md)) | `-c pey_base_url=https://<tunnel>` with `scripts/sim_demo.py` running ([testing.md](testing.md) §5b) | `double` | fake `sim-key-not-real` | `0000000001` only | $0.01 |
| Hosted double ([ADR 010](../adr/010-host-the-pey-double-on-lambda.md)) | `-c peySim=true -c peySimStoreHookUrl=https://<app>/pey/webhooks/<shopKey>`, store secret seeded once ([testing.md](testing.md) §5c); tear it down before the checkout app goes live | `double` | the double's generated token (`PeySimTokenSecretArn`) | `0000000001` only | $0.01 |
| Live opt-in ([ADR 008](../adr/008-live-pey-outside-prod-only-by-opt-in.md)) | `-c peyLive=true -c codiTestPhone=<10 digits>` after the maintainer's "go live" | `live` | `/dev/ar2p/pey-api-key` | the one test phone | $0.01 |
| Prod | `cdk deploy -c stage=prod` (needs the `privacy*` context) | `live` | `/prod/ar2p/pey-api-key` | any | none in the client; platform pushes are fixed at $0.01 (`flows.py` `AMOUNT`) |

Run CDK from `infra/` with the pinned CLI (`$(CDK)` in the `Makefile`).

- Synth enforces the modes (`platform_stack.py` `_pey_live_env`, `_pey_double_env`):
  - `peyLive`, `pey_base_url` and `peySim` are exclusive; `peySim` fails synth on prod
    (`hosted_sim.py` `hosted_sim_from_context`).
  - `pey_base_url` must be https and never a `pey.mx` host.
  - `peyLive` needs a 10-digit phone.
  - Prod ignores both contexts.
- The client enforces the money guards (`ar2p.pey.PeyClient`): outside prod, at most $0.01 and only the allowed
  phone.
- Switching modes is a redeploy. Check `/m/pey-mode` afterwards. `scripts/dev_agent_run.py` refuses any stage that
  doesn't report `double`.
- `codiTestPhone` ends up in the Lambda environment and in `cdk.out`. Don't paste either anywhere.
- The checkout app mirrors these flags for its own worker (ADR 008); it has its own runbook.

## 7. Deploying

Deploy only with `scripts/deploy_clean.sh <stage> [-c key=value …]` (AWS credentials in the environment). It makes a
fresh detached worktree of `origin/main`, runs `make check` on it, synthesizes, uploads any zip asset S3 lacks with the
AWS CLI (cdk's own upload stalled for over an hour on Dec 8), deploys `AR2PPlatform-<stage>` with
`--require-approval broadening`, tags the stack `commit=<sha>` and removes the worktree. Put the printed SHA in the
deploy note. Never deploy prod from a working tree: it can hold uncommitted or unmerged code. A security-sensitive change (IAM/KMS broadening) stops without a TTY after printing its
diff; read it, then rerun with `CDK_REQUIRE_APPROVAL=never` only if it's what the reviewed PR intended.

If the local `cdk` doesn't exit after CloudFormation finishes, trust `describe-stacks`, not the terminal.

Check what's running: `aws cloudformation describe-stacks --stack-name AR2PPlatform-<stage> --query
'Stacks[0].Tags'`.
