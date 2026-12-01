"""Spike S08: our published schemas are valid 2020-12 and compose with the official UCP 2026-08-25 schemas.

Everything resolves offline: the UCP schemas are vendored under spec/vendor/ucp/2026-08-25 and any
unknown $ref fails the test instead of reaching the network.
"""

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

SPEC = Path(__file__).resolve().parent.parent
VENDOR = SPEC / "vendor" / "ucp" / "2026-08-25"
OUR_HOST = "https://ar2p.dev/"
UCP = "https://ucp.dev/2026-08-25/schemas/"
HANDLER = OUR_HOST + "handlers/codi_push/schema.json#/$defs/dev.ar2p.codi_push/"
CODI_EXT = OUR_HOST + "handlers/codi_push/extensions/codi_approval.json#/$defs/dev.ucp.shopping.checkout"
MANDATE_EXT = OUR_HOST + "mandate/extension.json#/$defs/dev.ucp.shopping.checkout"
ACTION = "dev.ar2p.codi_approval.await_bank_approval"


def load(path: Path) -> Any:
    return json.loads(path.read_text())


def own_schema_files() -> list[Path]:
    """JSON files we publish as schemas: everything under spec/ with a top-level $schema, minus vendored."""
    files = [p for p in SPEC.rglob("*.json") if VENDOR not in p.parents and p.name != "pey-openapi.json"]
    return sorted(p for p in files if isinstance(load(p), dict) and "$schema" in load(p))


def vendored_files() -> list[Path]:
    return sorted((VENDOR / "schemas").rglob("*.json"))


def build_registry() -> Registry:  # type: ignore[type-arg]
    docs = [load(p) for p in own_schema_files() + vendored_files()]
    return Registry().with_resources((d["$id"], Resource.from_contents(d, DRAFT202012)) for d in docs)


REGISTRY = build_registry()


def validator(ref: str) -> Draft202012Validator:
    return Draft202012Validator(
        {"$ref": ref}, registry=REGISTRY, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def check(ref: str, instance: Any) -> None:
    errors = sorted(validator(ref).iter_errors(instance), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)


def rejects(ref: str, instance: Any) -> None:
    with pytest.raises(ValidationError):
        validator(ref).validate(instance)


# --- every schema is itself valid ----------------------------------------------------------------


@pytest.mark.parametrize("path", own_schema_files(), ids=lambda p: str(p.relative_to(SPEC)))
def test_own_schema_is_valid_draft_2020_12_with_id_matching_its_path(path: Path) -> None:
    schema = load(path)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)
    assert schema["$id"] == OUR_HOST + path.relative_to(SPEC).as_posix()


@pytest.mark.parametrize("path", vendored_files(), ids=lambda p: str(p.relative_to(VENDOR)))
def test_vendored_ucp_schema_is_valid_and_unmodified(path: Path) -> None:
    Draft202012Validator.check_schema(load(path))
    sources = load(VENDOR / "SOURCES.json")
    entry = sources[path.relative_to(VENDOR).as_posix()]
    assert entry["url"] == load(path)["$id"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]


def all_refs(node: Any) -> list[str]:
    if isinstance(node, dict):
        found = [node["$ref"]] if isinstance(node.get("$ref"), str) else []
        return found + [r for v in node.values() for r in all_refs(v)]
    if isinstance(node, list):
        return [r for v in node for r in all_refs(v)]
    return []


@pytest.mark.parametrize("path", own_schema_files(), ids=lambda p: str(p.relative_to(SPEC)))
def test_every_ref_resolves_offline(path: Path) -> None:
    schema = load(path)
    resolver = REGISTRY.resolver(base_uri=schema["$id"])
    for ref in all_refs(schema):
        resolver.lookup(ref)  # raises Unresolvable for anything not vendored or ours
        assert not ref.startswith("https://ucp.dev/") or ref.startswith(UCP), f"unpinned UCP ref {ref}"


# --- UCP namespace authority binding (overview, "Derivation algorithm") --------------------------


def authority_binds(name: str, schema_url: str) -> bool:
    host = urlsplit(schema_url).hostname or ""
    prefix = ".".join(reversed(host.lower().rstrip(".").split(".")))
    return urlsplit(schema_url).scheme == "https" and (name == prefix or name.startswith(prefix + "."))


@pytest.mark.parametrize("path", own_schema_files(), ids=lambda p: str(p.relative_to(SPEC)))
def test_named_schema_is_served_from_its_namespace_authority(path: Path) -> None:
    schema = load(path)
    if "name" in schema:
        assert schema["name"].startswith("dev.ar2p.")
        assert authority_binds(schema["name"], schema["$id"])


