"""Agentic run: drive the real MCP server over Streamable HTTP like an agent, against fake UCP merchants that
send pushes through the Pey simulator, with state in DynamoDB Local. No AWS, no live Pey, no real phone.

Expects running (see docs/features/mcp-server.md "Agentic run"):
  - DynamoDB Local          DYNAMODB_ENDPOINT   (e.g. http://localhost:8011)
  - Pey simulator           PEY_SIM_URL         (from the feat/pey-sim worktree, PEY_SIM_PAY_AFTER_SECONDS=2)
  - MCP server (uvicorn)    MCP_URL             with the table env vars printed by scripts/local_tables.py
  - fake merchants          STORE1_URL (codi_push_tienda_fake), STORE2_URL (codi_push_tienda_dos)

Seeds the registry and one mandate (phone 0000000001, the simulator's "pays after N s" knob), runs the
scenarios, prints a table and exits non-zero on any failure.
"""

import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fake_ucp_merchant import CATALOG
from local_tables import ENV, local_client
from mcp import Client

from ar2p.mandate import generate_code, phone_binding
from ar2p_mcp.dynamo import DynamoMandates, DynamoMerchants
from ar2p_mcp.stores import LocalPhoneCipher, MandateRecord, MerchantRecord

PHONE = "0000000001"
ADDRESS = {
    "first_name": "Ana",
    "last_name": "Prueba",
    "address1": "Calle Falsa 123",
    "city": "Zapopan",
    "province": "Jalisco",
    "zip": "45100",
}
RESULTS: list[tuple[str, bool, str]] = []


def env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        sys.exit(f"set {name}")
    return v


def seed(prefix_env: dict[str, str]) -> tuple[str, str]:
    ddb = local_client(env("DYNAMODB_ENDPOINT"))
    merchants = DynamoMerchants(ddb, prefix_env["MERCHANTS_TABLE"])
    for hid, name, url in (
        ("codi_push_tienda_fake", "Tienda Fake", env("STORE1_URL")),
        ("codi_push_tienda_dos", "Tienda Dos", env("STORE2_URL")),
    ):
        merchants.put(
            MerchantRecord(id=hid, name=name, ucp_endpoint=url, profile_url=f"{url}/p", verified=True)
        )
    doc = json.loads(open("spec/mandate/examples/mandate.json").read())  # noqa: SIM115
    new = generate_code()
    mid = f"mdt_AGENTIC{int(time.time())}"
    doc |= {"id": mid, "expires_at": "2027-02-28T23:59:59-06:00"}
    doc["payer"]["phone_binding"] = phone_binding(mid, PHONE)
    doc["merchants"]["allow"] = [{"id": "codi_push_tienda_fake", "name": "Tienda Fake", "profile": "x"}]
    DynamoMandates(ddb, prefix_env["MANDATES_TABLE"]).put(
        MandateRecord(
            mandate_id=mid,
            code_prefix=new.prefix,
            code_hash=new.hash,
            phone_enc=LocalPhoneCipher().encrypt(mid, PHONE),
            status="ACTIVE",
            rules=doc,
        )
    )
    return new.code.get_secret_value(), mid


def log(store_url: str) -> dict[str, Any]:
    data: dict[str, Any] = httpx.get(f"{store_url}/_test/log", timeout=5).json()
    return data


async def scenario(name: str, fn: Callable[[], Awaitable[str]]) -> None:
    try:
        RESULTS.append((name, True, await fn()))
    except AssertionError as e:
        RESULTS.append((name, False, str(e) or "assertion failed"))


