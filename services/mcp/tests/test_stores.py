"""Store contract, run against the in-memory stores and DynamoDB Local (same semantics).

DynamoDB Local: `DYNAMODB_ENDPOINT` (default http://localhost:8000). Unreachable: skip locally, FAIL when
`CI` is set.
"""

import os
import threading
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from local_tables import create_all, local_client

from ar2p_mcp.dynamo import (
    DynamoCheckouts,
    DynamoLimiter,
    DynamoMandates,
    DynamoMerchants,
    DynamoStoreRequests,
)
from ar2p_mcp.stores import (
    CheckoutRecord,
    MandateRecord,
    MemoryCheckouts,
    MemoryLimiter,
    MemoryMandates,
    MemoryMerchants,
    MemoryStoreRequests,
    MerchantRecord,
    PayState,
    StoreRequest,
    StoreRequestStatus,
)

NOW = datetime.fromisoformat("2026-12-06T18:00:00-06:00")
ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000")


def _ddb() -> Any:
    client = local_client(ENDPOINT)
    try:
        client.list_tables()
    except Exception:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"DynamoDB Local not reachable at {ENDPOINT}")
    return client


@pytest.fixture(scope="module")
def tables() -> dict[str, Any]:
    client = _ddb()
    names = create_all(client, f"feat-mcp-p0-tools-{uuid.uuid4().hex[:6]}-")
    return {"client": client, **names}


@pytest.fixture(params=["memory", "dynamo"])
def stores(request: pytest.FixtureRequest) -> Iterator[dict[str, Any]]:
    if request.param == "memory":
        yield {
            "merchants": MemoryMerchants(),
            "mandates": MemoryMandates(),
            "checkouts": MemoryCheckouts(),
            "requests": MemoryStoreRequests(),
            "limiter": MemoryLimiter(),
        }
        return
    t = request.getfixturevalue("tables")
    c = t["client"]
    yield {
        "merchants": DynamoMerchants(c, t["MERCHANTS_TABLE"]),
        "mandates": DynamoMandates(c, t["MANDATES_TABLE"]),
        "checkouts": DynamoCheckouts(c, t["CHECKOUTS_TABLE"]),
        "requests": DynamoStoreRequests(c, t["STORE_REQUESTS_TABLE"]),
        "limiter": DynamoLimiter(c, t["RATE_LIMITS_TABLE"]),
    }


def test_merchants_and_mandates_roundtrip(stores: dict[str, Any]) -> None:
    mid = f"codi_push_{uuid.uuid4().hex[:8]}"
    rec = MerchantRecord(
        id=mid, name="Zeta", ucp_endpoint="https://z/ucp", profile_url="https://z/p", verified=True
    )
    stores["merchants"].put(rec)
    assert stores["merchants"].get(mid) == rec and rec in stores["merchants"].list()
    prefix = uuid.uuid4().hex[:4].upper()
    m = MandateRecord(
        mandate_id=f"mdt_{uuid.uuid4().hex}",
        code_prefix=prefix,
        code_hash="h",
        phone_enc=b"\x00\x01",
        status="ACTIVE",
        rules={"id": "x"},
    )
    stores["mandates"].put(m)
    assert stores["mandates"].by_prefix(prefix) == [m]


