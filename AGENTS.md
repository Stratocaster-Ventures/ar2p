# AGENTS.md

Instructions for any coding agent (non-Claude agents included). The source of truth is **`CLAUDE.md`**: read it in
full before doing anything. Its "Critical rules" section overrides everything else.

The short version:

- **Real money, no sandbox.** Never call `https://api.pey.mx` from tests, CI or local runs. Use the Prism mock or the
  Pey simulator. Live calls only via the live-test script, only when the maintainer says "go live".
- **Secrets.** Never print, log or commit `PEY_API_KEY` or any token/secret. Check presence with `test -n`.
- **No real phone numbers** anywhere: `0000000000` in tests, `55XXXXXXXX` in prose.
- **No outbound communication** and **no invented API fields** (Pey fields only from `spec/pey-openapi.json`).
- **Commands:** `make help` lists them. `make check` (ruff + mypy + pytest + cdk synth) before every commit;
  `make up` then `make e2e` to run the mandate flow locally against the Pey simulator.
- **Process and done:** `CLAUDE.md`, `docs/conventions/definition-of-done.md`, `REVIEW.md`.
- **Docs:** start at `docs/README.md`; a behavior change updates its docs in the same PR (`.claude/rules/docs.md`).
- Rules by area: `.claude/rules/` (testing, logging, money, secrets, CI/CD, docs). Techniques: `.claude/skills/*/SKILL.md`.
