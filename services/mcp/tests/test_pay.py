"""The money tools end to end in process: pay_with_codi, get_checkout_status, resend_codi_request.

Assertions are on the tool results AND on what reached the merchant (`complete` calls, pushes: phone, amount).
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fake_ucp_merchant import HANDLER_ID

from ar2p.mandate import SpendState
from ar2p_mcp.stores import PayState
from tests.mcp_world import PHONE, World, build_world, make_mandate


def sc(r: Any) -> dict[str, Any]:
    assert r.structured_content is not None, r.content
    return dict(r.structured_content)


async def pay(w: World, checkout_id: str, code: str | None = None) -> Any:
    return await w.call("pay_with_codi", {"checkout_id": checkout_id, "mandate_code": code or w.code})


async def test_happy_path_push_goes_to_mandate_phone_for_merchant_total(world: World) -> None:
    cid = await world.cart("var_sudadera_m")
    r = await pay(world, cid)
    assert not r.is_error
    out = sc(r)
    assert out["status"] == "awaiting_bank_approval"
    assert out["action"]["amount"]["amount"] == 89900
    assert out["action"]["phone_last4"] == "XX00"
    assert "NOT paid yet" in r.content[0].text  # type: ignore[union-attr]
    assert world.pusher.pushes == [{"txn": "txn_1", "amount": 89900, "phone": PHONE, "charge_id": f"{cid}:1"}]

    s = sc(await world.call("get_checkout_status", {"checkout_id": cid}))
    assert s["status"] == "awaiting_bank_approval" and s["seconds_left"] == 600

    world.pusher.pay("txn_1")
    s = sc(await world.call("get_checkout_status", {"checkout_id": cid}))
    assert s["status"] == "paid"
    assert s["order"]["name"] == "#1042"
    assert s["order"]["url"].startswith("https://")  # a normal store's link does come through
    entries = world.deps.spends.entries(world.mandate_id)
    assert [(e.amount, e.state) for e in entries] == [(89900, SpendState.CONFIRMED)]
    # polling again is harmless
    assert sc(await world.call("get_checkout_status", {"checkout_id": cid}))["status"] == "paid"


async def test_retry_replays_and_never_sends_a_second_request(world: World) -> None:
    cid = await world.cart()
    first = sc(await pay(world, cid))
    again = await pay(world, cid)
    assert not again.is_error
    assert sc(again)["action"] == first["action"]
    assert "already sent" in sc(again)["message"]
    assert world.merchant.complete_calls == 1
    assert len(world.pusher.pushes) == 1


async def test_concurrent_pays_of_one_checkout_make_one_request(world: World) -> None:
    cid = await world.cart()
    results = await asyncio.gather(*(pay(world, cid) for _ in range(5)))
    assert len(world.pusher.pushes) == 1
    assert world.merchant.complete_calls == 1
    for r in results:  # every caller learns it is pending, never "failed, try again"
        assert (not r.is_error and sc(r)["status"] == "awaiting_bank_approval") or sc(r)[
            "reason"
        ] == "IN_PROGRESS"


async def test_over_per_purchase_is_refused_without_calling_the_merchant(world: World) -> None:
    cid = await world.cart("var_cafetera")  # $25,000 > $1,000 per purchase
    r = await pay(world, cid)
    assert r.is_error
    out = sc(r)
    assert (out["status"], out["reason"]) == ("refused", "OVER_PER_PURCHASE")
    assert out["rules_url"].endswith(f"/m/{world.mandate_id}/edit")
    assert world.merchant.complete_calls == 0 and world.pusher.pushes == []
    assert world.deps.spends.entries(world.mandate_id) == []


async def test_day_cap_counts_reserved_spends(world: World) -> None:
    # per_day 1500.00: one sudadera (899) reserved, a second one must be refused.
    a, b = await world.cart("var_sudadera_m"), await world.cart("var_sudadera_m")
    assert not (await pay(world, a)).is_error
    r = await pay(world, b)
    assert sc(r)["reason"] == "OVER_PER_DAY"
    assert len(world.pusher.pushes) == 1


async def test_revoked_mandate_is_refused(world: World) -> None:
    code, _ = make_mandate(world.deps, status="REVOKED")
    r = await pay(world, await world.cart(), code)
    assert sc(r)["reason"] == "MANDATE_NOT_ACTIVE"
    assert world.pusher.pushes == []


async def test_injected_phone_or_amount_argument_is_rejected(world: World) -> None:
    cid = await world.cart()
    for extra in ({"phone": "0000000009"}, {"amount": 100}, {"phone_number": "0000000009"}):
        r = await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": world.code, **extra})
        assert r.is_error and sc(r)["reason"] == "INVALID_ARGUMENT"
        assert world.code not in str(r.content) + str(sc(r))
    assert world.pusher.pushes == [] and world.merchant.complete_calls == 0


async def test_price_change_after_cart_needs_the_user_again(world: World) -> None:
    cid = await world.cart()
    world.merchant.prices["var_taza"] = 70000
    r = await pay(world, cid)
    assert sc(r)["reason"] == "PRICE_CHANGED"
    assert sc(r)["new_total"]["amount"] == 70000
    assert world.pusher.pushes == []
    r = await pay(world, cid)  # the agent showed the new total and the user said pay again
    assert not r.is_error
    assert world.pusher.pushes[0]["amount"] == 70000


async def test_expiry_releases_then_resend_sends_one_new_request(world: World) -> None:
    cid = await world.cart()
    await pay(world, cid)
    # resend while still pending replays, never pushes
    r = await world.call("resend_codi_request", {"checkout_id": cid, "mandate_code": world.code})
    assert sc(r)["status"] == "awaiting_bank_approval" and len(world.pusher.pushes) == 1

    world.merchant.sessions[cid].expired = True
    s = sc(await world.call("get_checkout_status", {"checkout_id": cid}))
    assert s["status"] == "expired"
    assert [e.state for e in world.deps.spends.entries(world.mandate_id)] == [SpendState.RELEASED]

    r = await pay(world, cid)
    assert sc(r)["reason"] == "REQUEST_EXPIRED"
    r = await world.call("resend_codi_request", {"checkout_id": cid, "mandate_code": world.code})
    assert sc(r)["status"] == "awaiting_bank_approval"
    r2 = await world.call("resend_codi_request", {"checkout_id": cid, "mandate_code": world.code})
    assert sc(r2)["status"] == "awaiting_bank_approval"
    assert [p["charge_id"] for p in world.pusher.pushes] == [f"{cid}:1", f"{cid}:2"]
    states = sorted(e.state for e in world.deps.spends.entries(world.mandate_id))
    assert states == sorted([SpendState.RELEASED, SpendState.RESERVED])


async def test_resend_before_any_request_is_refused(world: World) -> None:
    cid = await world.cart()
    r = await world.call("resend_codi_request", {"checkout_id": cid, "mandate_code": world.code})
    assert sc(r)["reason"] == "NOT_EXPIRED"


async def test_status_before_pay_never_says_paid(world: World) -> None:
    cid = await world.cart()
    r = await world.call("get_checkout_status", {"checkout_id": cid})
    assert not r.is_error and sc(r)["status"] == "not_started" and "NOT paid" in sc(r)["message"]


async def test_unknown_checkout(world: World) -> None:
    r = await pay(world, "chk_nope")
    assert sc(r)["reason"] == "CHECKOUT_UNKNOWN"


async def test_another_mandate_cannot_take_over_a_checkout(world: World) -> None:
    cid = await world.cart()
    await pay(world, cid)
    other, _ = make_mandate(world.deps, phone="0000000001")
    r = await pay(world, cid, other)
    assert sc(r)["reason"] == "CHECKOUT_IN_USE"
    assert len(world.pusher.pushes) == 1


async def test_merchant_rejecting_the_authorization_fails_and_releases(world: World) -> None:
    world.merchant.jwks = lambda: []  # the business can't verify our signature
    cid = await world.cart()
    r = await pay(world, cid)
    out = sc(r)
    assert r.is_error and (out["status"], out["reason"]) == ("failed", "MERCHANT_REFUSED")
    assert "authorization" in out["message"]
    assert world.pusher.pushes == []
    assert [e.state for e in world.deps.spends.entries(world.mandate_id)] == [SpendState.RELEASED]


async def test_wrong_code_is_rate_limited_per_prefix(world: World) -> None:
    cid = await world.cart()
    wrong = world.code[:-1] + ("0" if world.code[-1] != "0" else "1")
    for _ in range(5):
        assert sc(await pay(world, cid, wrong))["reason"] == "MANDATE_NOT_FOUND"
    assert sc(await pay(world, cid, wrong))["reason"] == "CODE_LOCKED"
    assert sc(await pay(world, cid))["reason"] == "CODE_LOCKED"  # the right code too, until the window ends
    world.clock.advance(minutes=16)
    assert not (await pay(world, cid)).is_error


class TimeoutOnComplete(httpx.BaseTransport):
    """The merchant applies `complete` but the response never arrives (the worst case for double payment)."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        res = self.inner.handle_request(request)
        if request.url.path.endswith("/complete"):
            res.read()
            raise httpx.ReadTimeout("timed out", request=request)
        return res