def test_checkout_save_is_version_conditional(stores: dict[str, Any]) -> None:
    co = stores["checkouts"]
    rec = CheckoutRecord(
        checkout_id=f"chk_{uuid.uuid4().hex}",
        store_id="s",
        currency="MXN",
        quoted_total=1,
        created_at=NOW,
        updated_at=NOW,
    )
    assert co.create(rec) and not co.create(rec)  # runs twice -> one record
    a = co.save(rec.model_copy(update={"state": PayState.PAYING}))
    assert a is not None and a.version == 1
    assert co.save(rec.model_copy(update={"state": PayState.PAYING})) is None  # stale version loses
    assert co.get(rec.checkout_id) == a
    mid = f"mdt_{uuid.uuid4().hex}"
    claimed = co.save(a.model_copy(update={"mandate_id": mid}))
    assert claimed is not None and co.live_for_mandate(mid) == [claimed]
    a = co.save(claimed.model_copy(update={"state": PayState.PAYING}))
    assert a is not None

    # Racing claims: exactly one wins.
    wins: list[Any] = []
    barrier = threading.Barrier(6)

    def claim() -> None:
        barrier.wait()
        wins.append(co.save(a.model_copy(update={"state": PayState.AWAITING})))

    threads = [threading.Thread(target=claim) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(w is not None for w in wins) == 1


def _req(mid: str, store: str, now: datetime = NOW) -> StoreRequest:
    return StoreRequest(
        request_id=uuid.uuid4().hex,
        mandate_id=mid,
        store_id=store,
        store_name="S",
        created_at=now,
        expires_at=now + timedelta(hours=24),
    )


def test_store_request_is_one_per_mandate_and_store(stores: dict[str, Any]) -> None:
    rq = stores["requests"]
    mid = f"mdt_{uuid.uuid4().hex}"
    first = rq.create(_req(mid, "s1"), NOW)
    assert rq.create(_req(mid, "s1"), NOW) == first  # runs twice -> one request
    assert rq.active(mid, "s1", NOW) == first
    assert rq.active(mid, "s1", NOW + timedelta(hours=25)) is None  # 24 h TTL
    later = rq.create(_req(mid, "s1", NOW + timedelta(hours=25)), NOW + timedelta(hours=25))
    assert later.request_id != first.request_id
    other = rq.create(_req(mid, "s2"), NOW)
    assert {r.request_id for r in rq.for_mandate(mid)} == {
        first.request_id,
        later.request_id,
        other.request_id,
    }

    # Concurrent creates for a new (mandate, store) agree on one request.
    mid2 = f"mdt_{uuid.uuid4().hex}"
    out: list[StoreRequest] = []
    barrier = threading.Barrier(5)

    def make() -> None:
        barrier.wait()
        out.append(rq.create(_req(mid2, "s1"), NOW))

    threads = [threading.Thread(target=make) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len({r.request_id for r in out}) == 1

    if isinstance(rq, DynamoStoreRequests):  # the pointer expires with the request it points to
        ptr = rq._get({"requestId": {"S": f"active#{mid}#s1"}})
        req_item = rq._get({"requestId": {"S": later.request_id}})
        assert ptr is not None and req_item is not None and ptr["ttl"] == req_item["ttl"]


def test_terminal_request_lets_a_new_one_through(stores: dict[str, Any]) -> None:
    rq = stores["requests"]
    mid = f"mdt_{uuid.uuid4().hex}"
    first = rq.create(_req(mid, "s1"), NOW)
    if isinstance(rq, DynamoStoreRequests):  # the mandate web's status write
        rq._db.update_item(
            TableName=rq._t,
            Key={"requestId": {"S": first.request_id}},
            UpdateExpression="SET #s = :d",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":d": {"S": "DECLINED"}},
        )
    else:
        rq.set_status(first.request_id, StoreRequestStatus.DECLINED)
    assert rq.create(_req(mid, "s1"), NOW).request_id != first.request_id


def test_limiter_fixed_window(stores: dict[str, Any]) -> None:
    lim = stores["limiter"]
    key = f"k#{uuid.uuid4().hex}"
    ttl = timedelta(minutes=15)
    assert [lim.hit(key, 3, ttl, NOW) for _ in range(4)] == [True, True, True, False]
    assert lim.count(key, NOW) == 3
    later = NOW + timedelta(minutes=16)
    assert lim.count(key, later) == 0
    assert lim.hit(key, 3, ttl, later)  # a stale window resets even before TTL deletion
    assert lim.count(key, later) == 1
