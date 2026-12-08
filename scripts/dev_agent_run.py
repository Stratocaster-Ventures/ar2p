"""Drive a DEPLOYED stage end to end like an agent, while it points at the Pey simulator (ADR 009).

Creates a mandate through the real mandate pages (phone 0000000001: the simulator "approves" it), reveals its code
(kept in memory, never printed), then runs the MCP tools against a real registered store: list_stores →
search_products → create_checkout → pay_with_codi (twice: one push) → get_checkout_status until paid, plus an
over-cap refusal. Each paid run creates a real order in the store, so use a dev store only.

    AR2P_DEV_RUN=1 uv run --all-packages python scripts/dev_agent_run.py \\
        --platform https://<platform host> --store-id <codi_push handler id> --query prueba --over-cap-query snowboard

Refuses to run unless AR2P_DEV_RUN=1 and the platform's `/m/pey-mode` reports `double` (the simulator), checked
before anything is created: on a live stage the mandate form would send a real push.
"""

# ruff: noqa: E501 - an operator script with wide report lines
import argparse
import asyncio
import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from mcp import Client

PHONE = "0000000001"  # the simulator's "pays after N s" placeholder; never a real number
ADDRESS = {
    "first_name": "Ana",
    "last_name": "Prueba",
    "address1": "Calle Falsa 123",
    "city": "Zapopan",
    "province": "Jalisco",
    "zip": "45100",
}
RESULTS: list[tuple[str, bool, str]] = []


class Browser:
    """httpx with a hand-kept cookie jar, like a browser on the mandate pages."""

    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base, timeout=30, follow_redirects=True)
        self.jar: dict[str, str] = {}

    def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        cookie = "; ".join(f"{k}={v}" for k, v in self.jar.items())
        r = self.http.request(method, url, headers={"cookie": cookie}, **kw)
        for c in r.headers.get_list("set-cookie"):
            k, v = c.split(";")[0].split("=", 1)
            self.jar[k] = v
        return r

    def get(self, url: str) -> httpx.Response:
        return self._send("GET", url)

    def post(self, url: str, data: dict[str, Any], form_from: str) -> httpx.Response:
        html = self.get(form_from).text
        hidden = dict(re.findall(r'name="(csrf|nonce)" value="([^"]+)"', html))
        return self._send("POST", url, data={**hidden, **data})


def make_mandate(platform: str, store_id: str, per_purchase: int) -> str:
    b = Browser(platform)
    form = {
        "phone": PHONE,
        "per_purchase": str(per_purchase),
        "stores": [store_id],
        "expires_on": (datetime.now(UTC) + timedelta(days=7)).date().isoformat(),
        "consent": "yes",
    }
    r = b.post("/m/new", form, "/m/new")
    wait = r.url.path
    if "/a/" not in wait:
        raise SystemExit(
            f"mandate form did not start a verification (landed on {wait}, HTTP {r.status_code})"
        )
    mid = wait.split("/")[2]
    t0 = time.monotonic()
    while True:
        st = b.get(wait + "/status").json()
        if st["done"]:
            break
        if time.monotonic() - t0 > 40:
            raise SystemExit("verification push not paid within 40 s: is the stage pointed at the simulator?")
        time.sleep(1)
    if st["status"] != "PAID":
        raise SystemExit(f"verification ended {st['status']}")
    page = b.post(f"/m/{mid}/code", {}, f"/m/{mid}")
    found = re.search(r"MDT-[0-9A-Z]{4}-[0-9A-Z]{4}", page.text)
    if not found:
        raise SystemExit("no code on the reveal page")
    RESULTS.append(
        ("mandate created and verified", True, f"simulator paid the $0.01 in {time.monotonic() - t0:.0f}s")
    )
    return found.group(0)


