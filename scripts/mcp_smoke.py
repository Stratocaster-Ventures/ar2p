"""Smoke-test a running AR2P MCP server with the official `mcp` client over Streamable HTTP.

    PLATFORM_HOST=127.0.0.1 uv run uvicorn ar2p_mcp.server:app --port 8765 &
    uv run python scripts/mcp_smoke.py http://127.0.0.1:8765/mcp

Against a deployed URL (Jose, after `cdk deploy`): AR2P_SMOKE_ALLOW_REMOTE=1 ... https://<api>/mcp

Exits non-zero on any failure. Runs both protocol eras: the 2026-07-28 stateless one ("auto") and the
initialize handshake ("legacy") that older clients still use.
"""

import asyncio
import os
import sys
from urllib.parse import urlsplit

import httpx2
from mcp import Client


async def smoke(url: str, *, check_host: bool = True) -> None:
    for mode in ("auto", "legacy"):
        async with Client(url, mode=mode) as client:
            tools = await client.list_tools()
            names = [t.name for t in tools.tools]
            print(f"[{mode}] tools: {names}")
            assert names == ["get_checkout_status"], names
            result = await client.call_tool("get_checkout_status", {"checkout_id": "co_smoke_1"})
            print(f"[{mode}] get_checkout_status -> isError={result.is_error} {result.structured_content}")
            assert not result.is_error
            assert result.structured_content == {"status": "awaiting_bank_approval", "seconds_left": 120}

    if not check_host:  # API Gateway itself rejects an unknown Host before our app sees it
        return
    # A Host outside the allowlist (DNS rebinding, or a misconfigured PLATFORM_HOST) must be refused.
    async with httpx2.AsyncClient() as http:
        r = await http.post(
            url,
            headers={"Host": "evil.example", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    print(f"wrong Host -> {r.status_code} {r.text!r}")
    assert r.status_code == 421, r.status_code


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/mcp"
    local = urlsplit(target).hostname in {"127.0.0.1", "localhost", "::1"}
    if not local and os.environ.get("AR2P_SMOKE_ALLOW_REMOTE") != "1":
        sys.exit(f"refusing non-local URL {target}; set AR2P_SMOKE_ALLOW_REMOTE=1 to smoke a deployed server")
    asyncio.run(smoke(target, check_host=local))
    print("OK")
