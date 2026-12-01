"""Spend reservation store: state machine, idempotency, the cap invariant, and the two-checkout race.

DynamoDB tests run against DynamoDB Local on localhost:8000 (`make up`) with dummy credentials, in a throwaway
table named after the branch. Unreachable: skip locally, FAIL when `CI` is set. Never reaches real AWS.
"""

import contextlib
import json
import os
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ar2p.mandate import (
    DynamoSpendStore,
    InMemorySpendStore,
    Mandate,
    Period,
    Reason,
    SpendConflictError,
    SpendNotFoundError,
    SpendState,
    SpendStateError,
    SpendStore,
    period_keys,
)

EXAMPLE = Path(__file__).resolve().parents[4] / "spec" / "mandate" / "examples" / "mandate.json"
NOW = datetime.fromisoformat("2026-12-06T18:00:00-06:00")
LATER = NOW + timedelta(minutes=12)
DDB_ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000")
TABLE_PREFIX = "feat-mandate-engine"


def mandate(**limits: int | None) -> Mandate:
    doc = json.loads(EXAMPLE.read_text())
    doc["id"] = f"mdt_{uuid.uuid4().hex}"  # tables are shared across tests; ids keep them apart
    doc["limits"] |= limits
    return Mandate.model_validate(doc)


# --- DynamoDB Local fixture -----------------------------------------------------------------------------


def _local_client() -> Any:
    boto3 = pytest.importorskip("boto3")
    from botocore.config import Config

    if "amazonaws.com" in DDB_ENDPOINT or not DDB_ENDPOINT.startswith("http://localhost"):
        raise RuntimeError(f"refusing to run spend tests against {DDB_ENDPOINT}; DynamoDB Local only")
    return boto3.client(
        "dynamodb",
        endpoint_url=DDB_ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id="localnotreal",  # DynamoDB Local 2.x wants [A-Za-z0-9] only
        aws_secret_access_key="localnotreal",
        config=Config(connect_timeout=1, read_timeout=5, retries={"max_attempts": 1}),
    )


@pytest.fixture(scope="module")
def ddb_table() -> Iterator[tuple[Any, str]]:
    from botocore.exceptions import BotoCoreError

    client = _local_client()
    try:
        client.list_tables(Limit=1)
    except BotoCoreError:
        if os.environ.get("CI"):
            pytest.fail(f"DynamoDB Local must run in CI (service at {DDB_ENDPOINT})")
        pytest.skip(f"DynamoDB Local not reachable at {DDB_ENDPOINT} (run `make up`)")
    name = f"{TABLE_PREFIX}-spends-{uuid.uuid4().hex[:8]}"
    client.create_table(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "mandateId", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "mandateId", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
    )
    yield client, name
    client.delete_table(TableName=name)


StoreFactory = Callable[[], SpendStore]


@pytest.fixture(params=["memory", "dynamodb"])
def make_store(request: pytest.FixtureRequest) -> StoreFactory:
    if request.param == "memory":
        return InMemorySpendStore
    client, table = request.getfixturevalue("ddb_table")
    return lambda: DynamoSpendStore(client, table)


# --- behavior, both stores --------------------------------------------------------------------------------


