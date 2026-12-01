import pytest
from hypothesis import given
from hypothesis import strategies as st

from ar2p.pey import sanitize_concept


@pytest.mark.parametrize(
    ("raw", "out"),
    [
        ("Tienda Demo Pedido 1042", "Tienda Demo Pedido 1042"),
        ("Café Ñandú Pedido #1042", "Cafe Nandu Pedido 1042"),
        ("pey-hackathon", "peyhackathon"),
        ("  lots   of   space  ", "lots of space"),
        ("🛒 Compra", "Compra"),
        ("A" * 50, "A" * 40),
        ("x" * 39 + " y", "x" * 39),
        ("###", ""),
    ],
)
def test_sanitize(raw: str, out: str) -> None:
    assert sanitize_concept(raw) == out


@given(st.text())
def test_output_is_always_safe(raw: str) -> None:
    out = sanitize_concept(raw)
    assert len(out) <= 40
    assert all(c.isascii() and (c.isalnum() or c == " ") for c in out)
    assert out == out.strip() and "  " not in out
