# Docs maintenance

The repo is the source of truth for product and technical docs (`docs/adr/005-repo-is-the-source-of-truth-for-docs.md`).
A behavior change ships with its docs in the **same PR**. `REVIEW.md` treats a missing update as a finding.

## Which doc to update

| If you changed… | Update |
|-----------------|--------|
| What a feature does (inputs, outputs, states, errors, limits) | Its `docs/features/<feature>.md`: behavior, edge cases, tests, and the **Status** line |
| A feature's status (PR opened, merged, dropped) | The Status line, one word and a date (`Planned`, `In review (date)`, `Shipped (date)`); the PR goes in `CHANGELOG.md` under its merge date |
| A new feature | New `docs/features/<name>.md` from `_template.md`; add it to `docs/README.md` |
| What an actor can do, or an acceptance criterion | `docs/user-stories.md` (new `US-NN`; never renumber or reuse) |
| A decision with alternatives (or reversing one) | New `docs/adr/NNN-*.md` from `000-template.md`; mark a replaced ADR `superseded by NNN` |
| Components, flows, tables, keys, environments, alarms | `docs/architecture.md` |
| An MCP tool name, schema, description or the server `instructions` | `docs/features/mcp-server.md` §3–§4 (a public contract) |
| A published schema or handler rule (`spec/`) | `docs/features/protocol.md` |
| Our understanding of a Pey endpoint, field, error or webhook | `docs/reference/pey-api.md` (and a contract test) |
| Test layers, scenarios (`E…`), the live checklist | `docs/reference/testing.md` |
| Something you can't verify | `docs/open-questions.md` with a safe default; remove or answer it when resolved |
| A time-boxed experiment | `docs/spikes/SNN-*.md` (question, what you did, result, decision) |
| Repo map, commands or critical rules | `CLAUDE.md` (keep it short) and `README.md` |

Before opening the PR, `grep -rn '<name>' docs/ CLAUDE.md README.md` for every endpoint, table, tool, reason code or
field you touched, and fix each doc that describes the old behavior.

## PRs

- Reference the user stories the PR implements (`US-NN`) and the ADR or feature doc it follows, in the PR's Spec
  section.
- A decision made during review gets an ADR in that PR, not a comment that disappears.

## Public-safe content

These docs are public. No secrets or tokens, no real phone numbers (`55XXXXXXXX` in prose, `0000000000` in tests), no
personal to-dos or private notes, no names of other companies' agentic or payment products, no market statistics
without a source. Fields come only from `spec/pey-openapi.json`, the pinned UCP version, or our own schemas.
