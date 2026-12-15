# Docs index

This repo is the source of truth for AR2P's product and technical docs ([ADR 005](adr/005-repo-is-the-source-of-truth-for-docs.md)).
How to keep them current: `.claude/rules/docs.md`.

## Start here

| Read | For |
|------|-----|
| [`../README.md`](../README.md) | What AR2P is and how to run it |
| [architecture.md](architecture.md) | Components, flows, money and phone rules, data model, environments |
| [user-stories.md](user-stories.md) | What each actor can do, with acceptance criteria (`US-NN`) |
| [adr/](adr/) | Decisions and why (`000-template.md` to start a new one) |
| [understanding-ucp-and-mcp.md](understanding-ucp-and-mcp.md) | Start here: what UCP and MCP are and why AR2P builds on them |
| [standards.md](standards.md) | The open standards AR2P builds on (UCP, MCP, AP2, CoDi, Standard Webhooks) and where each lives |
| [live-runs.md](live-runs.md) | Pruebas en vivo: the real $0.01 runs (Dec 12, 2026: agent purchase paid, OAuth, zero install), with evidence |
| [glossary.md](glossary.md) | The terms we use (mandate, spend, store request, CoDi request…) and their Spanish UI words |

## By task

| If you're working on… | Read |
|-----------------------|------|
| The handler spec, JSON Schemas, test vectors | [features/protocol.md](features/protocol.md), `spec/README.md` |
| Mandate rules, spend caps, codes, adding stores | [features/mandate.md](features/mandate.md), [ADR 004](adr/004-allowlist-grows-only-by-bank-approval.md) |
| MCP tools, server instructions, widgets, client setup | [features/mcp-server.md](features/mcp-server.md) |
| Anything that calls Pey | [features/pey-client.md](features/pey-client.md), [reference/pey-api.md](reference/pey-api.md) |
| Pey webhooks or the simulator | [features/webhooks.md](features/webhooks.md) |
| Tests, the live $0.01 run, readiness review | [reference/testing.md](reference/testing.md) |
| Alarms, stuck pushes, revoking, secret rotation, disabling payments | [reference/runbook.md](reference/runbook.md) |
| Deploying your own platform (prerequisites, deploy, context flags) | [reference/self-host.md](reference/self-host.md) |
| A custom domain for the landing, `/m` and `/mcp` | [reference/custom-domain.md](reference/custom-domain.md) |
| Something you can't verify | [open-questions.md](open-questions.md) |
| Opening a PR | [conventions/definition-of-done.md](conventions/definition-of-done.md), [conventions/docs.md](conventions/docs.md), `../REVIEW.md` |

## Layout

```
architecture.md        system view
user-stories.md        US-NN stories
adr/                   NNN-*.md decisions
features/              one doc per feature (_template.md), each starting with its Status
reference/             Pey API facts, testing, operator runbook, self-host
understanding-ucp-and-mcp.md  why UCP and MCP, in plain words
standards.md           the open standards and which part implements each
glossary.md            one term per concept, with code names and Spanish UI terms
live-runs.md           log of live $0.01 runs
open-questions.md      technical unknowns and safe defaults
spikes/                SNN-*.md time-boxed experiments
conventions/           definition of done, docs conventions
```