def test_authority_check_rejects_a_non_aligned_host() -> None:
    # The fallback namespace sits under a public suffix; the binding check alone can't tell co-tenants apart.
    assert not authority_binds("dev.ar2p.codi_push", "https://cdn.ar2p.dev/x.json")
    assert not authority_binds("dev.ar2p.codi_push", "https://ar2p.example/x.json")


# --- examples ------------------------------------------------------------------------------------

EX = SPEC / "handlers" / "codi_push" / "examples"
MEX = SPEC / "mandate" / "examples"
CHECKOUT_RESPONSES = [
    "checkout_complete_in_progress.json",
    "checkout_completed.json",
    "checkout_incomplete_expired.json",
]


def all_example_files() -> set[Path]:
    return {p for p in SPEC.rglob("examples/*.json") if VENDOR not in p.parents}


def test_every_example_is_covered_by_a_validation_test() -> None:
    covered = {EX / n for n in CHECKOUT_RESPONSES} | {
        EX / "business_profile.json",
        EX / "platform_profile.json",
        EX / "complete_checkout_request.json",
        MEX / "mandate.json",
        MEX / "purchase_authorization_claims.json",
    }
    assert all_example_files() == covered


def test_business_profile_validates_against_ucp_and_our_business_schema() -> None:
    profile = load(EX / "business_profile.json")
    check(UCP + "profile.json#/$defs/business_schema", profile)
    for decl in profile["ucp"]["payment_handlers"]["dev.ar2p.codi_push"]:
        check(HANDLER + "business_schema", decl)
        assert authority_binds("dev.ar2p.codi_push", decl["schema"])
    for name, entries in profile["ucp"]["capabilities"].items():
        for entry in entries:
            assert authority_binds(name, entry["schema"])


def test_platform_profile_validates_against_ucp_and_our_platform_schema() -> None:
    profile = load(EX / "platform_profile.json")
    check(UCP + "profile.json#/$defs/platform_schema", profile)
    for decl in profile["ucp"]["payment_handlers"]["dev.ar2p.codi_push"]:
        check(HANDLER + "platform_schema", decl)
    assert profile["keys"][0]["alg"] == "ES256"


@pytest.mark.parametrize("name", CHECKOUT_RESPONSES)
def test_checkout_response_validates_against_base_and_both_extensions(name: str) -> None:
    checkout = load(EX / name)
    check(UCP + "shopping/checkout.json", checkout)
    check(CODI_EXT, checkout)
    check(MANDATE_EXT, checkout)
    for decl in checkout["ucp"]["payment_handlers"]["dev.ar2p.codi_push"]:
        check(HANDLER + "response_schema", decl)
        assert decl["config"]["checkout_binding"] == {
            "type": "dev.ucp.shopping.checkout",
            "id": checkout["id"],
        }


def test_complete_checkout_request_parts_validate() -> None:
    body = load(EX / "complete_checkout_request.json")
    for instrument in body["payment"]["instruments"]:
        check(UCP + "common/types/payment_instrument.json", instrument)
        check(HANDLER + "payment_instrument", instrument)
    check(
        OUR_HOST + "mandate/extension.json#/$defs/authorization_envelope", body["dev.ar2p.spending_mandate"]
    )


def test_mandate_examples_validate() -> None:
    check(OUR_HOST + "mandate/schema.json", load(MEX / "mandate.json"))
    check(OUR_HOST + "mandate/purchase_authorization.json", load(MEX / "purchase_authorization_claims.json"))


# --- the schemas reject what the spec forbids ---------------------------------------------------


def test_action_outstanding_forbids_completed_status_and_order() -> None:
    checkout = load(EX / "checkout_complete_in_progress.json")
    check(UCP + "shopping/checkout.json", {**checkout, "status": "completed"})  # base UCP can't see it
    rejects(CODI_EXT, {**checkout, "status": "completed"})
    rejects(CODI_EXT, {**checkout, "order": {"id": "ord_1", "permalink_url": "https://shop.example.com/o/1"}})


def test_action_config_without_expiry_is_rejected() -> None:
    checkout = load(EX / "checkout_complete_in_progress.json")
    del checkout["actions"][ACTION][0]["config"]["expires_at"]
    rejects(CODI_EXT, checkout)


@pytest.mark.parametrize("phone", ["000000000", "00000000000", "+520000000000", "000000000a"])
def test_instrument_phone_must_be_ten_digits(phone: str) -> None:
    instrument = load(EX / "complete_checkout_request.json")["payment"]["instruments"][0]
    instrument["credential"]["phone_number"] = phone
    rejects(HANDLER + "payment_instrument", instrument)


