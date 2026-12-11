"""Mexican phone numbers: normalize to the 10 national digits Pey requires, and mask for logs.

docs/architecture.md §5. `mask_phone()` is THE shared helper the logging rule refers to; don't hand-roll
masking.
"""

_SEPARATORS = str.maketrans("", "", " -")


def normalize_phone(raw: str) -> str:
    """Return the 10 national digits or raise ``ValueError``.

    Strips spaces and dashes, then a leading ``+52``/``52`` and a legacy mobile ``1`` after it.
    Anything else (letters, other country codes, wrong length) is rejected.
    """
    if not isinstance(raw, str):
        raise TypeError("phone must be a string")
    s = raw.translate(_SEPARATORS)
    has_plus = s.startswith("+")
    if has_plus:
        s = s[1:]
    if not (s.isascii() and s.isdigit()):
        raise ValueError("phone must contain only digits, spaces, dashes and a leading +52")
    if len(s) == 12 and s.startswith("52"):
        s = s[2:]
    elif len(s) == 13 and s.startswith("521"):
        s = s[3:]
    elif has_plus or len(s) != 10:
        raise ValueError("phone must be 10 national digits, optionally prefixed by +52 or 52")
    return s


def mask_phone(phone: str) -> str:
    """Mask for logs, first 2 + last 2 digits: ``55******78``. Never returns more than 4 digits."""
    try:
        digits = normalize_phone(phone)
    except (TypeError, ValueError):
        digits = "".join(c for c in str(phone) if c.isascii() and c.isdigit())
    if len(digits) < 8:  # too short to reveal 4 digits safely
        return "*" * len(digits)
    return f"{digits[:2]}{'*' * (len(digits) - 4)}{digits[-2:]}"
