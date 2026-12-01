"""Drives the simulator over real HTTP on a free port, with a local receiver catching its signed webhooks."""

import base64
import json
import queue
import secrets
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest

from ar2p.webhooks import (
    InMemoryDedupeStore,
    PnPaymentReceived,
    QrPaymentReceived,
    process_once,
    verify_and_parse,
)
from pey_sim.server import Config, mask_phone, serve

PAY_AFTER = 0.2
AUTH = {"Authorization": "Bearer test-key-not-real"}


@dataclass
class Delivery:
    body: bytes
    headers: dict[str, str]


@dataclass
class Env:
    client: httpx.Client
    inbox: "queue.Queue[Delivery]"
    secret: str

    def push(self, suffix: str, **extra: Any) -> httpx.Response:
        body = {"amount": 150.10, "phoneNumber": "000000" + suffix, "numRef": "1042", **extra}
        return self.client.post("/codi/pn", json=body)

    def next_delivery(self, timeout: float = 3) -> Delivery:
        return self.inbox.get(timeout=timeout)


def _start(server: ThreadingHTTPServer) -> str:
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def env() -> Iterator[Env]:
    inbox: queue.Queue[Delivery] = queue.Queue()

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            inbox.put(Delivery(body, dict(self.headers.items())))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    receiver = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
    sim = serve(
        Config(webhook_url=_start(receiver), webhook_secret=secret, pay_after=PAY_AFTER, slow_seconds=1.0),
        port=0,
    )
    with httpx.Client(base_url=_start(sim), headers=AUTH, timeout=5) as client:
        yield Env(client, inbox, secret)
    sim.shutdown()
    receiver.shutdown()


def _wait_paid(env: Env, txn_id: str, timeout: float = 3) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        txn: dict[str, Any] = env.client.get(f"/transaction/{txn_id}").json()
        if txn["status"] == "PAID":
            return txn
        time.sleep(0.05)
    raise AssertionError("transaction never paid")


# ---- basics ---------------------------------------------------------------------------------------------


def test_healthz_needs_no_auth_and_is_labelled(env: Env) -> None:
    r = httpx.get(f"{env.client.base_url}/healthz")
    assert r.status_code == 200
    assert r.headers["X-Pey-Simulator"] == "true"


@pytest.mark.parametrize("auth", [None, "Basic abc", "Bearer"])
def test_bearer_token_required(env: Env, auth: str | None) -> None:
    headers = {"Authorization": auth} if auth else {}
    r = httpx.post(f"{env.client.base_url}/codi/pn", json={}, headers=headers)
    assert r.status_code == 401
    assert r.headers["X-Pey-Simulator"] == "true"


@pytest.mark.parametrize(
    ("body", "status", "error_type"),
    [
        ({"phoneNumber": "0000000001"}, 400, "INCOMPLETE_PARAMETERS"),
        ({"amount": 1}, 400, "INCOMPLETE_PARAMETERS"),
        ({"amount": 0, "phoneNumber": "0000000001"}, 400, "INVALID_AMOUNT"),
        ({"amount": 1_000_000.01, "phoneNumber": "0000000001"}, 400, "INVALID_AMOUNT"),
        ({"amount": "10", "phoneNumber": "0000000001"}, 400, "INVALID_AMOUNT"),
        ({"amount": 1, "phoneNumber": "000000001"}, 400, "INVALID_PARAMETER"),
        ({"amount": 1, "phoneNumber": "0000000001", "expiration": 359}, 400, "INVALID_PARAMETER"),
        ({"amount": 1, "phoneNumber": "0000000001", "numRef": "12345678"}, 400, "INVALID_PARAMETER"),
        (
            {"amount": 1, "phoneNumber": "0000000001", "metadata": {"a": {"nested": 1}}},
            400,
            "INVALID_PARAMETER",
        ),
        ({"amount": 1, "phoneNumber": "0000000001", "metadata": {"k" * 41: "v"}}, 400, "INVALID_PARAMETER"),
    ],
)
def test_push_request_validation(env: Env, body: dict[str, Any], status: int, error_type: str) -> None:
    r = env.client.post("/codi/pn", json=body)
    assert r.status_code == status
    error = r.json()["error"]
    assert error["type"] == error_type
    assert error["requestId"]


def test_unknown_transaction_is_404(env: Env) -> None:
    r = env.client.get("/transaction/01NOTATRANSACTION000000000")
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "NOT_FOUND"


def test_mask_phone() -> None:
    assert mask_phone("0000000078") == "00******78"


# ---- knobs ----------------------------------------------------------------------------------------------


def test_0001_pays_after_delay_and_sends_signed_webhook_ar2p_verifies(env: Env) -> None:
    r = env.push("0001", metadata={"chargeId": "01CHARGE", "count": 3, "flag": False})
    assert r.status_code == 200
    created = r.json()
    assert len(created["codiId"]) == 20 and created["codiId"].isdigit()
    assert env.client.get(f"/transaction/{created['transactionId']}").json()["status"] == "PENDING"

    delivery = env.next_delivery()
    verified = verify_and_parse(env.secret, delivery.body, delivery.headers)
    assert isinstance(verified.event, PnPaymentReceived)
    assert verified.event.transactionId == created["transactionId"]
    assert verified.event.amount == Decimal("150.10")
    assert verified.event.metadata.externalMetadata == {"chargeId": "01CHARGE", "count": "3", "flag": "false"}

    txn = _wait_paid(env, created["transactionId"])
    assert txn["payableType"] == "API_CODI_PN"
    assert txn["datePaid"] >= txn["dateCreated"]