def test_response_config_requires_ucp_binding_with_capability_name() -> None:
    decl = load(EX / "checkout_complete_in_progress.json")["ucp"]["payment_handlers"]["dev.ar2p.codi_push"][0]
    bad = copy.deepcopy(decl)
    bad["config"]["checkout_binding"]["type"] = "checkout"  # the shape OPEN_PROTOCOL first sketched
    rejects(HANDLER + "response_schema", bad)
    del bad["config"]["checkout_binding"]
    rejects(HANDLER + "response_schema", bad)


@pytest.mark.parametrize(
    ("field", "value"),
    [("currency", "USD"), ("request_expiration_seconds", 359), ("beneficiary_name", "x" * 61)],
)
def test_business_config_rejects_out_of_range_values(field: str, value: Any) -> None:
    decl = load(EX / "business_profile.json")["ucp"]["payment_handlers"]["dev.ar2p.codi_push"][0]
    decl["config"][field] = value
    rejects(HANDLER + "business_schema", decl)


def test_mandate_can_never_waive_bank_approval_or_per_purchase_cap() -> None:
    mandate = load(MEX / "mandate.json")
    rejects(OUR_HOST + "mandate/schema.json", {**mandate, "require_bank_approval": False})
    rejects(
        OUR_HOST + "mandate/schema.json", {**mandate, "limits": {**mandate["limits"], "per_purchase": None}}
    )


# --- shared test vectors -------------------------------------------------------------------------


def test_mandate_eval_vectors_are_well_formed() -> None:
    vectors = load(SPEC / "test-vectors" / "mandate_eval.json")
    check(OUR_HOST + "test-vectors/mandate_eval.schema.json", vectors)
    names = [v["name"] for v in vectors]
    assert len(names) == len(set(names)) >= 20
    for v in vectors:
        assert (v["expect"]["reason"] == "ALLOW") == (v["expect"]["decision"] == "ALLOW"), v["name"]


def test_vector_phone_binding_follows_the_spec_formula_for_the_placeholder_phone() -> None:
    for v in load(SPEC / "test-vectors" / "mandate_eval.json"):
        digest = hashlib.sha256(f"{v['mandate']['id']}:0000000000".encode()).hexdigest()
        assert v["mandate"]["payer"]["phone_binding"] == f"sha256:{digest}", v["name"]


def test_no_real_phone_numbers_in_spec_data() -> None:
    for path in all_example_files() | {SPEC / "test-vectors" / "mandate_eval.json"}:
        for phone in re.findall(r'"phone_number":\s*"([^"]*)"', path.read_text()):
            assert re.fullmatch(r"0{9}[0-9]", phone), f"{path.name}: non-placeholder phone"


# --- Python's re.search lets "$" match before a trailing newline -----------------------------------


def patterned_nodes(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        own = [node] if isinstance(node.get("pattern"), str) else []
        return own + [n for v in node.values() for n in patterned_nodes(v)]
    if isinstance(node, list):
        return [n for v in node for n in patterned_nodes(v)]
    return []


@pytest.mark.parametrize("path", own_schema_files(), ids=lambda p: str(p.relative_to(SPEC)))
def test_every_pattern_is_closed_against_a_trailing_newline(path: Path) -> None:
    for node in patterned_nodes(load(path)):
        assert "maxLength" in node or node["pattern"].endswith("(?!\\n)$"), node["pattern"]


def test_trailing_newline_is_rejected_at_trust_boundaries() -> None:
    body = load(EX / "complete_checkout_request.json")
    instrument = body["payment"]["instruments"][0]
    rejects(
        HANDLER + "payment_instrument",
        {**instrument, "credential": {"type": "codi_phone", "phone_number": "0000000000\n"}},
    )
    rejects(HANDLER + "payment_instrument", {**instrument, "display": {"phone_last4": "XX00\n"}})
    jws = body["dev.ar2p.spending_mandate"]["authorization"] + "\n"
    rejects(OUR_HOST + "mandate/extension.json#/$defs/authorization_envelope", {"authorization": jws})
    claims = load(MEX / "purchase_authorization_claims.json")
    for field in ("sub", "phone_binding"):
        rejects(OUR_HOST + "mandate/purchase_authorization.json", {**claims, field: claims[field] + "\n"})
    mandate = load(MEX / "mandate.json")
    rejects(OUR_HOST + "mandate/schema.json", {**mandate, "id": mandate["id"] + "\n"})
