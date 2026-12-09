"""Smoke-test a running AR2P MCP server with the official `mcp` client over Streamable HTTP.

    PLATFORM_HOST=127.0.0.1 uv run uvicorn ar2p_mcp.server:app --port 8765 &
    uv run python scripts/mcp_smoke.py http://127.0.0.1:8765/mcp

Against a deployed URL (the operator, after `cdk deploy`): AR2P_SMOKE_ALLOW_REMOTE=1 ... https://<api>/mcp

Exits non-zero on any failure. Runs both protocol eras: the 2026-07-28 stateless one ("auto") and the
initialize handshake ("legacy") that older clients still use.
"""

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from mcp import Client


async def smoke(url: str, *, check_host: bool = True) -> None:
    for mode in ("auto", "legacy"):
        async with Client(url, mode=mode) as client:
            tools = await client.list_tools()
            names = sorted(t.name for t in tools.tools)
            print(f"[{mode}] tools: {names}")
            assert set(names) == P0, names
            stores = await client.call_tool("list_stores", {})
            print(f"[{mode}] list_stores -> isError={stores.is_error}")
            assert not stores.is_error and "stores" in (stores.structured_content or {})
            # Read-only probe that needs no data: an unknown checkout is a tool error, never "paid".
            result = await client.call_tool("get_checkout_status", {"checkout_id": "co_smoke_1"})
            print(f"[{mode}] get_checkout_status -> isError={result.is_error} {result.structured_content}")
            assert result.is_error and (result.structured_content or {}).get("reason") == "CHECKOUT_UNKNOWN"

    profile = await asyncio.to_thread(_get_json, url.rsplit("/mcp", 1)[0] + "/.well-known/ucp")
    kty = [k.get("kty") for k in profile["keys"]]
    print(f"platform profile -> version={profile['ucp']['version']} keys={kty}")
    assert kty == ["EC"] and "d" not in profile["keys"][0]

    if not check_host:  # API Gateway itself rejects an unknown Host before our app sees it
        return
    # A Host outside the allowlist (DNS rebinding, or a misconfigured PLATFORM_HOST) must be refused.
    status, body = await asyncio.to_thread(_post_with_host, url, "evil.example")
    print(f"wrong Host -> {status} {body!r}")
    assert status == 421, status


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


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 (URL is checked in main)
        return json.loads(r.read())


def _post_with_host(url: str, host: str) -> tuple[int, str]:
    """Stdlib POST with a forged Host header (urllib sends the caller's Host as is)."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    headers = {
        "Host": host,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310 (URL is checked in main)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/mcp"
    local = urlsplit(target).hostname in {"127.0.0.1", "localhost", "::1"}
    if not local and os.environ.get("AR2P_SMOKE_ALLOW_REMOTE") != "1":
        sys.exit(f"refusing non-local URL {target}; set AR2P_SMOKE_ALLOW_REMOTE=1 to smoke a deployed server")
    asyncio.run(smoke(target, check_host=local))
    print("OK")