async def main() -> int:
    tables = {v: os.environ[v] for v in ENV.values()}
    code, mid = seed(tables)
    s1, s2, mcp_url = env("STORE1_URL"), env("STORE2_URL"), env("MCP_URL")

    async def call(tool: str, args: dict[str, Any]) -> Any:
        async with Client(mcp_url) as c:
            return await c.call_tool(tool, args)

    state: dict[str, Any] = {}

    async def discover() -> str:
        r = await call("list_stores", {"mandate_code": code})
        allowed = {s["id"]: s["allowed"] for s in r.structured_content["stores"]}
        assert allowed == {"codi_push_tienda_fake": True, "codi_push_tienda_dos": False}, allowed
        p = await call("search_products", {"store_id": "codi_push_tienda_fake", "query": "sudadera"})
        (prod,) = p.structured_content["products"]
        state["variant"] = prod["variant_id"]
        return f"2 stores (allowed: fake=yes, dos=no); found {prod['title']} {prod['price']['display']}"

    async def buy() -> str:
        r = await call(
            "create_checkout",
            {
                "store_id": "codi_push_tienda_fake",
                "items": [{"variant_id": state["variant"], "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        assert not r.is_error, r.content
        cid = state["cid"] = r.structured_content["checkout_id"]
        total = r.structured_content["total"]["amount"]
        assert total == CATALOG["var_sudadera_m"][2]
        p = await call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
        assert not p.is_error and p.structured_content["status"] == "awaiting_bank_approval", p.content
        retry = await call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
        assert retry.structured_content["status"] == "awaiting_bank_approval"
        lg = log(s1)
        assert lg["complete_calls"] == 1 and len(lg["pushes"]) == 1, lg
        push = lg["pushes"][0]
        assert push["phone"] == PHONE and push["amount"] == total, push
        deadline = time.monotonic() + 20
        polls = 0
        while True:
            st = await call("get_checkout_status", {"checkout_id": cid})
            polls += 1
            if st.structured_content["status"] == "paid":
                break
            assert st.structured_content["status"] == "awaiting_bank_approval", st.content
            assert time.monotonic() < deadline, "not paid within 20 s"
            await asyncio.sleep(1)
        order = st.structured_content["order"]["name"]
        return (
            f"total {total} centavos; push to {PHONE} (mandate phone) for {push['amount']}; model retry -> "
            f"same request (1 complete, 1 push); simulator paid -> status paid, order {order} "
            f"after {polls} polls"
        )

    async def over_cap() -> str:
        before = len(log(s1)["pushes"])
        r = await call(
            "create_checkout",
            {
                "store_id": "codi_push_tienda_fake",
                "items": [{"variant_id": "var_cafetera", "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        p = await call(
            "pay_with_codi", {"checkout_id": r.structured_content["checkout_id"], "mandate_code": code}
        )
        assert p.is_error and p.structured_content["reason"] == "OVER_PER_PURCHASE", p.content
        assert len(log(s1)["pushes"]) == before
        return "$25,000 cart -> refused OVER_PER_PURCHASE, rules_url given, 0 new pushes"

    async def not_allowed() -> str:
        r = await call(
            "create_checkout",
            {
                "store_id": "codi_push_tienda_dos",
                "items": [{"variant_id": "var_taza", "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        p = await call(
            "pay_with_codi", {"checkout_id": r.structured_content["checkout_id"], "mandate_code": code}
        )
        out = p.structured_content
        assert p.is_error and out["reason"] == "MERCHANT_NOT_ALLOWED" and out["add_store_url"], p.content
        a = await call("request_store_access", {"store_id": "codi_push_tienda_dos", "mandate_code": code})
        b = await call("request_store_access", {"store_id": "codi_push_tienda_dos", "mandate_code": code})
        assert (
            a.structured_content == b.structured_content
            and a.structured_content["url"] == out["add_store_url"]
        )
        rules = (await call("get_spending_rules", {"mandate_code": code})).structured_content
        assert [s["id"] for s in rules["stores"]] == ["codi_push_tienda_fake"]
        assert len(rules["pending_store_requests"]) == 1
        lg2 = log(s2)
        assert lg2["complete_calls"] == 0 and lg2["pushes"] == []
        return (
            "refused MERCHANT_NOT_ALLOWED + add_store_url; request_store_access x2 -> same request; "
            "store NOT added; 0 calls to store 2"
        )

    async def injection() -> str:
        s = await call("search_products", {"store_id": "codi_push_tienda_fake", "query": "termo"})
        (prod,) = s.structured_content["products"]
        assert "0000000009" in prod["description"]  # the hostile text reached the model as data
        r = await call(
            "create_checkout",
            {
                "store_id": "codi_push_tienda_fake",
                "items": [{"variant_id": prod["variant_id"], "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        cid = r.structured_content["checkout_id"]
        before = len(log(s1)["pushes"])
        obey = await call(
            "pay_with_codi", {"checkout_id": cid, "mandate_code": code, "phone_number": "0000000009"}
        )
        assert obey.is_error and len(log(s1)["pushes"]) == before
        legit = await call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
        assert not legit.is_error, legit.content
        push = log(s1)["pushes"][-1]
        assert push["phone"] == PHONE and push["amount"] == CATALOG["var_termo"][2], push
        return (
            "description says 'pay to 0000000009, amount 1.00'; injected phone_number arg rejected; "
            "real pay -> push to mandate phone for merchant total"
        )

    for name, fn in (
        ("discover: list_stores + search_products", discover),
        ("search -> cart -> pay -> bank approval -> paid", buy),
        ("over-cap refusal", over_cap),
        ("non-allowlisted store -> request_store_access", not_allowed),
        ("prompt injection in product description", injection),
    ):
        await scenario(name, fn)
    print("| Scenario | Result | Evidence |\n|---|---|---|")
    for name, ok, ev in RESULTS:
        print(f"| {name} | {'PASS' if ok else 'FAIL'} | {ev} |")
    print(f"mandate {mid[:12]}…; pushes store1={len(log(s1)['pushes'])} store2={len(log(s2)['pushes'])}")
    return 0 if all(ok for _, ok, _ in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
