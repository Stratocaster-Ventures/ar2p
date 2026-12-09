# Definition of Done

What a change owes beyond "the code works". CI proves correctness (ruff, mypy --strict, pytest, `cdk synth`,
gitleaks). This file covers **completeness**, which is mostly ungated and therefore mostly forgotten.

Read it as a lookup table: find the row for what you changed, do what it owes.

**The pattern to internalize:** the artifact you owe usually lives outside the directory you edited (a doc in
`docs/`, an alarm in `infra/`, a row in `docs/open-questions.md`).

## Every PR (CLAUDE.md §3)

- [ ] Unit tests cover the logic; contract tests cover any Pey or Shopify boundary you touched.
- [ ] No secrets or real phone numbers in the diff (pre-commit hook passed, never `--no-verify`).
- [ ] Logs are structured JSON without PII: phones masked `55******78`; never the CLABE, key or `Authorization`.
- [ ] Idempotency: you've considered what happens if this handler runs twice, and a test proves it.
- [ ] Docs updated per `.claude/rules/docs.md` (feature doc and its Status, ADR, user stories); new unknowns in
      `docs/open-questions.md`.
- [ ] `cdk synth` passes; `cdk diff` pasted into the PR for infra changes.

## What is enforced

| Enforced (CI fails) | Not enforced (you have to remember) |
|---|---|
| ruff, mypy --strict, pytest | `docs/` freshness (`.claude/rules/docs.md`) |
| `cdk synth` | `cdk diff` in the PR body |
| gitleaks | `docs/open-questions.md` entries |
| contract tests vs `pey-openapi.json` (once written) | idempotency "runs twice" tests for new handlers |
| | alarms / DLQs for new async paths |
| | runbook entries, human-only deploy steps |

## Change type → what it owes

| If you changed… | You owe |
|---|---|
| A **Pey request or response** handling | Contract test validating against `spec/pey-openapi.json`; every field exists in the spec (else `docs/open-questions.md` + safe default); error envelope mapped to a typed exception; `docs/reference/pey-api.md` updated if our understanding changed |
| The **Pey client** money/phone path | Boundary + hypothesis tests; `PEY_MAX_LIVE_AMOUNT` and `CODI_TEST_PHONE` guards still tested; timeout → lookup-before-retry test |
| A **webhook endpoint** (Pey or Shopify) | Signature test (valid, wrong secret, tampered body, old timestamp, replayed id); dedupe with TTL; fast 2xx + enqueue; reserved concurrency in CDK |
| A **state / transition** (spend, mandate, store request) | Test for every new allowed and forbidden transition; conditional update on `state` + `version`; the state diagram in its feature doc; UCP status mapping (`docs/features/protocol.md` §1.6) if it shows on a checkout |
| A **mandate rule or MCP payment tool** | Evaluation-table tests (`docs/features/protocol.md` §3.6); concurrency test on spend reservation; phone/amount sourced from mandate; "no Pey call made" assertion on refusals; tool description says when *not* to use it |
| An **MCP tool name, schema or description** | `docs/features/mcp-server.md`; tool-description lint test; scripted MCP client scenario in `scripts/mcp_agentic.py`; treat as a public contract (one-way) |
| A **published JSON Schema / handler spec** (`spec/`) | Test vectors in `spec/test-vectors/`; Python and TS validators agree; version bump note |
| A **DynamoDB table or GSI** | `docs/architecture.md` §6 data model; PITR + `RETAIN` on prod; least-privilege grants; call out replacement in Risk |
| A **queue, schedule or async path** | DLQ + alarm; idempotent consumer; retry/backoff stated; sweeper/backstop if a message can be lost |
| **IAM / secrets / KMS** | No `*`; secret read at runtime from Secrets Manager; `cdk diff` reviewed line by line; runbook rotation step |
| A **new log line or metric** | `.claude/rules/logging.md` (structured, masked); metric name in `docs/architecture.md` §8 if it feeds an alarm |
| **User-facing copy** (mandate pages, widgets, tool messages) | Spanish; say who charges, how much and why (`docs/reference/pey-api.md` §10); no product name with "pey" or "CoDi"; screenshot in the PR |
| A **decision** with alternatives | `docs/adr/NNN-*.md` from `000-template.md` |
| What an **actor can do** | `docs/user-stories.md` (`US-NN`), referenced in the PR |
| Anything a **doc describes** | `grep -rn '<name>' docs/` and update every doc that describes the old behavior |

## Un-CI-able work belongs in the PR body

Creating or rotating a secret, `cdk deploy`, Shopify dashboard settings, a live $0.01 run: name them under "Needs a
human after merge" so the maintainer sees what's still owed. Deliberately deferred work goes in `docs/open-questions.md` or
the PR's "Needs a human after merge" section, with enough context to act on later. A decision that is written down is a decision; one
that is only remembered is a bug.
