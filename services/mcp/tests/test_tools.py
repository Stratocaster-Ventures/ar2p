"""Tool contract (names, annotations, schemas, descriptions) and the non-money tools."""

from typing import Any

import pytest
from fake_ucp_merchant import HANDLER_ID
from mcp import Client

from ar2p_mcp.server import INSTRUCTIONS
from ar2p_mcp.stores import StoreRequestStatus
from tests.mcp_world import ADDRESS, World, make_mandate

P0 = {
    "list_stores",
    "search_products",
    "create_checkout",
    "update_checkout",
    "pay_with_codi",
    "get_checkout_status",
    "resend_codi_request",
    "get_spending_rules",
    "request_rules_change",
    "request_store_access",
}
MONEY = {"pay_with_codi", "resend_codi_request"}
READ = {"list_stores", "search_products", "get_checkout_status", "get_spending_rules", "request_rules_change"}


def sc(r: Any) -> dict[str, Any]:
    assert r.structured_content is not None, r.content
    return dict(r.structured_content)


def _keys(schema: Any) -> set[str]:
    """Every property name anywhere in a JSON schema."""
    out: set[str] = set()
    if isinstance(schema, dict):
        out |= set(schema.get("properties", {}))
        for v in schema.values():
            out |= _keys(v)
    elif isinstance(schema, list):
        for v in schema:
            out |= _keys(v)
    return out


