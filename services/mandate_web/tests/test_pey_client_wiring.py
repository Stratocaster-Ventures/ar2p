"""Which Pey client each stage gets (ADR 008). No network: only construction is checked."""

import sys
import types
from typing import Any

import pytest

from ar2p.pey import PeyClient, PeyGuardError
from ar2p_mandate_web.deps import NoPey, pey_client


@pytest.fixture
def fake_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    class _SM:
        def get_secret_value(self, SecretId: str) -> dict[str, str]:
            return {"SecretString": "test-key-not-real"}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda _name: _SM()))


BASE: dict[str, Any] = {"STAGE": "dev", "PEY_KEY_SECRET_ARN": "arn:test"}


def test_dev_without_opt_in_never_reaches_pey(fake_secrets: None) -> None:
    assert isinstance(pey_client(BASE), NoPey)
    assert isinstance(pey_client({**BASE, "PEY_LIVE": "0", "CODI_TEST_PHONE": "0000000000"}), NoPey)


def test_dev_opt_in_needs_the_test_phone(fake_secrets: None) -> None:
    with pytest.raises(PeyGuardError):
        pey_client({**BASE, "PEY_LIVE": "1"})


def test_dev_opt_in_builds_a_live_client_that_keeps_the_guards(fake_secrets: None) -> None:
    c = pey_client({**BASE, "PEY_LIVE": "1", "CODI_TEST_PHONE": "0000000000"})
    assert isinstance(c, PeyClient)
    # Outside prod the client refuses other phones and amounts over $0.01 before any request.
    from decimal import Decimal

    with pytest.raises(PeyGuardError):
        c.create_push(
            amount=Decimal("0.02"), phone="0000000000", concept="t", num_ref="1", metadata={"chargeId": "c"}
        )
    with pytest.raises(PeyGuardError):
        c.create_push(
            amount=Decimal("0.01"), phone="0000000001", concept="t", num_ref="1", metadata={"chargeId": "c"}
        )


def test_a_pey_double_never_gets_the_real_key(fake_secrets: None) -> None:
    c = pey_client({**BASE, "PEY_BASE_URL": "https://sim.example.test", "CODI_TEST_PHONE": "0000000001"})
    assert isinstance(c, PeyClient)
    auth = c._http.headers["Authorization"]
    assert "test-key-not-real" not in auth and auth == "Bearer sim-key-not-real"


def test_the_hosted_double_gets_its_stage_token_never_the_real_key(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = {"arn:test": "test-key-not-real", "arn:sim-token": "sim-token-not-real"}

    class _SM:
        def get_secret_value(self, SecretId: str) -> dict[str, str]:
            return {"SecretString": stored[SecretId]}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda _name: _SM()))
    env = {**BASE, "PEY_BASE_URL": "https://sim.example.test/platform", "CODI_TEST_PHONE": "0000000001"}
    c = pey_client({**env, "PEY_SIM_TOKEN_SECRET_ARN": "arn:sim-token"})
    assert c._http.headers["Authorization"] == "Bearer sim-token-not-real"  # type: ignore[union-attr]


def test_a_pey_double_keeps_the_money_guards(fake_secrets: None) -> None:
    from decimal import Decimal

    c = pey_client({**BASE, "PEY_BASE_URL": "https://sim.example.test", "CODI_TEST_PHONE": "0000000001"})
    for amount, phone in ((Decimal("0.02"), "0000000001"), (Decimal("0.01"), "0000000002")):
        with pytest.raises(PeyGuardError):
            c.create_push(amount=amount, phone=phone, concept="t", num_ref="1", metadata={"chargeId": "c"})


def test_prod_ignores_a_base_url_and_never_sends_its_key_there(fake_secrets: None) -> None:
    c = pey_client({**BASE, "STAGE": "prod", "PEY_BASE_URL": "https://sim.example.test"})
    assert isinstance(c, PeyClient)
    assert str(c._http.base_url).startswith("https://api.pey.mx")
    assert c._http.headers["Authorization"] == "Bearer test-key-not-real"
