import socket
import threading
import time
from collections.abc import Iterator

import httpx
import pytest
import uvicorn
from mcp_smoke import smoke

from ar2p_mcp.server import INSTRUCTIONS, create_app
from ar2p_mcp.tools import D_STATUS


@pytest.fixture(scope="module")
def server_url() -> Iterator[str]:
    """The real ASGI app on uvicorn with Host allowlist 127.0.0.1, as Lambda Web Adapter runs it."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app("127.0.0.1"), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "uvicorn failed to start within 10 s"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
    server.should_exit = True
    thread.join(5)


async def test_official_client_lists_and_calls_tool_and_wrong_host_gets_421(server_url: str) -> None:
    await smoke(server_url)  # asserts both protocol eras and the 421


def test_get_is_405_not_a_hanging_sse_stream(server_url: str) -> None:
    # Without the guard a handshake-era GET opens an SSE stream that never ends (would pin a Lambda for 29 s).
    r = httpx.get(server_url, headers={"Accept": "text/event-stream"}, timeout=5)
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"
    # a person opening the URL in a browser learns what it is (MCP clients only read the status)
    assert r.headers["content-type"].startswith("text/plain") and "servidor MCP" in r.text


def test_get_on_other_paths_is_untouched(server_url: str) -> None:
    assert httpx.get(server_url.removesuffix("/mcp") + "/nope", timeout=5).status_code == 404


def test_wrong_host_is_421_even_with_platform_host_as_suffix(server_url: str) -> None:
    r = httpx.post(
        server_url,
        headers={"Host": "127.0.0.1.evil.example", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        timeout=5,
    )
    assert r.status_code == 421


def test_tool_description_says_when_not_to_use_it() -> None:
    assert "Do not use" in D_STATUS


def test_instructions_name_the_p0_flow() -> None:
    for tool in ("search_products", "create_checkout", "pay_with_codi", "get_checkout_status"):
        assert tool in INSTRUCTIONS


def test_any_origin_header_is_403(server_url: str) -> None:
    # allowed_origins is empty, so any client sending Origin (browsers) is refused. See Q-MCP-ORIGIN.
    r = httpx.post(
        server_url,
        headers={"Origin": "https://mcp-host.example", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        timeout=5,
    )
    assert r.status_code == 403


def test_extra_host_is_accepted_but_not_a_lookalike() -> None:
    # The custom domain reaches the same API; DNS-rebinding protection still refuses other hosts.
    from starlette.testclient import TestClient

    hdrs = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    with TestClient(create_app("api.example", extra_hosts=("app.example",))) as c:
        assert c.post("http://app.example/mcp", headers=hdrs, json=body).status_code == 200
        assert c.post("http://app.example:443/mcp", headers=hdrs, json=body).status_code == 200
        assert c.post("http://app.example.evil/mcp", headers=hdrs, json=body).status_code == 421
