import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ar2p.mandate import (
    LedgerEntry,
    Mandate,
    Period,
    PurchaseRequest,
    Reason,
    SpendState,
    evaluate,
    period_keys,
)

EXAMPLE = Path(__file__).resolve().parents[4] / "spec" / "mandate" / "examples" / "mandate.json"
NOW = datetime.fromisoformat("2026-12-06T18:00:00-06:00")


def mandate(**changes: Any) -> Mandate:
    doc = json.loads(EXAMPLE.read_text()) | changes
    return Mandate.model_validate(doc)


def req(**changes: Any) -> PurchaseRequest:
    base = {"merchant": "codi_push_tienda_demo", "handler": "dev.ar2p.codi_push", "amount": 64900}
    base["currency"] = "MXN"
    return PurchaseRequest.model_validate(base | changes)


def test_request_cannot_carry_a_phone() -> None:
    # The payer is whoever the mandate is bound to; an injected phone must be rejected, not silently dropped.
    with pytest.raises(ValidationError):
        req(phone="0000000001")
    with pytest.raises(ValidationError):
        req(payer={"phone": "0000000001"})


@pytest.mark.parametrize("bad", [0, -1, True, "649.00", 649.0])
def test_request_amount_must_be_positive_int_centavos(bad: object) -> None:
    with pytest.raises(ValidationError):
        req(amount=bad)


def test_no_mandate_is_not_found() -> None:
    assert evaluate(None, [], req(), NOW).reason is Reason.MANDATE_NOT_FOUND


def test_naive_now_rejected() -> None:
    with pytest.raises(ValueError, match="aware"):
        evaluate(mandate(), [], req(), datetime(2026, 12, 6, 18))  # noqa: DTZ001


def test_allow_reports_remaining_before_purchase() -> None:
    ledger = [LedgerEntry(ts=NOW - timedelta(hours=2), amount=40000, state=SpendState.CONFIRMED)]
    d = evaluate(mandate(), ledger, req(), NOW)
    assert d.allow
    assert d.remaining == {Period.DAY: 110000, Period.WEEK: None, Period.MONTH: 260000}


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        # 23:59 local on Sunday Dec 6 is 05:59Z Monday Dec 7: local day, ISO week and month must win.
        ("2026-12-07T05:59:00Z", ("day#2026-12-06", "week#2026-W49", "month#2026-12")),
        ("2026-12-07T06:00:00Z", ("day#2026-12-07", "week#2026-W50", "month#2026-12")),
        ("2027-01-01T05:59:59Z", ("day#2026-12-31", "week#2026-W53", "month#2026-12")),
        ("2027-01-01T06:00:00Z", ("day#2027-01-01", "week#2026-W53", "month#2027-01")),
    ],
)
def test_period_keys_mexico_city(ts: str, expected: tuple[str, str, str]) -> None:
    keys = period_keys(datetime.fromisoformat(ts), "America/Mexico_City")
    assert (keys[Period.DAY], keys[Period.WEEK], keys[Period.MONTH]) == expected


def test_period_keys_reject_naive() -> None:
    with pytest.raises(ValueError, match="aware"):
        period_keys(datetime(2026, 12, 6), "America/Mexico_City")  # noqa: DTZ001


def test_rate_limit_window_is_exclusive_at_ten_minutes() -> None:
    at = [NOW - timedelta(minutes=10), NOW - timedelta(minutes=5), NOW - timedelta(minutes=1)]
    ledger = [LedgerEntry(ts=t, amount=100, state=SpendState.RELEASED) for t in at]
    assert evaluate(mandate(), ledger, req(), NOW).allow
    ledger[0] = LedgerEntry(ts=NOW - timedelta(minutes=9, seconds=59), amount=100, state=SpendState.RELEASED)
    assert evaluate(mandate(), ledger, req(), NOW).reason is Reason.RATE_LIMITED


def test_utc_now_evaluates_in_mandate_zone() -> None:
    # 2026-12-07T01:00Z is still Dec 6 in Mexico City, so a Dec 6 morning spend counts toward the day cap.
    ledger = [LedgerEntry(ts=NOW - timedelta(hours=8), amount=100000, state=SpendState.CONFIRMED)]
    now_utc = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)
    assert evaluate(mandate(), ledger, req(), now_utc).reason is Reason.OVER_PER_DAY
