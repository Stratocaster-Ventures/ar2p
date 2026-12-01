from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ar2p.money import MAX_AMOUNT, from_centavos, pey_amount, to_centavos


@pytest.mark.parametrize(
    ("raw", "centavos"),
    [
        ("0.01", 1),
        ("1", 100),
        ("1.5", 150),
        ("150.00", 15000),
        ("1.500", 150),
        (Decimal("999999.99"), 99999999),
        ("1000000", 100000000),
        (7, 700),
        (" 2.50 ", 250),
    ],
)
def test_valid_amounts_convert_to_centavos(raw: str | Decimal | int, centavos: int) -> None:
    assert to_centavos(raw) == centavos


@pytest.mark.parametrize(
    "raw", ["0", "0.00", "-1", "-0.01", "1000000.01", "0.001", "1.005", "abc", "", "NaN", "Infinity", "1e999"]
)
def test_invalid_amounts_are_rejected(raw: str) -> None:
    with pytest.raises(ValueError):
        to_centavos(raw)


@pytest.mark.parametrize("raw", [1.5, 0.01, True, None, [1]])
def test_floats_and_non_numbers_are_type_errors(raw: object) -> None:
    with pytest.raises(TypeError):
        to_centavos(raw)  # type: ignore[arg-type]


def test_only_mxn() -> None:
    with pytest.raises(ValueError, match="currency"):
        to_centavos("1.00", "USD")


def test_pey_amount_is_two_decimal_text() -> None:
    assert pey_amount(1) == "0.01"
    assert pey_amount(15000) == "150.00"
    assert pey_amount(100000000) == "1000000.00"


def test_from_centavos_rejects_non_int() -> None:
    with pytest.raises(TypeError):
        from_centavos(1.0)  # type: ignore[arg-type]


@given(st.integers(min_value=1, max_value=int(MAX_AMOUNT * 100)))
def test_round_trip(centavos: int) -> None:
    assert to_centavos(pey_amount(centavos)) == centavos
    assert to_centavos(from_centavos(centavos)) == centavos
    whole, _, frac = pey_amount(centavos).partition(".")
    assert len(frac) == 2 and whole.isdigit()


@given(st.decimals(min_value=Decimal("0.001"), max_value=MAX_AMOUNT, places=3))
def test_three_decimal_values_only_pass_when_exact_cents(value: Decimal) -> None:
    if value == value.quantize(Decimal("0.01")):
        assert to_centavos(value) == int(value * 100)
    else:
        with pytest.raises(ValueError):
            to_centavos(value)
