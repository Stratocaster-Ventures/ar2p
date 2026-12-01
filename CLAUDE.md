# CLAUDE.md

AR2P (Agent Request-to-Pay) is the open core of a Hackatón México 2026 entry: an agentic payments layer for CoDi,
Mexico's request-to-pay rail, through the Pey API. A shopper tells an AI agent "buy X from store Y". The AR2P MCP
server builds the checkout, checks the shopper's **spending mandate** (caps, merchant allowlist, bound phone), and
the merchant sends a CoDi push the shopper approves in their bank app. It's a UCP payment handler
(`dev.ar2p.codi_push`) plus a mandate in the spirit of AP2. Apache-2.0. The Shopify app built on it lives in a
separate private repo, `ar2p-checkout`, which depends on this one and never the reverse.

The planning pack lives one level up, in `../docs/` (spec, architecture, Pey API, protocol, plan, testing). Read
`../docs/README.md` and `../docs/CLAUDE.md` before your first change; `../docs/CLAUDE.md` holds the
non-negotiables and wins over anything here.

## Tech stack

Python 3.12, uv (workspace), ruff, mypy `--strict`, pytest + hypothesis + respx, pydantic v2, httpx,
`standardwebhooks`, `mcp>=2.3`. AWS Lambda + API Gateway (HTTP API) + DynamoDB + SQS + EventBridge Scheduler,
all through AWS CDK (Python). Local doubles: DynamoDB Local and a Prism mock of the Pey OpenAPI (`docker compose`).

## Layout

```
packages/py/ar2p/   pip package: pey client, models, mandate engine, webhooks (library code, mypy --strict)
infra/              CDK app, stack AR2PPlatform-{stage}
spec/               published protocol: handler + mandate JSON Schemas, shared test vectors, pinned pey-openapi.json
services/           Lambda services (MCP server, mandate web) as they land
docs/architecture/  ADRs (NNN-title.md): decisions with their why
docs/spikes/        SNN-*.md: question, what we did, result, decision
```

## Commands

```
make install     uv sync + lefthook hooks
make check       lint + typecheck + test + synth: the gate before every PR
make fmt         ruff fix + format
make test        pytest (never touches the network or real money)
make synth       cdk synth for stage dev (no AWS credentials needed)
make up | down   DynamoDB Local on :8000, Pey mock (Prism) on :4010
make secrets     gitleaks over the git history
```

`make check` exits non-zero on any failure. Read the exit code directly, never through a pipe.

## Critical rules

- **Real money, no sandbox.** Never call `https://api.pey.mx` from tests, CI or a dev server. Tests use respx,
  the Prism mock or the Pey simulator. Live calls happen only through the live-test script, at 0.01 MXN, to
  `CODI_TEST_PHONE`, after Jose says "go live" in the session. Mark such tests `@pytest.mark.live`.
- **Secrets.** Never print, log or commit `PEY_API_KEY`, webhook secrets (`whsec_…`), Shopify tokens or mandate
  secrets. Check presence with `test -n "$PEY_API_KEY" && echo set`. Never run `env` or `printenv`.
- **Phones.** No real number anywhere in the repo. Tests use `0000000000`; prose uses `55XXXXXXXX`; logs mask as
  `55******78`. Normalize to 10 digits before any comparison.
- **The mandate decides, not the model.** Amount caps and the payer phone come from the stored mandate, never from
  tool input. A prompt injection must not be able to change who pays or how much.
- **Money** is `Decimal` in Python and integer centavos at boundaries. Never `float`. Pey takes MXN as a number with
  2 decimals; UCP uses integer minor units.
- **No invented APIs.** Pey fields come only from `spec/pey-openapi.json` and `../docs/PEY_API.md`. UCP fields come
  from ucp.dev `2026-08-25`. If you can't verify something, add it to `../docs/OPEN_QUESTIONS.md` and use the safe
  default.
- **Idempotency.** Every webhook handler and side effect must be safe to run twice. Prove it with a test.
- **Don't name other companies' agentic or payment products** in code, docs or UI. Shopify, Pey, Banxico, AWS, UCP,
  AP2 and MCP are fine.
- **Comments** explain the non-obvious why in a line or two. Feature narration goes in a co-located `README.md`.
- **File size:** aim for files under ~500 lines so agents can read them top to bottom.

## Process

Jose's process, per feature: brainstorm → spike → spec → plan → `plan-premortem` → subagent-driven implementation →
`agentic-testing` → `production-readiness-assessment` → PR. Skills for each step are in `.claude/skills/`.
One feature per PR, conventional commit titles (`feat(pey): …`), stacked on its parent when the parent hasn't
merged. Jose merges; never push to `main` directly once the repo has its first commit.

## Further reading

- `../docs/ARCHITECTURE.md`: components, charge state machine, DynamoDB model, money and phone rules
- `../docs/PEY_API.md`: every Pey endpoint and webhook we use, with gotchas
- `../docs/OPEN_PROTOCOL.md`: the `codi_push` handler and the spending mandate
- `../docs/MCP_SERVER.md`: tools, auth model, widget
- `../docs/TESTING.md`: test layers, the Pey simulator, live $0.01 checklist, readiness checklist
- `docs/architecture/`: decisions made so far
