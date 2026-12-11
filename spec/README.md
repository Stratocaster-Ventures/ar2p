# AR2P protocol spec

The open, published part of AR2P: a UCP payment handler for CoDi push payments and a spending mandate in the spirit
of AP2. Everything here follows **UCP `2026-08-25`** and JSON Schema **Draft 2020-12** (the draft UCP uses).

## Namespace

- Reverse-DNS namespace **`dev.ar2p`**; schemas are served from **`https://ar2p.dev/`** (ADR 003). UCP requires the
  `schema` URL host, reversed, to equal or be a label-aligned prefix of the entity name: `ar2p.dev` → `dev.ar2p`.
- A schema's `$id` is `https://ar2p.dev/` + its path in this folder (a test enforces it), so publishing is copying
  this folder, minus `tests/` and `vendor/`, to the site root.

| Name | Kind | Schema |
|------|------|--------|
| `dev.ar2p.codi_push` | Payment handler | [`handlers/codi_push/schema.json`](handlers/codi_push/schema.json), spec [`index.md`](handlers/codi_push/index.md) |
| `dev.ar2p.codi_approval` | Checkout extension; declares the Action type `dev.ar2p.codi_approval.await_bank_approval` | [`handlers/codi_push/extensions/codi_approval.json`](handlers/codi_push/extensions/codi_approval.json) |
| `dev.ar2p.spending_mandate` | Checkout extension; carries the purchase authorization | [`mandate/extension.json`](mandate/extension.json), see [`mandate/README.md`](mandate/README.md) |

## Files

| Path | What it is |
|------|------------|
| `handlers/codi_push/schema.json` | Handler schema: `$defs/dev.ar2p.codi_push` with `payment_instrument`, `platform_schema`, `business_schema`, `response_schema`, each composing UCP `payment_handler.json` |
| `handlers/codi_push/types/` | Business, platform and response config; `codi_phone` instrument and credential |
| `handlers/codi_push/actions/await_bank_approval.json` | `config` of the approval Action |
| `handlers/codi_push/extensions/codi_approval.json` | Checkout extension adding the Action to `actions`; forbids `order` and requires `complete_in_progress` while it's outstanding |
| `handlers/codi_push/index.md` | Human-readable handler spec (UCP handler template) |
| `handlers/codi_push/examples/` | Business and platform profiles, three checkout responses, a `complete_checkout` request |
| `mandate/` | Mandate document, purchase authorization claims, the checkout extension, examples |
| `test-vectors/mandate_eval.json` | Shared vectors every mandate engine (Python and TS) must pass; shape in `mandate_eval.schema.json` |
| `vendor/ucp/2026-08-25/` | The official UCP schemas we compose with, byte-for-byte from `https://ucp.dev/2026-08-25/schemas/`; `SOURCES.json` has each URL and sha256. Re-fetch with `uv run python scripts/vendor_ucp.py` |
| `tests/` | pytest (part of `make test`): every schema is valid 2020-12 with the right `$id`, every `$ref` resolves offline, every example validates against UCP and our schemas, negative cases are rejected, vectors are well formed |
| `pey-openapi.json` | Pinned copy of the Pey OpenAPI (not part of the protocol; the reference PSP) |

## Versioning

- Every published name and `$id` is **permanent**: never rename, move or delete a published file or `$defs` key.
- `dev.ar2p.*` entities carry their own `version` (`YYYY-MM-DD`, currently `2026-12-01`), independent of
  `ucp.version`, as UCP allows for third-party handlers and extensions. Each extension states
  `requires.protocol.min = 2026-08-25`.
- Within a version, changes are additive and backward compatible only (new optional fields, looser constraints).
- A breaking change is a new `version` date. The schemas live at unversioned URLs today; before the first breaking
  change, publish the new version under a dated path and keep the old files served (see [`docs/open-questions.md`](../docs/open-questions.md),
  Q-SPEC-VERSION-PATH).
- UCP refs are always pinned to `https://ucp.dev/2026-08-25/...`; moving to a newer UCP release is a new version of
  ours.

## Not here yet

- TypeScript validation with `ajv` (`--spec=draft2020`) lands with the TS SDK; the Python tests here are the source
  of truth until then and the TS suite must pass the same examples and vectors.
- The mandate engine (`ar2p.mandate.evaluate`) and JWS signing land in S9.