def test_0002_never_pays(env: Env) -> None:
    txn_id = env.push("0002").json()["transactionId"]
    with pytest.raises(queue.Empty):
        env.next_delivery(timeout=PAY_AFTER * 4)
    assert env.client.get(f"/transaction/{txn_id}").json()["status"] == "PENDING"


def test_0003_qr_is_paid_twice_with_two_transactions(env: Env) -> None:
    r = env.client.post("/codi/qr", json={"amount": 99.5, "numRef": "10003", "expiration": 600})
    assert r.status_code == 201
    qr = r.json()
    assert qr["qrImage"] is None and qr["id"] in qr["qrString"]
    events = [
        verify_and_parse(env.secret, d.body, d.headers).event
        for d in (env.next_delivery(), env.next_delivery())
    ]
    assert all(isinstance(e, QrPaymentReceived) and e.codiQrId == qr["id"] for e in events)
    assert len({e.transactionId for e in events if e}) == 2


@pytest.mark.parametrize(
    ("suffix", "status", "error_type"),
    [("0004", 429, "CALL_LIMIT_REACHED"), ("0005", 503, "SERVICE_UNAVAILABLE")],
)
def test_error_knobs(env: Env, suffix: str, status: int, error_type: str) -> None:
    r = env.push(suffix)
    assert r.status_code == status
    assert r.json()["error"]["type"] == error_type
    assert env.client.get("/transaction/api-key").json()["items"] == []  # nothing was created


def test_0006_first_call_times_out_but_the_transaction_exists(env: Env) -> None:
    with pytest.raises(httpx.ReadTimeout):
        env.client.post("/codi/pn", json={"amount": 1, "phoneNumber": "0000000006"}, timeout=0.3)
    # The lookup-before-retry rule finds it; a blind retry would create a second charge.
    items = env.client.get("/transaction/api-key").json()["items"]
    assert len(items) == 1
    assert env.push("0006").status_code == 200  # second call answers at once
    assert len(env.client.get("/transaction/api-key").json()["items"]) == 2


def test_0007_webhook_arrives_before_create_response_and_three_times(env: Env) -> None:
    created = env.push("0007").json()
    deliveries = [env.next_delivery() for _ in range(3)]
    assert {d.headers["webhook-id"] for d in deliveries} == {deliveries[0].headers["webhook-id"]}
    store, effects = InMemoryDedupeStore(), []
    for d in deliveries:
        verified = verify_and_parse(env.secret, d.body, d.headers)
        assert verified.event is not None and verified.event.transactionId == created["transactionId"]
        process_once(store, verified.webhook_id, lambda: effects.append(1))
    assert effects == [1]


def test_0008_pays_without_webhook(env: Env) -> None:
    txn_id = env.push("0008").json()["transactionId"]
    assert _wait_paid(env, txn_id)["status"] == "PAID"
    with pytest.raises(queue.Empty):
        env.next_delivery(timeout=PAY_AFTER)


def test_api_key_listing_pages_newest_first(env: Env) -> None:
    ids = [env.push("0002", numRef=str(i)).json()["transactionId"] for i in range(1, 83)]
    page1 = env.client.get("/transaction/api-key").json()
    assert len(page1["items"]) == 80 and page1["items"][0]["id"] == ids[-1]
    page2 = env.client.get("/transaction/api-key", params={"nextToken": page1["nextToken"]}).json()
    assert [t["id"] for t in page2["items"]] == ids[1::-1] and page2["nextToken"] is None
    assert env.client.get("/transaction/api-key", params={"nextToken": "zz"}).status_code == 400


def test_webhook_payload_has_only_documented_fields(env: Env) -> None:
    env.push("0001")
    payload = json.loads(env.next_delivery().body)
    assert set(payload) == {
        "amount",
        "apiKeyId",
        "concept",
        "datePaid",
        "metadata",
        "numRef",
        "transactionId",
        "type",
    }
    assert set(payload["metadata"]) == {
        "clabe",
        "bankCode",
        "accountType",
        "description",
        "trackingKey",
        "externalMetadata",
    }


# ---- contract: responses match spec/pey-openapi.json ----------------------------------------------------

SPEC = json.loads((Path(__file__).parents[3] / "spec" / "pey-openapi.json").read_text())


def _schema(path: str, method: str, status: int) -> dict[str, Any]:
    schema: dict[str, Any] = SPEC["paths"][path][method]["responses"][str(status)]["content"][
        "application/json"
    ]["schema"]
    return schema


def test_responses_match_openapi_schemas(env: Env) -> None:
    created = env.push("0008", metadata={"chargeId": "01CHARGE"})
    jsonschema.validate(created.json(), _schema("/codi/pn", "post", 200))
    txn_id = created.json()["transactionId"]
    jsonschema.validate(_wait_paid(env, txn_id), _schema("/transaction/{id}", "get", 200))
    jsonschema.validate(
        env.client.get("/transaction/api-key").json(), _schema("/transaction/api-key", "get", 200)
    )
    qr = env.client.post("/codi/qr", json={"amount": 10, "numRef": "2", "generateImage": True})
    jsonschema.validate(qr.json(), _schema("/codi/qr", "post", 201))
    jsonschema.validate(env.push("0004").json(), _schema("/codi/pn", "post", 429))
    jsonschema.validate(env.push("0005").json(), _schema("/codi/pn", "post", 503))
    missing = env.client.get("/transaction/01NOTATRANSACTION000000000").json()
    jsonschema.validate(missing, _schema("/transaction/{id}", "get", 404))


def test_config_repr_hides_webhook_secret() -> None:
    secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
    assert "whsec_" not in repr(Config(webhook_secret=secret))
    assert "whsec_" not in repr(Config())