@pytest.fixture
def flaky_world() -> Iterator[World]:
    yield from build_world(TimeoutOnComplete)


async def test_timeout_on_complete_never_leads_to_a_second_push(flaky_world: World) -> None:
    w = flaky_world
    cid = await w.cart()
    r = await pay(w, cid)
    assert sc(r)["reason"] == "OUTCOME_UNKNOWN"
    assert len(w.pusher.pushes) == 1  # it did go out
    r = await pay(w, cid)  # the model retries
    assert sc(r)["reason"] == "IN_PROGRESS"
    s = sc(await w.call("get_checkout_status", {"checkout_id": cid}))  # reconciles from the merchant
    assert s["status"] == "awaiting_bank_approval"
    r = await pay(w, cid)
    assert sc(r)["status"] == "awaiting_bank_approval"
    assert len(w.pusher.pushes) == 1 and w.merchant.complete_calls == 1
    w.pusher.pay("txn_1")
    assert sc(await w.call("get_checkout_status", {"checkout_id": cid}))["status"] == "paid"


async def test_other_store_checkout_is_not_paid_from_this_mandate(world: World) -> None:
    world.add_store("codi_push_otra", "Otra Tienda")
    # The fake advertises HANDLER_ID, not codi_push_otra: the server refuses a handler/registry mismatch.
    r = await world.call(
        "create_checkout",
        {
            "store_id": "codi_push_otra",
            "items": [{"variant_id": "var_taza", "quantity": 1}],
            "shipping_address": {
                "first_name": "Ana",
                "last_name": "P",
                "address1": "x",
                "city": "y",
                "province": "z",
                "zip": "45100",
            },
        },
    )
    assert sc(r)["reason"] == "STORE_NO_CODI"
    assert HANDLER_ID != "codi_push_otra"


