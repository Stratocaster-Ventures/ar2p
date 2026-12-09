"""One purchase driven like an agent, with the official `mcp` client: the same tool sequence the server
`instructions` describe (docs/features/mcp-server.md §3), with the "ask the user" steps replaced by prompts.

    uv run --all-packages python examples/scripted_purchase.py http://127.0.0.1:8765/mcp STORE_ID "sudadera"

Reads the mandate code from AR2P_MANDATE_CODE (never pass it on the command line; it is a secret).
Refuses a non-local URL unless AR2P_EXAMPLE_ALLOW_REMOTE=1: on a live deployment pay_with_codi sends a real
CoDi request to the phone bound to the mandate.
"""

import asyncio
import os
import sys
from typing import Any
from urllib.parse import urlsplit

from mcp import Client

ADDRESS = {  # placeholder shipping address
    "first_name": "Ana",
    "last_name": "Prueba",
    "address1": "Calle Falsa 123",
    "city": "Zapopan",
    "province": "Jalisco",
    "zip": "45100",
    "country": "MX",
}


async def main(url: str, store_id: str, query: str, code: str) -> None:
    async with Client(url) as c:

        async def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            r = await c.call_tool(tool, args)
            out = dict(r.structured_content or {})
            if r.is_error:
                sys.exit(f"{tool} -> {out.get('reason')}: {out.get('message')}")
            return out

        found = await call("search_products", {"store_id": store_id, "query": query, "limit": 1})
        if not found["products"]:
            sys.exit(f"no products for {query!r}")
        p = found["products"][0]
        cart = await call(
            "create_checkout",
            {
                "store_id": store_id,
                "items": [{"variant_id": p["variant_id"], "quantity": 1}],
                "shipping_address": ADDRESS,
            },
        )
        print(f"{p['title']}: total {cart['total']} {cart['currency']} (centavos)")
        if input("Pay with CoDi? [y/N] ").strip().lower() != "y":  # the user, not the agent, says pay
            return
        paid = await call("pay_with_codi", {"checkout_id": cart["checkout_id"], "mandate_code": code})
        print(paid.get("message") or paid["status"])
        while (s := await call("get_checkout_status", {"checkout_id": cart["checkout_id"]}))[
            "status"
        ] not in {
            "paid",
            "expired",
            "failed",
            "canceled",
        }:
            await asyncio.sleep(5)
        print(s["status"], s.get("order") or "")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    url, store, q = sys.argv[1:]
    local = urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
    if not local and os.environ.get("AR2P_EXAMPLE_ALLOW_REMOTE") != "1":
        sys.exit(f"refusing non-local URL {url}; set AR2P_EXAMPLE_ALLOW_REMOTE=1 for a deployed server")
    mandate = os.environ.get("AR2P_MANDATE_CODE") or sys.exit("set AR2P_MANDATE_CODE (MDT-XXXX)")
    asyncio.run(main(url, store, q, mandate))
