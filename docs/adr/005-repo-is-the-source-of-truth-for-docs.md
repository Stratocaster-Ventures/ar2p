# 005: The repo is the source of truth for docs

Status: accepted (Dec 1, 2026)

## Context

Until Dec 1, 2026 the product and technical docs lived in a planning pack outside the repo. A new contributor, or an
agent session that only sees this repo, couldn't learn how the system works, and docs drifted from code because they
weren't in the same PR. The repo will be public, so its docs also have to be safe to publish.

## Decision

Docs live in this repo, next to the code, in this layout:

| Path | Holds |
|------|-------|
| `CLAUDE.md` | Short agent entry point: what it is, map, commands, critical rules, "change X → update Y" |
| `README.md` | For humans: the pitch and the quickstart |
| `docs/README.md` | Index: what to read for which task |
| `docs/architecture.md` | Components, flows, money and phone rules, data model, environments, observability |
| `docs/user-stories.md` | Stories `US-NN` with Given/When/Then acceptance criteria |
| `docs/adr/NNN-*.md` | Decisions and their why (template `000-template.md`) |
| `docs/features/*.md` | One doc per feature, starting with Status (planned / in PR #n / shipped) and code paths |
| `docs/reference/` | External facts we depend on (Pey API) and how we test |
| `docs/open-questions.md` | Technical unknowns with the safe default we build on |
| `docs/spikes/SNN-*.md` | Time-boxed experiments: question, what we did, result, decision |
| `docs/conventions/` | Definition of done, docs conventions |

The maintenance rule is `.claude/rules/docs.md`: a behavior change ships with its feature doc, ADR and user-story
updates in the same PR, and `REVIEW.md` treats a missing update as a finding.

## Alternatives

| Option | Why not |
|--------|---------|
| Keep the external planning pack | Not visible to contributors or to agents working in the repo; drifts from code. |
| A docs site or wiki | Separate from PRs, so reviews can't check docs against code. |
| Docs only as co-located `README.md` files | Good for module detail (kept for that), but no place for cross-cutting flows, stories or decisions. |

## Consequences

- Every PR that changes behavior touches `docs/`. Reviewers check it.
- Content must stay public-safe: no secrets, no real phone numbers, no private notes.
- The old planning-pack copies carry a "moved" banner and are no longer maintained.
