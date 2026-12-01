"""Contract: what we send and what the fake merchant answers both validate against the vendored UCP
2026-08-25 schemas and our published schemas (spec/). Keeps the client, and the fake it is tested against,
on-contract."""

import importlib.util
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ar2p.jws import b64url_decode
from tests.mcp_world import World, build_world

_spec = importlib.util.spec_from_file_location(
    "spec_schemas", Path(__file__).resolve().parents[3] / "spec" / "tests" / "test_schemas.py"
)
assert _spec and _spec.loader
schemas: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(schemas)

UCP = schemas.UCP
CHECKOUT = schemas.CODI_EXT
INSTRUMENT = schemas.HANDLER + "payment_instrument"
CLAIMS = "https://ar2p.dev/mandate/purchase_authorization.json"
ACTION = "https://ar2p.dev/handlers/codi_push/actions/await_bank_approval.json"


class Recorder(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.log: list[tuple[str, str, Any, httpx.Response]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        res = self.inner.handle_request(request)
        res.read()
        body = json.loads(request.content) if request.content else None
        self.log.append((request.method, request.url.path, body, res))
        assert request.headers["ucp-agent"] == 'profile="https://platform.test/.well-known/ucp"'
        assert request.headers["request-id"]
        if request.method != "GET" and request.url.path != "/catalog/search":
            assert request.headers["idempotency-key"]
        return res


@pytest.fixture
def rec_world() -> Iterator[World]:
    yield from build_world(Recorder)


async def test_requests_and_responses_follow_the_schemas(rec_world: World) -> None:
    w = rec_world
    await w.call("search_products", {"store_id": "codi_push_tienda_fake", "query": "taza"})
    cid = await w.cart()
    await w.call("pay_with_codi", {"checkout_id": cid, "mandate_code": w.code})
    w.pusher.pay("txn_1")
    await w.call("get_checkout_status", {"checkout_id": cid})
    log = w.transport.log  # type: ignore[attr-defined]

    seen = set()
    for _method, path, body, res in log:
        data = res.json()
        if path == "/catalog/search":
            schemas.check(UCP + "shopping/catalog_search.json#/$defs/search_request", body)
            schemas.check(UCP + "shopping/catalog_search.json#/$defs/search_response", data)
        elif path == "/checkout-sessions":
            dest = body["fulfillment"]["methods"][0]["destinations"][0]
            schemas.check(UCP + "shopping/types/shipping_destination.json", dest)
            for li in body["line_items"]:
                schemas.check(UCP + "shopping/types/item.json#/properties/id", li["item"]["id"])
        elif path.endswith("/complete"):
            (inst,) = body["payment"]["instruments"]
            schemas.check(INSTRUMENT, inst)
            claims = json.loads(
                b64url_decode(body["dev.ar2p.spending_mandate"]["authorization"].split(".")[1])
            )
            schemas.check(CLAIMS, claims)
            assert claims["amount"] == 64900 and claims["checkout"]["id"] == cid
            assert claims["exp"] - claims["iat"] <= 600
            (act,) = data["actions"]["dev.ar2p.codi_approval.await_bank_approval"]
            schemas.check(ACTION, act["config"])
        if path.startswith("/checkout-sessions"):
            schemas.check(CHECKOUT, data)
            seen.add(data["status"])
    assert {"ready_for_complete", "complete_in_progress", "completed"} <= seen
