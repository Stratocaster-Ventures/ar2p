"""Repo contract against memory and DynamoDB Local: same semantics, and the MCP server reads what we write.

DynamoDB Local: `DYNAMODB_ENDPOINT` (default http://localhost:8000). Unreachable: skip locally, FAIL when `CI` is set.
"""

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from local_tables import create_all, local_client

from ar2p.mandate import generate_code, verify_code
from ar2p_mandate_web.dynamo_repo import DynamoApprovals, DynamoMandates
from ar2p_mandate_web.repo import Approval, AStatus, Kind, MemoryApprovals, MemoryMandates, Status, WebMandate
from ar2p_mcp.dynamo import DynamoMandates as McpMandates
from ar2p_mcp.dynamo import DynamoStoreRequests
from ar2p_mcp.stores import MemoryStoreRequests, StoreRequest, StoreRequestStatus

NOW = datetime(2026, 12, 6, 18, tzinfo=UTC)
ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000")


@pytest.fixture(scope="module")
def tables() -> dict[str, Any]:
    client = local_client(ENDPOINT)
    try:
        client.list_tables()
    except Exception:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"DynamoDB Local not reachable at {ENDPOINT}")
    return {"client": client, **create_all(client, f"feat-mandate-web-{uuid.uuid4().hex[:6]}-")}


@pytest.fixture(params=["memory", "dynamo"])
def repos(request: pytest.FixtureRequest) -> dict[str, Any]:
    if request.param == "memory":
        return {
            "mandates": MemoryMandates(),
            "approvals": MemoryApprovals(),
            "requests": MemoryStoreRequests(),
        }
    t = request.getfixturevalue("tables")
    c = t["client"]
    return {
        "mandates": DynamoMandates(c, t["MANDATES_TABLE"]),
        "approvals": DynamoApprovals(c, t["APPROVALS_TABLE"]),
        "requests": DynamoStoreRequests(c, t["STORE_REQUESTS_TABLE"]),
        "mcp": McpMandates(c, t["MANDATES_TABLE"]),
    }


def _mandate(mid: str) -> WebMandate:
    return WebMandate(
        mandate_id=mid,
        status=Status.PENDING_VERIFICATION,
        rules={"id": mid, "expires_at": "2027-01-01T00:00:00-06:00", "status": "pending_verification"},
        phone_enc=b"\x00\x01blob",
        phone_masked="00******01",
        owner_hash="h",
        created_at=NOW,
    )


def test_mandate_create_save_and_mcp_view(repos: dict[str, Any]) -> None:
    m = repos["mandates"]
    mid = "mdt_" + uuid.uuid4().hex
    assert m.create(_mandate(mid)) and not m.create(_mandate(mid))
    cur = m.get(mid)
    assert cur == _mandate(mid)
    code = generate_code()
    saved = m.save(
        cur.model_copy(
            update={
                "status": Status.ACTIVE,
                "code_prefix": code.prefix,
                "code_hash": code.hash,
                "jws": "a.b.c",
            }
        )
    )
    assert saved is not None and saved.version == 2 and m.get(mid) == saved
    assert m.save(cur) is None  # stale version loses
    readers = [m] + ([repos["mcp"]] if "mcp" in repos else [])
    for r in readers:
        recs = [x for x in r.by_prefix(code.prefix) if x.mandate_id == mid]
        assert len(recs) == 1 and recs[0].status == "ACTIVE" and recs[0].version == 2
        assert (
            verify_code(code.code.get_secret_value(), recs[0].code_hash)
            and recs[0].phone_enc == b"\x00\x01blob"
        )


def test_mandate_saves_race_one_winner(repos: dict[str, Any]) -> None:
    m = repos["mandates"]
    mid = "mdt_" + uuid.uuid4().hex
    m.create(_mandate(mid))
    cur = m.get(mid)
    wins: list[Any] = []
    threads = [threading.Thread(target=lambda: wins.append(m.save(cur))) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len([w for w in wins if w is not None]) == 1


def test_approvals_claim_once_and_numref_counter(repos: dict[str, Any]) -> None:
    a = repos["approvals"]
    ap = Approval(
        approval_id="apr_" + uuid.uuid4().hex,
        kind=Kind.VERIFY,
        mandate_id="mdt_x",
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
    )
    assert a.create(ap) and not a.create(ap)
    sent = a.save(a.get(ap.approval_id).model_copy(update={"status": AStatus.SENT, "txn_id": "T1"}))
    assert sent is not None and a.get(ap.approval_id) == sent and a.save(ap) is None
    refs = [int(a.next_num_ref()) for _ in range(3)]
    assert refs == [refs[0], refs[0] + 1, refs[0] + 2] and all(1 <= r <= 9_999_999 for r in refs)


def test_store_request_transition_is_conditional(repos: dict[str, Any]) -> None:
    rq = repos["requests"]
    req = rq.create(
        StoreRequest(
            request_id="r" + uuid.uuid4().hex,
            mandate_id="mdt_y",
            store_id="s",
            store_name="S",
            created_at=NOW,
            expires_at=NOW + timedelta(hours=24),
        ),
        NOW,
    )
    sent = rq.transition(req, StoreRequestStatus.PUSH_SENT, 1)
    assert sent is not None and rq.get(req.request_id) == sent
    assert rq.transition(req, StoreRequestStatus.PUSH_SENT, 1) is None  # stale (status, count)
    assert rq.transition(sent, StoreRequestStatus.APPROVED, 1) is not None
    assert rq.get(req.request_id).status is StoreRequestStatus.APPROVED
    assert rq.active("mdt_y", "s", NOW) is None  # a new request may be created now
