"""Purchase authorization (protocol.md §3.5): claims the platform signs per checkout, and the business check.

The payload follows `spec/mandate/purchase_authorization.json`. Period caps are platform-only; a business can
only check what is in here (signature, audience, checkout, amount, currency, expiry, replay, phone binding,
per-purchase).
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ar2p.jws import JwsError, Signer, sign_compact, verify_compact
from ar2p.mandate.engine import Mandate

MAX_TTL_SECONDS = 600
CHECKOUT_CAPABILITY = "dev.ucp.shopping.checkout"


def phone_binding(mandate_id: str, phone10: str) -> str:
    """`sha256:` + hex(SHA-256(mandate.id + ":" + phone10)): lets a business match the instrument phone."""
    return "sha256:" + hashlib.sha256(f"{mandate_id}:{phone10}".encode()).hexdigest()


def sign_purchase_authorization(
    *,
    signer: Signer,
    issuer: str,
    mandate: Mandate,
    handler_id: str,
    checkout_id: str,
    amount: int,
    currency: str,
    now: datetime,
    ttl_seconds: int = MAX_TTL_SECONDS,
) -> str:
    if not 0 < ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("ttl must be in (0, 600] seconds")
    iat = int(now.timestamp())
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": handler_id,
        "sub": mandate.id,
        "jti": f"pa_{secrets.token_hex(16)}",
        "iat": iat,
        "exp": iat + ttl_seconds,
        "checkout": {"type": CHECKOUT_CAPABILITY, "id": checkout_id},
        "amount": amount,
        "currency": currency,
        "phone_binding": mandate.payer.phone_binding,
        "mandate_limits": {"per_purchase": mandate.limits.per_purchase},
        "mandate_expires_at": mandate.expires_at.isoformat(),
    }
    return sign_compact(claims, signer)


class AuthorizationError(ValueError):
    """The purchase authorization failed one of the business checks; the message names which (no token)."""


def verify_purchase_authorization(
    token: str,
    keys: list[dict[str, Any]],
    *,
    handler_id: str,
    checkout_id: str,
    amount: int,
    phone10: str,
    now: datetime,
    seen_jti: Callable[[str], bool],
) -> dict[str, Any]:
    """The §3.5 business verification, steps 1 to 9. `seen_jti(jti)` returns True if already used
    (and records it otherwise). Returns the claims on success, else raises `AuthorizationError`."""
    try:
        c = verify_compact(token, keys)
    except JwsError as e:
        raise AuthorizationError(f"signature: {e}") from None
    t = int(now.timestamp())
    checks: list[tuple[bool, str]] = [
        (c.get("aud") == handler_id, "aud"),
        (c.get("checkout", {}).get("id") == checkout_id, "checkout"),
        (c.get("amount") == amount, "amount"),
        (c.get("currency") == "MXN", "currency"),
        (isinstance(c.get("exp"), int) and isinstance(c.get("iat"), int) and c["exp"] > t, "exp"),
        (isinstance(c.get("exp"), int) and c["exp"] - c.get("iat", 0) <= MAX_TTL_SECONDS, "ttl"),
        (
            isinstance(c.get("phone_binding"), str)
            and hmac.compare_digest(c["phone_binding"], phone_binding(str(c.get("sub")), phone10)),
            "phone_binding",
        ),
        (
            isinstance(c.get("mandate_limits", {}).get("per_purchase"), int)
            and amount <= c["mandate_limits"]["per_purchase"],
            "per_purchase",
        ),
    ]
    for ok, name in checks:
        if not ok:
            raise AuthorizationError(name)
    if seen_jti(str(c.get("jti"))):  # last, so a rejected token doesn't burn its jti
        raise AuthorizationError("replay")
    return c
