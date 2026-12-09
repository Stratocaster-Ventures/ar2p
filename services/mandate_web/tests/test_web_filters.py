"""Money and dates as people in Mexico read them (Spanish month abbreviations, Mexico City time)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ar2p_mandate_web.web import fecha, mxn


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("1000", "$1,000.00 MXN"),
        ("0.01", "$0.01 MXN"),
        ("1500.5", "$1,500.50 MXN"),
        (Decimal("12"), "$12.00 MXN"),
    ],
)
def test_mxn(value: str | Decimal, shown: str) -> None:
    assert mxn(value) == shown


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("2027-01-07", "7 ene 2027"),  # a rules expiry day: no time
        (date(2026, 12, 31), "31 dic 2026"),
        (datetime(2027, 1, 8, 0, 0, tzinfo=UTC), "7 ene 2027, 18:00"),  # UTC midnight is 18:00 the day before
        ("2026-05-01T12:30:00-06:00", "1 may 2026, 12:30"),
        ("2026-09-16T06:05:00", "16 sep 2026, 00:05"),  # naive is read as UTC
    ],
)
def test_fecha(value: date | str, shown: str) -> None:
    assert fecha(value) == shown