async def agent(mcp_url: str, code: str, store_id: str, query: str, over_cap_query: str) -> None:
    async def call(tool: str, args: dict[str, Any]) -> Any:
        async with Client(mcp_url) as c:
            return await c.call_tool(tool, args)

    async def step(name: str, fn: Any) -> Any:
        try:
            out = await fn()
            RESULTS.append((name, True, out[0]))
            return out[1]
        except Exception as e:  # a report, not a library: record and go on
            RESULTS.append((name, False, f"{type(e).__name__}: {e}"[:300]))
            return None

    async def stores() -> tuple[str, None]:
        r = await call("list_stores", {"mandate_code": code})
        allowed = {s["id"]: s["allowed"] for s in r.structured_content["stores"]}
        assert allowed.get(store_id) is True, allowed
        return f"{len(allowed)} store(s); {store_id} allowed", None

    async def find(q: str) -> tuple[str, str]:
        r = await call("search_products", {"store_id": store_id, "query": q})
        assert not r.is_error, r.content
        prods = r.structured_content["products"]
        assert prods, f"no products for {q!r}"
        p = prods[0]
        return f"{len(prods)} result(s); first: {p['title']} {p['price']['display']}", p["variant_id"]

    async def buy(variant: str) -> tuple[str, None]:
        r = await call(
            "create_checkout",
            {
                "store_id": store_id,
                "items": [{"variant_id": variant, "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        assert not r.is_error, r.content
        cid = r.structured_content["checkout_id"]
        total = r.structured_content["total"]
        p = await call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
        assert not p.is_error and p.structured_content["status"] == "awaiting_bank_approval", p.content
        again = await call("pay_with_codi", {"checkout_id": cid, "mandate_code": code})
        assert again.structured_content["status"] == "awaiting_bank_approval", again.content
        t0 = time.monotonic()
        while True:
            st = await call("get_checkout_status", {"checkout_id": cid})
            s = st.structured_content["status"]
            if s == "paid":
                break
            assert s == "awaiting_bank_approval", st.content
            assert time.monotonic() - t0 < 60, "not paid within 60 s"
            await asyncio.sleep(2)
        order = (st.structured_content.get("order") or {}).get("name")
        took = time.monotonic() - t0
        return (
            f"total {total.get('display', total)}; retry → same request; paid in {took:.0f}s; order {order}",
            None,
        )

    async def over_cap(variant: str) -> tuple[str, None]:
        r = await call(
            "create_checkout",
            {
                "store_id": store_id,
                "items": [{"variant_id": variant, "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        assert not r.is_error, r.content
        p = await call(
            "pay_with_codi", {"checkout_id": r.structured_content["checkout_id"], "mandate_code": code}
        )
        assert p.is_error and p.structured_content["reason"] == "OVER_PER_PURCHASE", p.content
        return "refused OVER_PER_PURCHASE before any push", None

    await step("list_stores", stores)
    variant = await step(f"search_products {query!r}", lambda: find(query))
    if variant:
        await step("create_checkout → pay_with_codi x2 → paid", lambda: buy(variant))
    big = await step(f"search_products {over_cap_query!r}", lambda: find(over_cap_query))
    if big:
        await step("over the per-purchase cap", lambda: over_cap(big))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--platform", required=True, help="https://<platform host>")
    ap.add_argument("--store-id", required=True)
    ap.add_argument("--query", default="prueba")
    ap.add_argument("--over-cap-query", default="snowboard")
    ap.add_argument(
        "--per-purchase", type=int, default=100, help="cap in MXN; the over-cap product must cost more"
    )
    a = ap.parse_args(argv)
    if os.environ.get("AR2P_DEV_RUN") != "1":
        raise SystemExit("set AR2P_DEV_RUN=1: this creates real orders in the store behind --store-id")
    mode = httpx.get(f"{a.platform}/m/pey-mode", timeout=15)
    if mode.status_code != 200 or mode.json().get("pey") != "double":
        raise SystemExit(
            f"{a.platform} is not on the Pey simulator ({mode.status_code} {mode.text[:80]}); refusing"
        )
    code = make_mandate(a.platform, a.store_id, a.per_purchase)
    asyncio.run(agent(f"{a.platform}/mcp", code, a.store_id, a.query, a.over_cap_query))
    print("\n| Step | Result | Evidence |\n|---|---|---|")
    for name, ok, ev in RESULTS:
        print(f"| {name} | {'PASS' if ok else 'FAIL'} | {ev} |")
    return 0 if all(ok for _, ok, _ in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
