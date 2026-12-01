# Docs conventions

The rule lives in [`.claude/rules/docs.md`](../../.claude/rules/docs.md): which doc to update for which change, when
to write an ADR, keeping each feature doc's Status current, and referencing user stories (`US-NN`) in PRs. The layout
and why are in [ADR 005](../adr/005-repo-is-the-source-of-truth-for-docs.md).

Style:

- Lead with the answer; tables and diagrams over prose. Short sentences.
- English for docs and code; Spanish for anything a user sees (quote it as it appears).
- Name things exactly as the code and schemas do (`MERCHANT_NOT_ALLOWED`, `merchants.allow`).
- Link with relative paths; every link must resolve.
- Aim for files under ~500 lines.
