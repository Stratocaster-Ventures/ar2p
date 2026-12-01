"""UCP REST client edges: headers, error mapping, write timeouts as outcome-unknown, unsafe ids."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from ar2p.ucp import UcpClient, UcpError, UcpOutcomeUnknown

BASE = "https://shop.test/ucp/v1"
EX = Path(__file__).resolve().parents[4] / "spec" / "handlers" / "codi_push" / "examples"


@pytest.fixture
def client() -> UcpClient:
    return UcpClient(BASE, agent_profile_url="https://platform.test/.well-known/ucp")


@respx.mock
def test_get_parses_the_published_example(client: UcpClient) -> None:
    data = json.loads((EX / "checkout_complete_in_progress.json").read_text())
    route = respx.get(f"{BASE}/checkout-sessions/chk_1").respond(200, json=data)
    co = client.get_checkout("chk_1")
    assert co.total() == 64900
    assert co.codi_handler() is not None and co.codi_handler().id == "codi_push_tienda_demo"  # type: ignore[union-attr]
    assert co.await_action() is not None
    h = route.calls.last.request.headers
    assert h["UCP-Agent"] == 'profile="https://platform.test/.well-known/ucp"' and h["Request-Id"]
    expired = client._checkout(json.loads((EX / "checkout_incomplete_expired.json").read_text()))
    assert expired.error_codes() == ("codi_request_expired",)


@respx.mock
def test_complete_sends_idempotency_key_and_maps_errors(client: UcpClient) -> None:
    route = respx.post(f"{BASE}/checkout-sessions/chk_1/complete")
    route.respond(400, json={"messages": [{"type": "error", "code": "payment_failed"}]})
    with pytest.raises(UcpError) as e:
        client.complete_checkout("chk_1", {}, idempotency_key="k-1")
    assert not isinstance(e.value, UcpOutcomeUnknown) and e.value.codes == ("payment_failed",)
    assert route.calls.last.request.headers["Idempotency-Key"] == "k-1"

    route.side_effect = httpx.ReadTimeout("slow")
    with pytest.raises(UcpOutcomeUnknown):
        client.complete_checkout("chk_1", {}, idempotency_key="k-1")
    route.side_effect = None
    route.respond(502)
    with pytest.raises(UcpOutcomeUnknown):
        client.complete_checkout("chk_1", {}, idempotency_key="k-1")


@respx.mock
def test_read_timeout_is_a_plain_error(client: UcpClient) -> None:
    respx.get(f"{BASE}/checkout-sessions/chk_1").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(UcpError) as e:
        client.get_checkout("chk_1")
    assert not isinstance(e.value, UcpOutcomeUnknown)


@pytest.mark.parametrize("bad", ["", "../admin", "a/b", "a?x=1", "a#f", "%2e%2e", ".."])
def test_ids_cannot_change_the_path(client: UcpClient, bad: str) -> None:
    with pytest.raises(UcpError):
        client.get_checkout(bad)


@respx.mock
def test_checkout_without_exactly_one_total_is_rejected(client: UcpClient) -> None:
    data = json.loads((EX / "checkout_completed.json").read_text())
    data["totals"] = [{"type": "subtotal", "amount": 1}]
    respx.get(f"{BASE}/checkout-sessions/chk_1").respond(200, json=data)
    with pytest.raises(UcpError):
        client.get_checkout("chk_1").total()


@respx.mock
def test_unreadable_accepted_write_is_outcome_unknown(client: UcpClient) -> None:
    route = respx.post(f"{BASE}/checkout-sessions/chk_1/complete")
    for resp in (
        httpx.Response(200, text="<html>ok</html>"),
        httpx.Response(200, json={"status": "new_state"}),
    ):
        route.mock(return_value=resp)
        with pytest.raises(UcpOutcomeUnknown):
            client.complete_checkout("chk_1", {}, idempotency_key="k-1")
    respx.get(f"{BASE}/checkout-sessions/chk_1").respond(200, json={"status": "new_state"})
    with pytest.raises(UcpError) as e:
        client.get_checkout("chk_1")
    assert not isinstance(e.value, UcpOutcomeUnknown)
