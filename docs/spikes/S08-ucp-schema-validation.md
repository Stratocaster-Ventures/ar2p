# S08: validate our handler and checkout responses against the official UCP 2026-08-25 schemas

Date: Nov 30, 2026 · Time box: 2 h · Result: **pass** (Python `jsonschema`); TS/`ajv` not done (no TS SDK yet)

## Question

Do the `dev.ar2p.codi_push` handler declaration, the `dev.ar2p.codi_approval` and `dev.ar2p.spending_mandate`
extensions, and example checkout responses validate against the **official** UCP `2026-08-25` schemas, composed the
way the UCP Payment Handler Guide prescribes? And can CI check that offline?

## What we did

1. Read the pinned UCP docs from the `v2026-08-25` tag of `github.com/Universal-Commerce-Protocol/ucp`
   (upstream files, not in this repo: `docs/specification/payment/guide.md`, `template.md`,
   `docs/specification/overview/index.md`, `docs/documentation/schema-authoring.md`) and the published schemas at `https://ucp.dev/2026-08-25/schemas/`.
2. Wrote `scripts/vendor_ucp.py`: crawls the `$ref` closure of the 8 root schemas we use from the published site,
   asserts each file's `$id` equals its URL, and writes 43 files plus `SOURCES.json` (URL + sha256) under
   `spec/vendor/ucp/2026-08-25/`.
3. Wrote our schemas (`spec/handlers/codi_push/`, `spec/mandate/`) following the guide's handler-schema pattern
   (`$defs/<name>` with `payment_instrument`, `platform_schema`, `business_schema`, `response_schema`, each an `allOf`
   of `payment_handler.json#/$defs/<variant>` and our config) and the extension pattern (`$defs` keyed by the parent
   capability `dev.ucp.shopping.checkout`, `allOf` with `checkout.json`, a `requires` block).
4. Wrote `spec/tests/test_schemas.py` (added to pytest `testpaths`, so `make test` runs it). It builds a
   `referencing.Registry` from our schemas plus the vendored ones, with no retrieval, so any unresolved `$ref` fails
   instead of reaching the network.

## Result

`uv run --all-packages pytest spec/tests` → 102 passed, exit 0. The tests prove:

- Every schema of ours is valid Draft 2020-12 and its `$id` is `https://ar2p.dev/` + its path in `spec/`.
- Every vendored UCP file is valid 2020-12 and matches its recorded sha256 (catches hand edits).
- Every `$ref` in our schemas resolves offline, and every UCP ref is pinned to `2026-08-25`.
- Each `name` (`dev.ar2p.*`) passes UCP's namespace authority binding against its `$id` host (`ar2p.dev`).
- The business profile validates against UCP `profile.json#/$defs/business_schema` and our `business_schema`; the
  platform profile against `platform_schema` (with an ES256 key in `keys[]`).
- Three checkout responses (`complete_in_progress` with the Action, `completed`, `incomplete` +
  `codi_request_expired`) validate against base `checkout.json`, both extension compositions, and our
  `response_schema`.
- The `complete_checkout` instrument validates against UCP `payment_instrument.json` and our instrument.
- Negative cases are rejected: an outstanding approval Action with `status: completed` or with `order` (base UCP
  accepts this; our extension rejects it), a phone that isn't 10 digits, a binding with `type: "checkout"`, an
  out-of-range business config, a mandate with `require_bank_approval: false` or no `per_purchase`.
- `spec/test-vectors/mandate_eval.json` (30 vectors) matches its schema and the `phone_binding` formula.

### Findings (things the planning docs had wrong or open)

1. **Vendor from the site, not the repo.** The published files under `https://ucp.dev/2026-08-25/schemas/` carry
   versioned `$id`s and absolute `$ref`s. The same files at the git tag carry unversioned `$id`s
   (`https://ucp.dev/schemas/...`) and relative refs. Our refs use the published, versioned form.
2. **Paths.** Only `payment_handler.json` sits at the schema root. The others are
   `common/types/payment_instrument.json`, `common/types/payment_credential.json`, `common/types/actions.json`,
   `common/types/message_error.json` and `shopping/checkout.json`; `https://ucp.dev/2026-08-25/schemas/checkout.json`
   is a 404.
3. **Binding shape (fixed).** UCP `common/types/binding.json` requires `type` to be a reverse-domain capability name.
   `docs/features/protocol.md` had `{"type": "checkout", ...}`, which fails. The response config's `checkout_binding` and the
   purchase authorization's `checkout` claim now are `{"type": "dev.ucp.shopping.checkout", "id": ...}` and `$ref`
   the UCP type. `docs/features/protocol.md` is updated.
4. **Extension field naming (Q-UCP-EXT, partly answered).** UCP 2026-08-25 has no normative rule for what top-level
   field name a vendor extension adds to the checkout body. UCP's own extensions use short names (`ap2`,
   `discounts`), but `reverse_domain_name.json` says reverse-domain names are for "extension-contributed keys", and
   signals MUST be reverse-domain. Action type keys MUST be in the extension's namespace. We keep the documented
   default: the field is `dev.ar2p.spending_mandate`, with `ucp_request` `complete: required`.
5. **Authority binding.** `dev.ar2p.*` served from `ar2p.dev` passes (prefix match). UCP explicitly warns that a
   public-suffix host such as `github.io` passes the check for co-tenants too, so the `io.github.<user>` fallback is
   weaker than the overview implied. Added to Q-NS.
6. **Error codes** are an open vocabulary (`error_code.json` lists `payment_failed` as an example), so
   `codi_request_expired` is valid as is.
7. **Profile keys.** The platform signing key goes in the top-level `keys[]` of the profile document (not under
   `ucp`), as `docs/features/mcp-server.md` §8 assumed.
8. **`config` requirement.** UCP doesn't require `config` on a handler; our `business_schema` and `response_schema`
   do, since the business config fields are required.

### Not verified

- **`ajv`.** Not run (no TS package yet). `ajv` in strict mode rejects unknown keywords; UCP's schemas use `name`,
  `version`, `ucp_request` and the guide's `$defs/<name>` grouping object. The TS SDK will need `strict: false` or
  `addKeyword` for these. Recorded for the TS SDK task.
- **`format: uri`** isn't checked (Python needs the optional `rfc3987` package); `date-time` is checked.
- UCP's own example validator (`ucp:example` annotations) wasn't run against our docs.
- The mandate engine isn't written; the vectors were cross-checked with a throwaway evaluator that isn't committed.
  `MANDATE_NOT_FOUND` (check 1, a lookup concern) has no vector.

## Decision

- Keep the vendored UCP closure in the repo and validate offline in `make test`. Re-vendor only with
  `scripts/vendor_ucp.py`; the sha256 test flags any hand edit.
- Our schemas compose UCP's by `$ref` without modifying them, per the guide.
- Every example file must be listed in a validation test (a test enforces it), so new examples can't silently skip
  validation.
