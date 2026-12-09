# Feature name

| | |
|---|---|
| **Status** | One word and a date: Planned, In review (date) or Shipped (date). PR history goes in `CHANGELOG.md`. |
| **Code** | paths to the modules, services and infra this feature lives in |
| **Related** | ADRs, user stories (`US-NN`), open questions (`Q-…`), other feature docs |

## Behavior

What it does, from the outside in: inputs, outputs, states and transitions, who calls it. Tables and diagrams over
prose. Only fields that exist in `spec/pey-openapi.json`, the pinned UCP version or our own schemas.

## Edge cases

Retries, duplicates, timeouts, concurrency, expiry, bad input, and what happens in each.

## Tests

Which test files prove the behavior, and which scenarios (`E…`) in [reference/testing.md](../reference/testing.md)
cover it end to end.