def test_reserve_confirm_release_lifecycle(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate()
    assert s.reserve(m, "c1", "codi_push_tienda_demo", 64900, NOW, LATER).allow
    assert s.reserve(m, "c2", "codi_push_tienda_demo", 40000, NOW, LATER).allow
    s.confirm(m.id, "c1")
    s.release(m.id, "c2")
    states = sorted((e.amount, e.state) for e in s.entries(m.id))
    assert states == [(40000, SpendState.RELEASED), (64900, SpendState.CONFIRMED)]
    # The released 40000 went back: 64900 + 85100 = 150000 = the day cap exactly.
    assert s.reserve(m, "c3", "codi_push_tienda_demo", 85100, NOW, LATER).allow
    assert s.reserve(m, "c4", "codi_push_tienda_demo", 1, NOW, LATER).reason is Reason.OVER_PER_DAY


def test_reserve_twice_counts_once(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate()
    for _ in range(2):
        assert s.reserve(m, "c1", "codi_push_tienda_demo", 100000, NOW, LATER).allow
    assert [e.amount for e in s.entries(m.id)] == [100000]
    assert s.reserve(m, "c2", "codi_push_tienda_demo", 50000, NOW, LATER).allow  # 150000: day cap not doubled


def test_reserve_retry_with_other_amount_or_merchant_is_refused(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate()
    s.reserve(m, "c1", "codi_push_tienda_demo", 1000, NOW, LATER)
    with pytest.raises(SpendConflictError):
        s.reserve(m, "c1", "codi_push_tienda_demo", 99999, NOW, LATER)
    with pytest.raises(SpendConflictError):
        s.reserve(m, "c1", "codi_push_otra_tienda", 1000, NOW, LATER)
    assert [e.amount for e in s.entries(m.id)] == [1000]


def test_confirm_and_release_are_idempotent_and_guarded(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate()
    s.reserve(m, "a", "codi_push_tienda_demo", 1000, NOW, LATER)
    s.reserve(m, "b", "codi_push_tienda_demo", 1000, NOW, LATER)
    s.confirm(m.id, "a")
    s.confirm(m.id, "a")
    s.release(m.id, "b")
    s.release(m.id, "b")
    with pytest.raises(SpendStateError):
        s.release(m.id, "a")  # money moved; giving it back to the cap would be a lie
    with pytest.raises(SpendStateError):
        s.confirm(m.id, "b")
    with pytest.raises(SpendStateError):
        s.reserve(m, "b", "codi_push_tienda_demo", 1000, NOW, LATER)
    with pytest.raises(SpendNotFoundError):
        s.confirm(m.id, "nope")
    with pytest.raises(SpendNotFoundError):
        s.release(m.id, "nope")


def test_week_and_month_caps(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate(per_day=None, per_week=120000, per_month=200000)
    mon = datetime.fromisoformat("2026-11-30T10:00:00-06:00")  # Monday: same ISO week as NOW, other month
    assert s.reserve(m, "a", "x", 100000, mon, LATER).allow
    assert s.reserve(m, "b", "x", 30000, NOW, LATER).reason is Reason.OVER_PER_WEEK
    next_mon = datetime.fromisoformat("2026-12-07T00:00:00-06:00")
    assert s.reserve(m, "c", "x", 100000, next_mon, LATER).allow
    assert s.reserve(m, "d", "x", 100001, next_mon + timedelta(days=7), LATER).reason is Reason.OVER_PER_MONTH


def test_reserve_rejects_bad_amounts(make_store: StoreFactory) -> None:
    s, m = make_store(), mandate()
    for bad in (0, -5, True):
        with pytest.raises(ValueError, match="centavos"):
            s.reserve(m, "c", "x", bad, NOW, LATER)


# --- the race: two checkouts at once can't both pass a period cap -----------------------------------------


@pytest.mark.parametrize("attempt", range(5))
def test_parallel_reservations_exactly_one_wins(make_store: StoreFactory, attempt: int) -> None:
    s, m = make_store(), mandate()  # day cap 150000
    barrier = threading.Barrier(2)
    results: dict[str, Reason] = {}

    def checkout(spend_id: str) -> None:
        barrier.wait()
        results[spend_id] = s.reserve(m, spend_id, "codi_push_tienda_demo", 90000, NOW, LATER).reason

    threads = [threading.Thread(target=checkout, args=(f"c{i}-{attempt}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == sorted([Reason.ALLOW, Reason.OVER_PER_DAY])
    assert sum(e.amount for e in s.entries(m.id) if e.state is not SpendState.RELEASED) == 90000


# --- property: RESERVED + CONFIRMED never exceeds a cap, and reserve allows exactly when it fits -----------

_op = st.one_of(
    st.tuples(st.just("reserve"), st.integers(1, 120000), st.integers(0, 60 * 24 * 40)),
    st.tuples(st.just("confirm"), st.integers(0, 30), st.just(0)),
    st.tuples(st.just("release"), st.integers(0, 30), st.just(0)),
)
_START = datetime.fromisoformat("2026-11-28T00:00:00-06:00")


def _check_ops(store: SpendStore, ops: list[tuple[str, int, int]]) -> None:
    m = mandate(per_purchase=150000, per_day=150000, per_week=250000, per_month=400000)
    caps = {Period.DAY: 150000, Period.WEEK: 250000, Period.MONTH: 400000}
    ids: list[str] = []

    def used(at: datetime) -> dict[Period, int]:
        keys = period_keys(at, m.timezone)
        out = dict.fromkeys(Period, 0)
        for e in store.entries(m.id):
            if e.state is not SpendState.RELEASED:
                ek = period_keys(e.ts, m.timezone)
                for p in Period:
                    out[p] += e.amount if ek[p] == keys[p] else 0
        return out

    for n, (op, arg, minutes) in enumerate(ops):
        if op == "reserve":
            at = _START + timedelta(minutes=minutes)
            before = used(at)
            fits = all(before[p] + arg <= caps[p] for p in Period)
            d = store.reserve(m, f"s{n}", "x", arg, at, at + timedelta(minutes=12))
            assert d.allow == fits, (before, arg, d.reason)
            if d.allow:
                ids.append(f"s{n}")
        elif ids:
            spend = ids[arg % len(ids)]
            with contextlib.suppress(SpendStateError):  # illegal transitions refused; invariant must hold
                (store.confirm if op == "confirm" else store.release)(m.id, spend)
        for e in store.entries(m.id):
            totals = used(e.ts)
            assert all(totals[p] <= caps[p] for p in Period), totals


@given(st.lists(_op, max_size=40))
def test_cap_invariant_in_memory(ops: list[tuple[str, int, int]]) -> None:
    _check_ops(InMemorySpendStore(), ops)


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=st.lists(_op, max_size=15))
def test_cap_invariant_dynamodb(ddb_table: tuple[Any, str], ops: list[tuple[str, int, int]]) -> None:
    client, table = ddb_table
    _check_ops(DynamoSpendStore(client, table), ops)


# --- release() under DynamoDB errors (stubbed: DynamoDB Local can't be made to throttle) ---


class _Canceled(Exception):
    def __init__(self, codes: list[str]) -> None:
        self.response = {"CancellationReasons": [{"Code": c} for c in codes]}


class _StubClient:
    class exceptions:
        TransactionCanceledException = _Canceled
        ConditionalCheckFailedException = type("ConditionalCheckFailedException", (Exception,), {})

    def __init__(self, codes: list[str]) -> None:
        self.codes = codes
        self.transacts = 0

    def get_item(self, **_: Any) -> dict[str, Any]:
        item = {"state": {"S": "RESERVED"}, "amountCentavos": {"N": "1000"}}
        return {"Item": item | {"periods": {"L": [{"S": "day#x"}]}}}

    def transact_write_items(self, **_: Any) -> None:
        self.transacts += 1
        raise _Canceled(self.codes)


def test_release_raises_on_throttling_without_retrying() -> None:
    client = _StubClient(["ThrottlingError", "None"])
    with pytest.raises(RuntimeError, match="ThrottlingError"):
        DynamoSpendStore(client, "t", sleep=lambda _: None).release("mdt_x", "c1")
    assert client.transacts == 1


def test_release_retries_a_lost_race_a_bounded_number_of_times() -> None:
    client = _StubClient(["ConditionalCheckFailed", "None"])  # reads RESERVED, write keeps failing
    with pytest.raises(RuntimeError, match="kept racing"):
        DynamoSpendStore(client, "t", sleep=lambda _: None).release("mdt_x", "c1")
    assert client.transacts == 3
