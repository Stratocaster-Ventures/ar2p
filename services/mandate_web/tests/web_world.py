"""Test world (imported by the test modules; a `conftest.py` here would shadow the library's): the real app (Starlette TestClient over https) + the real PeyClient against an in-process Pey
simulator (TEST DOUBLE, never Pey) + in-memory stores. Payments are settled by the test (`world.pay`), so no test
waits on a timer. Phones are placeholders: 0000000001 pays when told to, anything else is refused by the guard.
"""

import base64
import json
import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from ar2p.pey import PeyClient
from ar2p_mandate_web.app import WebDeps, build_app
from ar2p_mandate_web.deps import memory
from ar2p_mcp.stores import MemoryStoreRequests, MerchantRecord, StoreRequest
from pey_sim.server import Config, Simulator, make_handler

PHONE = "0000000001"
STORES = [
    MerchantRecord(
        id="codi_push_tienda_demo",
        name="Tienda Demo",
        ucp_endpoint="https://shop.example.com/ucp",
        profile_url="https://shop.example.com/.well-known/ucp",
        url="https://shop.example.com",
        verified=True,
    ),
    MerchantRecord(
        id="codi_push_tienda_dos",
        name="Tienda Dos",
        ucp_endpoint="https://dos.example.com/ucp",
        profile_url="https://dos.example.com/.well-known/ucp",
        url="https://dos.example.com",
        verified=True,
    ),
]


if os.environ.get(
    "PEY_API_KEY"
):  # no conftest here (its name would clash with the library's): guard on import
    raise RuntimeError("PEY_API_KEY is set; unset it before running tests")


class Clock:
    def __init__(self) -> None:
        self.offset = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, **kw: float) -> None:
        self.offset += timedelta(**kw)


@dataclass
class World:
    client: TestClient
    deps: WebDeps
    sim: Simulator
    clock: Clock
    secret: str
    requests: MemoryStoreRequests
    sent: list[dict[str, Any]] = field(default_factory=list)  # POST /codi/pn bodies, as they left the client

    @property
    def flows(self) -> Any:
        return self.deps.flows

    def pushes(self) -> list[dict[str, Any]]:
        return sorted(self.sim.transactions.values(), key=lambda t: t["seq"])

    def form(self, path: str) -> dict[str, str]:
        html = self.client.get(path).text
        return {k: v for k, v in re.findall(r'name="(csrf|nonce)" value="([^"]+)"', html)}

    def create(self, phone: str = PHONE, **over: Any) -> httpx.Response:
        data: dict[str, Any] = {
            **self.form("/m/new"),
            "phone": phone,
            "per_purchase": "1000",
            "per_day": "1500",
            "per_week": "",
            "per_month": "3000",
            "stores": ["codi_push_tienda_demo"],
            "expires_on": (self.clock() + timedelta(days=30)).date().isoformat(),
            "consent": "yes",
        }
        return self.client.post("/m/new", data={**data, **over}, follow_redirects=False)

    def pay(self, txn_id: str, webhook: bool = True) -> httpx.Response | None:
        """The payer approves in the bank app: the simulator marks it paid and (optionally) the signed
        webhook is delivered to our endpoint, exactly as the simulator would send it."""
        txn = self.sim.transactions[txn_id]
        self.sim._mark_paid(txn)
        if not webhook:
            return None
        return self.deliver(self.sim._event(txn, "codi.pn.payment_received"), "msg_" + txn_id)

    def deliver(self, event: dict[str, Any], webhook_id: str) -> httpx.Response:
        body = json.dumps(event, separators=(",", ":")).encode()
        return self.client.post(
            "/webhooks/pey/platform", content=body, headers=self.sim.sign(webhook_id, body)
        )

    def active(self, phone: str = PHONE) -> tuple[str, str]:
        """Create, pay the verification, reveal the code. Returns (mandate_id, code)."""
        r = self.create(phone)
        assert r.status_code == 303, r.text
        mid = r.headers["location"].split("/")[2]
        self.pay(self.pushes()[-1]["id"])
        page = self.client.post(f"/m/{mid}/code", data=self.form(f"/m/{mid}"))
        code = re.search(r"MDT-[0-9A-Z]{4}-[0-9A-Z]{4}", page.text)
        assert code, page.text
        return mid, code.group(0)

    def store_request(self, mid: str, store: str = "codi_push_tienda_dos", **over: Any) -> StoreRequest:
        now = self.clock()
        req = StoreRequest(
            request_id="req" + os.urandom(12).hex(),
            mandate_id=mid,
            store_id=store,
            store_name=self.flows.merchants.get(store).name,
            created_at=now,
            expires_at=now + timedelta(hours=24),
            **over,
        )
        return self.requests.create(req, now)


@pytest.fixture
def world() -> Iterator[World]:
    secret = "whsec_" + base64.b64encode(os.urandom(24)).decode()  # generated per test
    sim = Simulator(Config(webhook_url=None, webhook_secret=secret, pay_after=3600))
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sim))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    pey = PeyClient(
        SecretStr("test-key-not-real"),
        base_url=f"http://127.0.0.1:{server.server_address[1]}",
        stage="dev",
        allowed_phones={PHONE, "0000000007"},  # the CODI_TEST_PHONE guard, kept
        timeout=3,
    )
    clock = Clock()
    requests = MemoryStoreRequests()
    deps = memory("https://platform.test", pey, clock, store_requests=requests)
    for s in STORES:
        deps.flows.merchants.put(s)
    deps.webhook_secret = secret
    client = TestClient(build_app(deps), base_url="https://platform.test")
    w = World(client, deps, sim, clock, secret, requests)

    def record(req: httpx.Request) -> None:
        if req.method == "POST" and req.url.path == "/codi/pn":
            w.sent.append(json.loads(req.content))

    pey._http.event_hooks["request"].append(record)
    yield w
    server.shutdown()
    pey.close()


@pytest.fixture
def amount() -> Decimal:
    return Decimal("0.01")
