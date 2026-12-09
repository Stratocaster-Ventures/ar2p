"""The simulator's Lambda adapter (ADR 010): HTTP events in, DynamoDB state, the delayed approval as an SQS
message (captured here), and the consumer that pays and posts the signed webhook.

DynamoDB Local: `DYNAMODB_ENDPOINT` (default http://localhost:8000). Unreachable: skip locally, FAIL in CI.
"""

import base64
import json
import os
import queue
import secrets
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from ar2p.webhooks import InMemoryDedupeStore, PnPaymentReceived, process_once, verify_and_parse
from pey_sim.aws import (
    DynamoStore,
    TenantUnavailable,
    check_secret,
    consume,
    http_response,
    tenant_sims,
)

ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000")


@pytest.fixture(scope="module")
def table() -> Any:
    import boto3

    if not ENDPOINT.startswith(("http://localhost", "http://127.0.0.1")):
        raise SystemExit(f"refusing {ENDPOINT}: DynamoDB Local only")
    ddb = boto3.resource(
        "dynamodb",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    try:
        ddb.meta.client.list_tables()
    except Exception:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"DynamoDB Local not reachable at {ENDPOINT}")
    t = ddb.create_table(
        TableName=f"pey-sim-{uuid.uuid4().hex[:8]}",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    t.wait_until_exists()
    return t


TOKEN = "sim-token-" + secrets.token_hex(8)  # generated per run, like the stage's secret


class FakeSqs:
    """Only `send_message`; the test plays SQS by handing the body back to `consume`."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_message(self, **kw: Any) -> None:
        self.sent.append(kw)


class World:
    def __init__(self, table: Any, hook_url: str, status: list[int], store_secret: str | None = None) -> None:
        self.secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
        self.status = status
        self.sqs = FakeSqs()
        stored = {"arn:platform": self.secret, "arn:store": store_secret or self.secret, "arn:token": TOKEN}
        self.env = {
            "PEY_SIM_PLATFORM_HOOK_URL": hook_url,
            "PEY_SIM_STORE_HOOK_URL": hook_url,
            "PEY_SIM_PLATFORM_SECRET_ARN": "arn:platform",
            "PEY_SIM_STORE_SECRET_ARN": "arn:store",
            "PEY_SIM_TOKEN_SECRET_ARN": "arn:token",
            "PEY_SIM_QUEUE_URL": "https://sqs.test/q",
        }
        self.sims = tenant_sims(self.env, stored.__getitem__, table, self.sqs)

    @property
    def scheduled(self) -> list[dict[str, Any]]:
        return self.sqs.sent

    def call(
        self, method: str, path: str, body: Any = None, query: str = "", token: str = TOKEN
    ) -> tuple[int, dict[str, Any]]:
        event = {
            "rawPath": path,
            "rawQueryString": query,
            "headers": {"authorization": f"Bearer {token}"},
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": {"http": {"method": method}},
        }
        out = http_response(self.sims, event)
        assert out["headers"]["x-pey-simulator"] == "true"
        return out["statusCode"], json.loads(out["body"])

    def push(self, tenant: str = "platform", suffix: str = "0001") -> str:
        body = {"amount": 0.01, "phoneNumber": "000000" + suffix}
        status, out = self.call("POST", f"/{tenant}/codi/pn", body)
        assert status == 200, out
        return str(out["transactionId"])

    def release(self) -> dict[str, Any]:
        """What SQS hands the consumer once the delay is up."""
        return {"Records": [{"messageId": "m1", "body": self.scheduled[-1]["MessageBody"]}]}


@pytest.fixture
def world(table: Any) -> Iterator[tuple[World, "queue.Queue[tuple[bytes, dict[str, str]]]"]]:
    inbox: queue.Queue[tuple[bytes, dict[str, str]]] = queue.Queue()
    status = [204]

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            inbox.put((self.rfile.read(int(self.headers["Content-Length"])), dict(self.headers.items())))
            self.send_response(status[0])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield World(table, f"http://127.0.0.1:{server.server_address[1]}/hook", status), inbox
    server.shutdown()


def test_push_is_pending_until_the_delayed_message_pays_it_and_posts_a_signed_webhook(world: Any) -> None:
    w, inbox = world
    txn_id = w.push()
    assert w.scheduled[-1]["DelaySeconds"] == 8  # the demo's "approves after ~8 s"
    assert w.call("GET", f"/platform/transaction/{txn_id}")[1]["status"] == "PENDING"

    consume(w.sims, w.release())

    body, headers = inbox.get(timeout=3)
    event = verify_and_parse(w.secret, body, headers).event
    assert isinstance(event, PnPaymentReceived) and event.transactionId == txn_id
    assert headers["x-pey-simulator"] == "true"
    txn = w.call("GET", f"/platform/transaction/{txn_id}")[1]
    assert txn["status"] == "PAID" and txn["amount"] == 0.01
    assert isinstance(txn["datePaid"], int) and txn["metadata"]["trackingKey"]


def test_delayed_approval_delivered_twice_pays_once_and_the_receiver_dedupes(world: Any) -> None:
    w, inbox = world
    txn_id = w.push()
    consume(w.sims, w.release())
    first = w.call("GET", f"/platform/transaction/{txn_id}")[1]
    consume(w.sims, w.release())  # SQS is at-least-once
    again = w.call("GET", f"/platform/transaction/{txn_id}")[1]
    assert again == first  # same datePaid and trackingKey

    deliveries = [inbox.get(timeout=3), inbox.get(timeout=3)]
    assert deliveries[0][1]["webhook-id"] == deliveries[1][1]["webhook-id"] == f"msg_{txn_id}"
    dedupe, handled = InMemoryDedupeStore(), []
    for body, headers in deliveries:
        verified = verify_and_parse(w.secret, body, headers)
        process_once(dedupe, verified.webhook_id, lambda: handled.append(1))
    assert len(handled) == 1


def test_a_webhook_that_does_not_land_raises_so_sqs_retries(world: Any) -> None:
    w, inbox = world
    w.status[0] = 502  # the receiver Lambda is cold or failing
    txn_id = w.push()
    with pytest.raises(RuntimeError, match="not delivered"):
        consume(w.sims, w.release())
    w.status[0] = 204
    consume(w.sims, w.release())  # the retry
    assert inbox.get(timeout=3)[1]["webhook-id"] == inbox.get(timeout=3)[1]["webhook-id"] == f"msg_{txn_id}"


def test_tenants_are_isolated_like_two_pey_keys(world: Any) -> None:
    w, _ = world
    txn_id = w.push("store")
    assert w.call("GET", f"/platform/transaction/{txn_id}")[0] == 404
    assert w.call("GET", f"/store/transaction/{txn_id}")[0] == 200
    listed = w.call("GET", "/store/transaction/api-key")[1]["items"]
    assert txn_id in [t["id"] for t in listed]
    assert txn_id not in [t["id"] for t in w.call("GET", "/platform/transaction/api-key")[1]["items"]]
    assert w.call("GET", "/nobody/transaction/api-key")[0] == 503


def test_never_paid_and_error_knobs_schedule_nothing(world: Any) -> None:
    w, _ = world
    w.push(suffix="0002")
    assert w.scheduled == []
    status, body = w.call("POST", "/platform/codi/pn", {"amount": 1, "phoneNumber": "0000000004"})
    assert status == 429 and body["error"]["type"] == "CALL_LIMIT_REACHED"
    assert w.scheduled == []


def test_slow_knob_stalls_only_the_first_request(world: Any, table: Any) -> None:
    store = DynamoStore(table, "platform")
    phone = "00000" + uuid.uuid4().hex[:5]
    assert store.first_request(phone) is True
    assert store.first_request(phone) is False
    assert DynamoStore(table, "store").first_request(phone) is True


def test_a_missing_bearer_is_refused(world: Any) -> None:
    w, _ = world
    event = {
        "rawPath": "/platform/codi/pn",
        "headers": {},
        "body": "{}",
        "requestContext": {"http": {"method": "POST"}},
    }
    assert http_response(w.sims, event)["statusCode"] == 401


@pytest.mark.parametrize("token", ["sim-key-not-real", "anything", TOKEN + "x"])
def test_only_the_stage_token_gets_in(world: Any, token: str) -> None:
    """The public fake key (it's in the repo) or any other bearer is refused: nobody else can make the
    double sign a webhook (ADR 010)."""
    w, _ = world
    body = {"amount": 1, "phoneNumber": "0000000001"}
    status, out = w.call("POST", "/platform/codi/pn", body, token=token)
    assert status == 401 and out["error"]["type"] == "UNAUTHORIZED"
    assert w.call("GET", "/platform/transaction/api-key", token=token)[0] == 401
    assert w.scheduled == []


def test_an_unseeded_store_secret_only_fails_the_store(table: Any, world: Any) -> None:
    hook_world, inbox = world
    w = World(
        table, hook_world.env["PEY_SIM_PLATFORM_HOOK_URL"], [204], store_secret="Random-CfnValue-32chars"
    )
    status, out = w.call("POST", "/store/codi/pn", {"amount": 1, "phoneNumber": "0000000001"})
    assert status == 503 and out["error"]["type"] == "SIMULATOR_NOT_CONFIGURED"
    assert "seed it" in out["error"]["message"] and "Random" not in out["error"]["message"]

    txn_id = w.push("platform")  # the platform demo still works end to end
    consume(w.sims, w.release())
    body, headers = inbox.get(timeout=3)
    assert verify_and_parse(w.secret, body, headers).event.transactionId == txn_id


def test_no_store_hook_url_means_no_store_tenant(table: Any, world: Any) -> None:
    w = world[0]
    env = {k: v for k, v in w.env.items() if k != "PEY_SIM_STORE_HOOK_URL"}
    sims = tenant_sims(env, {"arn:platform": w.secret, "arn:token": TOKEN}.__getitem__, table, FakeSqs())
    with pytest.raises(TenantUnavailable):
        sims("store")
    assert sims("platform") is sims("platform")


@pytest.mark.parametrize(
    "value", ["", "not-a-secret", "whsec_!!!", "whsec_" + base64.b64encode(b"short").decode()]
)
def test_an_unseeded_secret_fails_without_showing_it(value: str) -> None:
    with pytest.raises(TenantUnavailable, match="store webhook secret") as exc:
        check_secret(value, "store")
    assert not value or value not in str(exc.value)