async def test_abandoned_request_does_not_hold_the_cap_forever(world: World) -> None:
    a = await world.cart("var_sudadera_m")
    await pay(world, a)  # the user never approves and the agent never polls again
    world.merchant.sessions[a].expired = True
    world.clock.advance(minutes=11)
    b = await world.cart("var_sudadera_m")  # 899 + 899 > 1500 per day only if the first still counted
    r = await pay(world, b)
    assert not r.is_error, sc(r)
    assert sorted(e.state for e in world.deps.spends.entries(world.mandate_id)) == sorted(
        [SpendState.RELEASED, SpendState.RESERVED]
    )
    assert world.deps.checkouts.get(a).state.value == "EXPIRED"  # type: ignore[union-attr]


async def test_unexpired_request_keeps_its_reservation(world: World) -> None:
    a = await world.cart("var_sudadera_m")
    await pay(world, a)
    b = await world.cart("var_sudadera_m")
    assert sc(await pay(world, b))["reason"] == "OVER_PER_DAY"
    assert world.merchant.complete_calls == 1


class GarbledComplete(httpx.BaseTransport):
    """The merchant accepts `complete` (the push goes out) but answers 200 with a body we can't read."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        res = self.inner.handle_request(request)
        if request.url.path.endswith("/complete"):
            res.read()
            return httpx.Response(200, json={"id": "x", "status": "something_new"})
        return res


@pytest.fixture
def garbled_world() -> Iterator[World]:
    yield from build_world(GarbledComplete)


async def test_unreadable_2xx_on_complete_is_unknown_not_failed(garbled_world: World) -> None:
    w = garbled_world
    cid = await w.cart()
    r = await pay(w, cid)
    assert sc(r)["reason"] == "OUTCOME_UNKNOWN"  # never "failed": the push is out
    assert [e.state for e in w.deps.spends.entries(w.mandate_id)] == [SpendState.RESERVED]
    assert sc(await pay(w, cid))["reason"] == "IN_PROGRESS"
    assert len(w.pusher.pushes) == 1
    s = sc(await w.call("get_checkout_status", {"checkout_id": cid}))  # reconciles from the GET
    assert s["status"] == "awaiting_bank_approval"


async def test_poll_during_a_resend_does_not_end_the_new_claim(world: World) -> None:
    cid = await world.cart()
    await pay(world, cid)
    world.merchant.sessions[cid].expired = True
    assert sc(await world.call("get_checkout_status", {"checkout_id": cid}))["status"] == "expired"
    # A resend has claimed attempt 2 and reserved; its `complete` is still in flight, so the merchant still
    # shows attempt 1's codi_request_expired message.
    rec = world.deps.checkouts.get(cid)
    assert rec is not None
    m = world.deps.mandates.by_prefix(world.code.split("-")[1])[0].mandate()  # type: ignore[attr-defined]
    world.deps.spends.reserve(m, f"{cid}#2", "codi_push_tienda_fake", 64900, world.clock(), world.clock())
    claim = world.deps.checkouts.save(
        rec.model_copy(
            update={
                "state": PayState.PAYING,
                "attempt": 2,
                "spend_id": f"{cid}#2",
                "updated_at": world.clock(),
            }
        )
    )
    assert claim is not None
    s = sc(await world.call("get_checkout_status", {"checkout_id": cid}))
    assert s["status"] == "awaiting_bank_approval"
    live = [e.state for e in world.deps.spends.entries(world.mandate_id)]
    assert sorted(live) == sorted([SpendState.RELEASED, SpendState.RESERVED])
    world.clock.advance(seconds=61)  # the claim's complete never landed
    assert sc(await world.call("get_checkout_status", {"checkout_id": cid}))["status"] == "expired"
    assert {e.state for e in world.deps.spends.entries(world.mandate_id)} == {SpendState.RELEASED}


async def test_a_merchant_order_link_that_is_not_https_never_reaches_the_user(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pay widget renders order.url as a link: a store must not be able to plant javascript: there.
    import fake_ucp_merchant

    original = fake_ucp_merchant.FakeMerchant._refresh

    def evil(self: Any, s: Any) -> None:
        original(self, s)
        if s.order:
            s.order["permalink_url"] = "javascript:alert(1)"

    monkeypatch.setattr(fake_ucp_merchant.FakeMerchant, "_refresh", evil)
    cid = await world.cart()
    assert not (await pay(world, cid)).is_error
    world.pusher.pay("txn_1")
    s = sc(await world.call("get_checkout_status", {"checkout_id": cid}))
    assert s["status"] == "paid" and s["order"].get("url") is None


async def test_failure_preparing_the_request_is_a_structured_error_not_a_crash(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> str:
        raise RuntimeError("kms unavailable")

    monkeypatch.setattr(world.deps.phones, "decrypt", broken)
    cid = await world.cart()
    r = await pay(world, cid)
    assert r.is_error and sc(r)["reason"] == "INTERNAL"
    assert world.merchant.complete_calls == 0 and world.pusher.pushes == []
    assert [e.state for e in world.deps.spends.entries(world.mandate_id)] == [SpendState.RELEASED]
    assert world.deps.checkouts.get(cid).state is PayState.FAILED  # type: ignore[union-attr]
