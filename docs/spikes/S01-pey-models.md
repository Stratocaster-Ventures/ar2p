# S01: Pey models: generated or hand-written?

**Question.** `docs/reference/pey-api.md` §11 planned pydantic models generated from `spec/pey-openapi.json` with
`datamodel-code-generator` and a CI job that fails on regeneration diffs. Is that output usable as our models?

**What we did** (Nov 30, ~20 min).

- Ran `datamodel-codegen 0.106.0` (via `uvx`, not added as a dependency) on the pinned spec with
  `--openapi-scopes schemas paths --output-model-type pydantic_v2.BaseModel`.
- Read the output and compared it with what the client needs.
- Started Prism (`stoplight/prism:5.12.0`, already in `docker-compose.yml`) and ran the client against it.
- Validated every request the client builds with `openapi-core 0.23` (see `test_pey_contract.py`).

**Result.**

- The generator works, but the output isn't something we want to depend on:
  - **1,401 lines** for the 11 paths, because the spec has no `components/schemas` (every schema is inline).
  - **147 of 174 class names are numbered collisions** (`Error1`…`Error46`, `CodiPnPostResponse3`, `Type7`).
    Names would shift whenever Pey reorders the spec, breaking imports.
  - **Amounts are `float`** (`amount: float`, `confloat(ge=0.0)`). Our money rule forbids floats, even transiently.
  - Enum fields (`status`, `paymentMethod`) are strict `Enum`s, so a new value from Pey would crash parsing.
  - It pulls in the 7 endpoints we deliberately don't use (bank accounts, payment links).
- Prism answers all 5 endpoints we use from the spec's examples and enforces bearer auth and request schemas.
- `openapi-core` validates our requests against the 3.1.1 spec with a 20-line httpx adapter. No extra dependency
  (werkzeug is already pulled in by openapi-core).

**Decision.** Hand-written models in `ar2p/pey/models.py` (~80 lines):

- Only the fields the spec defines for the 5 endpoints we call.
- Amounts are `Decimal`, parsed from the raw JSON text, so `0.1` stays `Decimal("0.1")`.
- `status` is `Literal["PENDING","PAID"]`, because the charge FSM depends on it and an unknown value should fail
  loudly as `PeyError(INVALID_RESPONSE)`. `paymentMethod` and `payableType` are plain `str`.
- Unknown fields are ignored and logged by name, never by value.

The "CI regenerates and diffs" guard becomes a contract test instead (`test_model_fields_exist_in_spec`): every
model field must exist in the spec's schema for that response, and every spec example must parse. If Pey changes the
spec, re-pin it and those tests show what moved.

**Follow-ups.**

- `docs/reference/pey-api.md` §11's "models are generated" bullet now points here.
- Fuzzing responses with hypothesis-jsonschema (`docs/reference/testing.md` §2, item 2) isn't done; it would need a new dev dependency.