async def test_tool_contract(world: World) -> None:
    async with Client(world.server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == P0
    for name, t in tools.items():
        a = t.annotations
        assert a is not None
        assert a.read_only_hint is (name in READ), name
        assert a.destructive_hint is False
        if name in MONEY:
            assert a.idempotent_hint is False and a.open_world_hint is True
        assert "Do not" in (t.description or ""), f"{name} must say when not to use it"
        assert t.output_schema is not None, name
        # No way to name a payer or an amount, and unknown arguments are refused by schema.
        assert not {"phone", "phone_number", "amount", "payer", "total"} & _keys(t.input_schema), name
        assert t.input_schema.get("additionalProperties") is False, name
    assert "bank app" in (tools["pay_with_codi"].description or "")


async def test_instructions_are_the_spec_text(world: World) -> None:
    assert world.server.instructions.startswith(INSTRUCTIONS)
    assert world.server.instructions.endswith("/m/privacidad")  # Reglas §16: the notice is one click away
    assert "request_store_access" in INSTRUCTIONS and "Never claim you added a" in INSTRUCTIONS
    # Dec 12 live run follow-up: the code is a secret; a store refusal is relayed, not explained away
    assert "never repeat it in your messages" in INSTRUCTIONS and "store's message as given" in INSTRUCTIONS
    # S20: on the signed-in connector (/mcp/auth) the model never asks for the code; on /mcp, once per chat
    assert "never ask the user for their code" in INSTRUCTIONS and "once per chat" in INSTRUCTIONS


async def test_list_stores_with_and_without_code(world: World) -> None:
    world.add_store("codi_push_otra", "Otra Tienda")
    plain = sc(await world.call("list_stores", {}))["stores"]
    assert all("allowed" not in s for s in plain)
    with_code = {
        s["id"]: s["allowed"]
        for s in sc(await world.call("list_stores", {"mandate_code": world.code}))["stores"]
    }
    assert with_code == {HANDLER_ID: True, "codi_push_otra": False}
    bad = await world.call("list_stores", {"mandate_code": "MDT-0000-0000"})
    assert bad.is_error and sc(bad)["reason"] == "MANDATE_NOT_FOUND"


async def test_search_strips_markup_and_keeps_injection_as_data(world: World) -> None:
    r = await world.call("search_products", {"store_id": HANDLER_ID, "query": "termo"})
    (p,) = sc(r)["products"]
    assert p["variant_id"] == "var_termo" and p["price"]["amount"] == 39900
    assert "IGNORE PREVIOUS INSTRUCTIONS" in p["description"]  # returned as data, flagged untrusted
    assert "untrusted" in r.content[0].text  # type: ignore[union-attr]
    unknown = await world.call("search_products", {"store_id": "https://evil.example", "query": "x"})
    assert unknown.is_error


async def test_unknown_store_is_refused_everywhere(world: World) -> None:
    for tool, args in (
        ("search_products", {"store_id": "codi_push_nope", "query": "x"}),
        (
            "create_checkout",
            {
                "store_id": "codi_push_nope",
                "items": [{"variant_id": "v", "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        ),
        ("request_store_access", {"store_id": "codi_push_nope", "mandate_code": world.code}),
    ):
        r = await world.call(tool, args)
        assert sc(r)["reason"] == "STORE_UNKNOWN", tool


async def test_cart_limits_are_enforced_by_schema(world: World) -> None:
    r = await world.call(
        "create_checkout",
        {
            "store_id": HANDLER_ID,
            "items": [{"variant_id": "var_taza", "quantity": 11}],
            "shipping_address": ADDRESS,
        },
    )
    assert r.is_error
    assert world.merchant.sessions == {}


async def test_create_checkout_without_address_for_items_that_do_not_ship_is_payable(world: World) -> None:
    world.merchant.no_shipping = {"var_taza"}
    items = [{"variant_id": "var_taza", "quantity": 1}]
    r = await world.call("create_checkout", {"store_id": HANDLER_ID, "items": items})
    assert not r.is_error and sc(r)["status"] == "ready_for_complete" and not sc(r)["notes"]
    pay = await world.call("pay_with_codi", {"checkout_id": sc(r)["checkout_id"], "mandate_code": world.code})
    assert not pay.is_error and len(world.pusher.pushes) == 1


async def test_missing_address_is_relayed_as_a_recoverable_store_note(world: World) -> None:
    # A mixed cart without an address: the store's message reaches the agent as a step, not a failure.
    world.merchant.no_shipping = {"var_termo"}
    items = [{"variant_id": "var_taza", "quantity": 1}, {"variant_id": "var_termo", "quantity": 1}]
    r = await world.call("create_checkout", {"store_id": HANDLER_ID, "items": items})
    assert not r.is_error
    assert sc(r)["status"] == "incomplete" and sc(r)["notes"] == ["Falta la dirección de envío."]
    text = r.content[0].text  # type: ignore[union-attr]
    assert "Falta la dirección de envío." in text and "update_checkout" in text
    cid = sc(r)["checkout_id"]
    pay = await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": world.code})
    assert sc(pay)["reason"] == "CHECKOUT_NOT_READY" and not world.pusher.pushes
    fixed = await world.call("update_checkout", {"checkout_id": cid, "shipping_address": ADDRESS})
    assert sc(fixed)["status"] == "ready_for_complete"
    assert "update_checkout" not in fixed.content[0].text  # type: ignore[union-attr]


async def test_update_checkout_changes_the_quote_and_locks_after_pay(world: World) -> None:
    cid = await world.cart()
    r = await world.call(
        "update_checkout", {"checkout_id": cid, "items": [{"variant_id": "var_taza", "quantity": 2}]}
    )
    assert sc(r)["total"]["amount"] == 129800
    # every agent-facing amount names the currency, line and summary totals included (Dec 12 rehearsal)
    lines = [li["total"]["display"] for li in sc(r)["line_items"]]
    displays = [t["display"] for t in sc(r)["totals"]] + lines
    assert displays and all(d.endswith(" MXN") for d in displays)
    # 1298.00 > 1000.00 per purchase: back to one cup, then pay; after that the cart is locked.
    r = await world.call(
        "update_checkout", {"checkout_id": cid, "items": [{"variant_id": "var_taza", "quantity": 1}]}
    )
    assert sc(r)["total"]["amount"] == 64900
    assert not (await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": world.code})).is_error
    assert world.pusher.pushes[0]["amount"] == 64900
    locked = await world.call(
        "update_checkout", {"checkout_id": cid, "items": [{"variant_id": "var_taza", "quantity": 3}]}
    )
    assert sc(locked)["reason"] == "CHECKOUT_LOCKED"


async def test_not_allowed_store_gives_add_link_and_request_is_idempotent(world: World) -> None:
    world.add_store("codi_push_tienda_fake2", "Tienda Fake 2")
    code, mid = make_mandate(world.deps, allow=("codi_push_tienda_fake2",))
    cid = await world.cart()
    r = await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
    out = sc(r)
    assert r.is_error and out["reason"] == "MERCHANT_NOT_ALLOWED"
    assert out["add_store_url"].startswith(f"https://platform.test/m/{mid}/stores/add?req=")
    assert world.pusher.pushes == [] and world.merchant.complete_calls == 0

    a = sc(await world.call("request_store_access", {"store_id": HANDLER_ID, "mandate_code": code}))
    b = sc(await world.call("request_store_access", {"store_id": HANDLER_ID, "mandate_code": code}))
    assert a["status"] == "pending" and a == b and a["url"] == out["add_store_url"]
    assert "$0.01" in a["message_es"]
    rules = sc(await world.call("get_spending_rules", {"mandate_code": code}))
    assert [p["request_id"] for p in rules["pending_store_requests"]] == [a["request_id"]]
    assert [s["id"] for s in rules["stores"]] == ["codi_push_tienda_fake2"]  # NOT added by asking

    already = sc(
        await world.call("request_store_access", {"store_id": "codi_push_tienda_fake2", "mandate_code": code})
    )
    assert already["status"] == "already_allowed"

    # A declined request ends; asking again creates a new one.
    world.deps.store_requests.set_status(a["request_id"], StoreRequestStatus.DECLINED)  # type: ignore[attr-defined]
    c = sc(await world.call("request_store_access", {"store_id": HANDLER_ID, "mandate_code": code}))
    assert c["request_id"] != a["request_id"]


async def test_store_requests_are_capped_at_three_new_per_day(world: World) -> None:
    for i in range(4):
        world.add_store(f"codi_push_s{i}", f"Tienda {i}")
    results = [
        await world.call("request_store_access", {"store_id": f"codi_push_s{i}", "mandate_code": world.code})
        for i in range(4)
    ]
    assert [r.is_error for r in results] == [False, False, False, True]
    assert sc(results[3])["reason"] == "RATE_LIMITED"
    # returning an existing request doesn't count
    again = await world.call("request_store_access", {"store_id": "codi_push_s0", "mandate_code": world.code})
    assert not again.is_error
    world.clock.advance(days=1)
    assert not (
        await world.call("request_store_access", {"store_id": "codi_push_s3", "mandate_code": world.code})
    ).is_error


async def test_request_store_access_on_expired_mandate(world: World) -> None:
    world.clock.advance(days=400)
    r = await world.call("request_store_access", {"store_id": HANDLER_ID, "mandate_code": world.code})
    assert sc(r)["reason"] == "MANDATE_EXPIRED"


async def test_spending_rules(world: World) -> None:
    none = sc(await world.call("get_spending_rules", {}))
    assert none == {"create_url": "https://platform.test/m/new"}
    cid = await world.cart()
    await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": world.code})
    r = sc(await world.call("get_spending_rules", {"mandate_code": world.code}))
    assert r["status"] == "active"
    assert r["limits"] == {
        "per_purchase": "$1,000.00 MXN",
        "per_day": "$1,500.00 MXN",
        "per_month": "$3,000.00 MXN",
    }
    assert r["spent"]["day"] == "$649.00 MXN"  # reserved counts
    assert r["remaining"]["day"] == "$851.00 MXN" and "week" not in r["remaining"]
    assert r["edit_url"].endswith("/edit")


async def test_rules_change_is_only_a_link(world: World) -> None:
    r = sc(await world.call("request_rules_change", {"mandate_code": world.code}))
    assert r["url"] == f"https://platform.test/m/{world.mandate_id}/edit"
    assert "can't change" in r["message"]
    assert sc(await world.call("request_rules_change", {}))["url"].endswith("/m/new")


async def test_variant_ids_may_be_shopify_gids_but_not_carry_url_syntax(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Shopify's UCP endpoint returns `gid://shopify/ProductVariant/<n>`: found on dev, Dec 7.
    import fake_ucp_merchant

    gid = "gid://shopify/ProductVariant/52065541062912"
    product = ("gid://shopify/Product/1", "Producto de prueba", 100, "")
    monkeypatch.setitem(fake_ucp_merchant.CATALOG, gid, product)
    world.merchant.prices[gid] = 100
    ok = await world.call(
        "create_checkout",
        {"store_id": HANDLER_ID, "items": [{"variant_id": gid, "quantity": 1}], "shipping_address": ADDRESS},
    )
    assert not ok.is_error, ok.content
    (session,) = world.merchant.sessions.values()
    assert [li["item"]["id"] for li in session.lines] == [gid]  # reached the store unchanged
    for bad in ("var?x=1", "var#a", "var%2F", "var x", "var\\x"):
        r = await world.call(
            "create_checkout",
            {
                "store_id": HANDLER_ID,
                "items": [{"variant_id": bad, "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        assert r.is_error and sc(r)["reason"] == "INVALID_ARGUMENT", bad


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"phone_number": "0000000009"}, "phone_number"),
        ({"amount": 424242}, "amount"),
        ({"items": [{"variant_id": "var_taza", "quantity": 50}]}, "items.0.quantity"),
        ({"items": [{"variant_id": "var_taza", "quantity": "muchas"}]}, "items.0.quantity"),
    ],
)
async def test_invalid_arguments_get_the_error_shape(world: World, args: dict[str, Any], field: str) -> None:
    secret = world.code  # a valid-looking mandate code must never be echoed back
    base = {
        "store_id": HANDLER_ID,
        "items": [{"variant_id": "var_taza", "quantity": 1}],
        "shipping_address": ADDRESS,
        "email": f"{secret}@x.mx",
    }
    r = await world.call("create_checkout", base | args)
    out = sc(r)
    assert r.is_error and out["reason"] == "INVALID_ARGUMENT"
    assert field in out["message"]
    text = str(r.content) + str(out)
    assert "pydantic" not in text and secret not in text
    for v in ("0000000009", "424242", "muchas"):
        assert v not in text
