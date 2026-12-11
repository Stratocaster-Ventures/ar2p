"""Money at the edges: decimal strings in, integer centavos inside, a 2-decimal JSON number out to Pey.

Rules: `.claude/rules/money.md` and docs/architecture.md §5. Floats are rejected outright, never converted.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY = "MXN"
MAX_AMOUNT = Decimal("1000000")  # the /codi/pn maximum
_CENT = Decimal("0.01")


def to_centavos(amount: str | Decimal | int, currency: str = CURRENCY) -> int:
    """Validate an MXN amount and return it as integer centavos.

    Rejects floats, non-MXN, non-finite values, amounts <= 0 or > 1,000,000 and more than 2 decimals
    (``"1.50"`` and ``"1.500"`` are fine; ``"1.005"`` is not).
    """
    if currency != CURRENCY:
        raise ValueError(f"unsupported currency {currency!r}; only {CURRENCY}")
    if isinstance(amount, bool) or not isinstance(amount, str | Decimal | int):
        raise TypeError(f"amount must be a decimal string, Decimal or int, not {type(amount).__name__}")
    try:
        value = Decimal(amount)
    except InvalidOperation:
        raise ValueError("amount is not a decimal number") from None
    if not value.is_finite():
        raise ValueError("amount must be finite")
    if value <= 0 or value > MAX_AMOUNT:
        raise ValueError(f"amount must be > 0 and <= {MAX_AMOUNT} {CURRENCY}")
    if value != value.quantize(_CENT):
        raise ValueError("amount has more than 2 decimals")
    return int((value * 100).quantize(Decimal(1), ROUND_HALF_UP))


def from_centavos(centavos: int) -> Decimal:
    """Integer centavos back to a 2-decimal ``Decimal`` (``15000`` -> ``Decimal("150.00")``)."""
    if isinstance(centavos, bool) or not isinstance(centavos, int):
        raise TypeError("centavos must be an int")
    return Decimal(centavos).scaleb(-2)


def pey_amount(centavos: int) -> str:
    """The literal JSON number Pey receives, always 2 decimals (``"150.00"``). Text, never a float."""
    return str(from_centavos(centavos))
