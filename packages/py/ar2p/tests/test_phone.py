import pytest
from hypothesis import given
from hypothesis import strategies as st

from ar2p.phone import mask_phone, normalize_phone


@pytest.mark.parametrize(
    "raw",
    [
        "0000000000",
        "000 000 0000",
        "000-000-0000",
        "+520000000000",
        "520000000000",
        "+52 1 000 000 0000",
        "5210000000000",
        "+52-000-000-0000",
    ],
)
def test_normalizes_to_10_digits(raw: str) -> None:
    assert normalize_phone(raw) == "0000000000"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "000000000",
        "00000000000",
        "+10000000000",
        "+0000000000",
        "+52000000000",
        "52000000000",
        "+5200000000000",
        "00000a0000",
        "(00) 0000 0000",
        "0000.000.000",
        "\u0660" * 10,  # Arabic-Indic digits
        "+52+0000000000",
        "\t0000000000",
    ],
)
def test_rejects_everything_else(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_phone(raw)


def test_rejects_non_string() -> None:
    with pytest.raises(TypeError):
        normalize_phone(5500000000)  # type: ignore[arg-type]


def test_mask_first_two_last_two() -> None:
    assert mask_phone("5500000078") == "55******78"
    assert mask_phone("+52 1 55 0000 0078") == "55******78"


def test_mask_never_reveals_short_or_garbage_input() -> None:
    assert mask_phone("1234") == "****"
    assert mask_phone("") == ""
    assert mask_phone("abc") == ""


digits10 = st.text(alphabet="0123456789", min_size=10, max_size=10)


@given(digits10, st.sampled_from(["", "52", "+52", "521", "+521", "+52 1 "]))
def test_prefixes_and_separators_round_trip(national: str, prefix: str) -> None:
    formatted = f"{prefix}{national[:2]} {national[2:6]}-{national[6:]}"
    assert normalize_phone(formatted) == national


@given(digits10)
def test_mask_shows_at_most_four_digits(national: str) -> None:
    masked = mask_phone(national)
    assert masked == f"{national[:2]}******{national[-2:]}"
    assert sum(c.isdigit() for c in masked) == 4


@given(st.text(max_size=20))
def test_normalize_never_crashes_unexpectedly(raw: str) -> None:
    try:
        out = normalize_phone(raw)
    except ValueError:
        return
    assert len(out) == 10 and out.isdigit()
