# CLAUDE.md

AR2P (Agent Request-to-Pay): open, Apache-2.0 agentic payments for CoDi, Mexico's request-to-pay rail, via the Pey
API. An AI agent builds a checkout through our MCP server, the user's **spending mandate** (caps, merchant allowlist,
bound phone) is checked on the server, and the merchant sends a CoDi push the user approves in their bank app. It's a
UCP payment handler (`dev.ar2p.codi_push`) plus a mandate in the spirit of AP2. Apps (such as the AR2P Checkout
Shopify app) depend on this repo, never the reverse. Docs live in this repo: start at `docs/README.md`.

## Map

```
packages/py/ar2p/   library: Pey client, money/phone, mandate engine, webhooks (mypy --strict)
services/           Lambda services: mcp/ (MCP server), mandate_web/ (mandate pages + platform Pey webhook)
spec/               handler + mandate JSON Schemas, test vectors, pinned pey-openapi.json
tools/pey_sim/      Pey simulator (test double)
infra/              CDK app, stack AR2PPlatform-{stage}
docs/               architecture, user stories, adr/, features/, reference/, open questions, spikes/
```

## Commands

```
make help        list the targets (the default goal)
make install     uv sync + lefthook hooks
make check       lint + typecheck + test + synth: the gate before every PR (read the exit code, never via a pipe)
make fmt         ruff fix + format
make test        pytest (never touches the network or real money)
make synth       cdk synth for stage dev (no AWS credentials needed)
make up | down   DynamoDB Local on :8000, Pey mock (Prism) on :4010
make secrets     gitleaks over the git history
make e2e         mandate pages end to end vs the Pey simulator (needs make up)
make demo        simulators behind tunnels for a deployed-stage demo (AWS creds, cloudflared)
```

## Critical rules

- **Real money, no sandbox.** Never call `https://api.pey.mx` from tests, CI or a dev server; use respx, Prism or the
  simulator. Live calls only via the live-test script, at 0.01 MXN, to `CODI_TEST_PHONE`, after the maintainer says "go live"
  in the session (`@pytest.mark.live`).
- **Secrets.** Never print, log or commit `PEY_API_KEY`, `whsec_…` secrets, tokens or mandate codes. Check presence
  with `test -n "$PEY_API_KEY" && echo set`; never run `env` or `printenv`.
- **Phones.** No real number anywhere: `0000000000` in tests, `55XXXXXXXX` in prose, `55******78` in logs.
- **The mandate decides, not the model.** Caps and the payer phone come from the stored mandate, never tool input.
  The agent can't widen its own mandate: new stores and any widening edit need bank approval (ADR 004, 007).
- **Money** is `Decimal` in Python, integer centavos at boundaries, never `float`. Pey takes MXN with 2 decimals.
- **No invented APIs.** Pey fields only from `spec/pey-openapi.json` and `docs/reference/pey-api.md`; UCP fields from
  ucp.dev `2026-08-25`. Can't verify it? Add it to `docs/open-questions.md` and use the safe default.
- **Idempotency.** Every webhook handler and side effect is safe to run twice, proven by a test.
- **No competitor names.** Shopify, Pey, Banxico, AWS, UCP, AP2 and MCP are fine.
- **Docs ship with behavior** in the same PR (`.claude/rules/docs.md`). Comments explain the why; files < ~500 lines.

## When you change X, update Y

| Change | Update |
|--------|--------|
| Feature behavior or status | `docs/features/<feature>.md` (Status line too), `CHANGELOG.md` |
| What an actor can do | `docs/user-stories.md` (`US-NN`, reference it in the PR) |
| A decision with alternatives | `docs/adr/NNN-*.md` |
| Components, tables, flows, alarms | `docs/architecture.md` |
| MCP tool or server instructions | `docs/features/mcp-server.md` |
| Pey request/response handling | `docs/reference/pey-api.md` + contract test |
| An unknown | `docs/open-questions.md` |

## Process

Per feature: brainstorm → spike → spec → plan → `plan-premortem` → implement → `agentic-testing` →
`production-readiness-assessment` → PR. Skills in `.claude/skills/`, rules in `.claude/rules/`, done criteria in
`docs/conventions/definition-of-done.md`, review policy in `REVIEW.md`. One feature per PR, conventional commit
titles (`feat(pey): …`). The maintainer merges; never push to `main`.
