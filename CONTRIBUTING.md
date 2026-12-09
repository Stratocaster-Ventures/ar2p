# Contributing

Read [CLAUDE.md](CLAUDE.md) first: its critical rules (real money, secrets, no real phone numbers) apply to people
and coding agents alike.

## Setup

Needs uv, lefthook, gitleaks, Node 22 (for the CDK CLI) and Docker.

```sh
make install   # uv sync + git hooks
make up        # DynamoDB Local + Pey mock
make check     # lint, types, tests, cdk synth: must pass before every PR
```

`make help` lists every target. Tests never call the live Pey API.

## Branches and PRs

- Branch from `main` (`feat/…`, `fix/…`, `docs/…`, `chore/…`); never push to `main`.
- One feature or fix per PR, kept small. Titles use [Conventional Commits](https://www.conventionalcommits.org/):
  `feat(mcp): …`, `fix(pey): …`, `docs: …`.
- The PR description says what and why, the tests added, the risk and how to roll back.
- CI (`make check` and gitleaks) must be green. Never use `--no-verify`.

## Docs ship with behavior

A behavior change updates its docs in the same PR: see [.claude/rules/docs.md](.claude/rules/docs.md) for which doc
to touch. Anything you can't verify goes in [docs/open-questions.md](docs/open-questions.md) with a safe default.

## Security

Report vulnerabilities privately: see [SECURITY.md](SECURITY.md).
