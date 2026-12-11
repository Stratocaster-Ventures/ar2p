"""Every shared vector in spec/test-vectors/mandate_eval.json (docs/features/protocol.md §3.7) must pass.

A missing or empty vectors file is a collection error (a failure), never a skip.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from ar2p.mandate import Decision, LedgerEntry, Mandate, PurchaseRequest, evaluate

VECTORS = Path(__file__).resolve().parents[4] / "spec" / "test-vectors" / "mandate_eval.json"
_vectors: list[dict[str, Any]] = json.loads(VECTORS.read_text())
assert len(_vectors) >= 20, "OPEN_PROTOCOL §3.7 requires at least 20 vectors"


@pytest.mark.parametrize("v", _vectors, ids=[v["name"] for v in _vectors])
def test_vector(v: dict[str, Any]) -> None:
    decision: Decision = evaluate(
        Mandate.model_validate(v["mandate"]),
        [LedgerEntry.model_validate(e) for e in v["ledger"]],
        PurchaseRequest.model_validate(v["request"]),
        datetime.fromisoformat(v["now"]),
    )
    expect = v["expect"]
    assert (decision.allow, decision.reason.value) == (expect["decision"] == "ALLOW", expect["reason"])
