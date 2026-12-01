"""Shared test world (test helpers live here; fixtures in conftest.py).

The real MCP server (official client, in memory) + the fake UCP merchant over a sync transport + in-memory
stores + a local signing key. No network, no Pey, no AWS."""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fake_ucp_merchant import HANDLER_ID, FakeMerchant, MemoryPusher
from mcp import Client
from mcp.types import CallToolResult
from starlette.testclient import TestClient

from ar2p.mandate import generate_code, phone_binding
from ar2p.ucp import UcpClient
from ar2p_mcp.deps import Deps
from ar2p_mcp.server import build_server
from ar2p_mcp.stores import LocalPhoneCipher, MandateRecord, MerchantRecord

EXAMPLE = Path(__file__).resolve().parents[3] / "spec" / "mandate" / "examples" / "mandate.json"
NOW = datetime.fromisoformat("2026-12-06T18:00:00-06:00")
PHONE = "0000000000"
HOST = "platform.test"


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@dataclass
class World:
    deps: Deps
    merchant: FakeMerchant
    pusher: MemoryPusher
    clock: Clock
    code: str
    mandate_id: str
    server: Any
    transport: httpx.BaseTransport

    async def call(self, tool: str, args: dict[str, Any]) -> CallToolResult:
        # A client per call: pytest-asyncio runs fixture setup and teardown in different tasks, which anyio's
        # cancel scopes (inside the client) don't allow.
        async with Client(self.server) as c:
            return await c.call_tool(tool, args)

    async def cart(self, variant: str = "var_taza", qty: int = 1, store: str = HANDLER_ID) -> str:
        r = await self.call(
            "create_checkout",
            {
                "store_id": store,
                "items": [{"variant_id": variant, "quantity": qty}],
                "shipping_address": ADDRESS,
            },
        )
        assert not r.is_error, r.content
        assert r.structured_content is not None
        return str(r.structured_content["checkout_id"])

    def add_store(self, store_id: str, name: str) -> None:
        self.deps.merchants.put(
            MerchantRecord(
                id=store_id,
                name=name,
                ucp_endpoint="http://fake.test",
                profile_url="http://fake.test/.well-known/ucp",
                verified=True,
            )
        )


ADDRESS = {
    "first_name": "Ana",
    "last_name": "Pérez García",
    "address1": "Av. Siempre Viva 742",
    "city": "Zapopan",
    "province": "Jalisco",
    "zip": "45100",
}


def make_mandate(
    deps: Deps,
    *,
    phone: str = PHONE,
    allow: tuple[str, ...] = (HANDLER_ID,),
    status: str = "ACTIVE",
    **limits: Any,
) -> tuple[str, str]:
    doc = json.loads(EXAMPLE.read_text())
    new = generate_code()
    mid = f"mdt_{new.prefix}{os.urandom(6).hex()}"
    doc["id"] = mid
    doc["payer"]["phone_binding"] = phone_binding(mid, phone)
    doc["merchants"]["allow"] = [{"id": a, "name": a, "profile": "https://fake.invalid"} for a in allow]
    doc["limits"] |= limits
    deps.mandates.put(
        MandateRecord(
            mandate_id=mid,
            code_prefix=new.prefix,
            code_hash=new.hash,
            phone_enc=LocalPhoneCipher().encrypt(mid, phone),
            status=status,
            rules=doc,
        )
    )
    return new.code.get_secret_value(), mid


def build_world(wrap: Callable[[httpx.BaseTransport], httpx.BaseTransport] | None = None) -> Iterator[World]:
    clock = Clock()
    deps = Deps.memory(HOST, clock=clock)
    pusher = MemoryPusher()
    merchant = FakeMerchant(pusher, lambda: [deps.signer.public_jwk()], clock=clock)
    tc = TestClient(merchant.app(), base_url="http://fake.test")

    def forward(req: httpx.Request) -> httpx.Response:
        r = tc.request(req.method, str(req.url), content=req.content, headers=dict(req.headers))
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)

    transport: httpx.BaseTransport = httpx.MockTransport(forward)
    if wrap is not None:
        transport = wrap(transport)
    deps.ucp_factory = lambda s: UcpClient(
        s.ucp_endpoint, agent_profile_url=deps.profile_url, transport=transport
    )
    w = World(deps, merchant, pusher, clock, "", "", build_server(deps), transport)
    w.add_store(HANDLER_ID, "Tienda Fake")
    w.code, w.mandate_id = make_mandate(deps)
    yield w
