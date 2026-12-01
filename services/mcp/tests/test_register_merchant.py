"""The registry script only trusts what the store's UCP profile advertises."""

import json
from pathlib import Path

import pytest
from register_merchant import check_profile, main

PROFILE = (
    Path(__file__).resolve().parents[3]
    / "spec"
    / "handlers"
    / "codi_push"
    / "examples"
    / "business_profile.json"
)


def test_profile_must_advertise_the_handler_and_one_https_rest_endpoint() -> None:
    profile = json.loads(PROFILE.read_text())
    assert check_profile(profile, "codi_push_tienda_demo") == "https://shop.example.com/ucp/v1"
    with pytest.raises(ValueError, match="does not advertise"):
        check_profile(profile, "codi_push_other")
    profile["ucp"]["services"]["dev.ucp.shopping"][0]["endpoint"] = "http://shop.example.com/ucp/v1"
    with pytest.raises(ValueError, match="https"):
        check_profile(profile, "codi_push_tienda_demo")


def test_demo_without_profile_url_writes_nothing() -> None:
    assert main(["--demo", "--table", "x"]) == 2
