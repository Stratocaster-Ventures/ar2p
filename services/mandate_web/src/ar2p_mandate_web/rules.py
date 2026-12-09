"""The mandate document: build it from the form, decide whether an edit widens it, sign it.

Pure functions (time injected). The document is `spec/mandate/schema.json`; amounts are integer centavos.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from ar2p.jws import Signer, sign_compact
from ar2p.mandate import phone_binding
from ar2p.money import from_centavos, to_centavos
from ar2p_mcp.stores import MerchantRecord

TZ = "America/Mexico_City"
HANDLER = "dev.ar2p.codi_push"
MAX_DAYS = 90
PERIODS = ("per_day", "per_week", "per_month")
STATUS_DOC = {
    "PENDING_VERIFICATION": "pending_verification",
    "ACTIVE": "active",
    "REVOKED": "revoked",
    "EXPIRED": "expired",
}


class FormError(ValueError):
    """User input the page shows back in Spanish (`field` names the input)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class Terms(BaseModel):
    """What the user picks on the form: caps (centavos), stores, expiry. The phone is separate."""

    model_config = ConfigDict(frozen=True)
    per_purchase: int
    per_day: int | None = None
    per_week: int | None = None
    per_month: int | None = None
    stores: tuple[str, ...]
    expires_at: datetime

    @classmethod
    def of(cls, doc: dict[str, Any]) -> "Terms":
        lim = doc["limits"]
        return cls(
            per_purchase=lim["per_purchase"],
            **{p: lim.get(p) for p in PERIODS},
            stores=tuple(a["id"] for a in doc["merchants"]["allow"]),
            expires_at=datetime.fromisoformat(doc["expires_at"]),
        )


def _cap(form: dict[str, str], name: str, required: bool) -> int | None:
    raw = form.get(name, "").strip().replace(",", "").removeprefix("$")
    if not raw:
        if required:
            raise FormError(name, "Escribe un límite por compra.")
        return None
    try:
        return to_centavos(raw)
    except (ValueError, TypeError):
        raise FormError(name, "Escribe una cantidad en pesos, por ejemplo 1500 o 1500.50.") from None


def parse_terms(
    form: dict[str, str], stores: list[str], known: dict[str, MerchantRecord], now: datetime
) -> Terms:
    """Validate the caps, stores and expiry the user typed. Raises FormError (Spanish) on bad input."""
    per_purchase = _cap(form, "per_purchase", required=True)
    if per_purchase is None:
        raise FormError("per_purchase", "Escribe un límite por compra.")
    caps = {p: _cap(form, p, required=False) for p in PERIODS}
    for p, c in caps.items():
        if c is not None and c < per_purchase:
            raise FormError(p, "Este límite no puede ser menor que el límite por compra.")
    picked = tuple(dict.fromkeys(stores))  # keep order, drop repeats
    if not picked:
        raise FormError("stores", "Elige al menos una tienda.")
    if any(s not in known for s in picked):
        raise FormError("stores", "Elige tiendas de la lista.")
    try:
        day = date.fromisoformat(form.get("expires_on", ""))
    except ValueError:
        raise FormError("expires_on", "Elige una fecha de vencimiento.") from None
    tz = ZoneInfo(TZ)
    today = now.astimezone(tz).date()
    if not today < day <= today + timedelta(days=MAX_DAYS):
        raise FormError("expires_on", f"La fecha debe ser entre mañana y {MAX_DAYS} días a partir de hoy.")
    expires = datetime.combine(day, time(23, 59, 59), tz)
    return Terms(per_purchase=per_purchase, **caps, stores=picked, expires_at=expires)


def document(
    *,
    mandate_id: str,
    issuer: str,
    phone10: str,
    terms: Terms,
    known: dict[str, MerchantRecord],
    created_at: datetime,
    status: str,
    verified_at: datetime | None = None,
) -> dict[str, Any]:
    """The full mandate document (spec/mandate/schema.json)."""
    tz = ZoneInfo(TZ)
    return {
        "type": "spending_mandate",
        "version": "2026-12-01",
        "id": mandate_id,
        "issuer": issuer,
        "created_at": created_at.astimezone(tz).isoformat(),
        "expires_at": terms.expires_at.astimezone(tz).isoformat(),
        "status": STATUS_DOC[status],
        "payer": {
            "phone_binding": phone_binding(mandate_id, phone10),
            "phone_last4": f"XX{phone10[-2:]}",
            "verified_at": verified_at.astimezone(tz).isoformat() if verified_at else None,
            "verification": "codi_push_0_01",
        },
        "currency": "MXN",
        "limits": {"per_purchase": terms.per_purchase, **{p: getattr(terms, p) for p in PERIODS}},
        "merchants": {"mode": "allowlist", "allow": [allow_entry(known[s]) for s in terms.stores]},
        "handlers": [HANDLER],
        "require_bank_approval": True,
        "timezone": TZ,
    }


def allow_entry(store: MerchantRecord) -> dict[str, str]:
    return {"id": store.id, "name": store.name, "profile": store.profile_url}


def with_terms(doc: dict[str, Any], terms: Terms, known: dict[str, MerchantRecord]) -> dict[str, Any]:
    """`doc` with new caps, stores and expiry. Stores already allowed keep their entry even if the registry
    dropped them (narrowing must never fail because of the registry)."""
    old = {a["id"]: a for a in doc["merchants"]["allow"]}
    allow = [old.get(s) or allow_entry(known[s]) for s in terms.stores]
    return doc | {
        "expires_at": terms.expires_at.astimezone(ZoneInfo(TZ)).isoformat(),
        "limits": {"per_purchase": terms.per_purchase, **{p: getattr(terms, p) for p in PERIODS}},
        "merchants": {"mode": "allowlist", "allow": allow},
    }


def widens(old: Terms, new: Terms) -> list[str]:
    """What in `new` lets the agent do more than `old` (empty: a pure narrowing). ADR 007: the code alone
    may narrow; any widening needs the bank approval, because the agent holds the code."""
    out = []
    if new.per_purchase > old.per_purchase:
        out.append("per_purchase")
    for p in PERIODS:
        o, n = getattr(old, p), getattr(new, p)
        if o is not None and (n is None or n > o):
            out.append(p)
    if set(new.stores) - set(old.stores):
        out.append("stores")
    if new.expires_at > old.expires_at:
        out.append("expires_on")
    return out


def sign(doc: dict[str, Any], signer: Signer) -> str:
    """Compact JWS ES256 over the document, with the platform signer (KMS in the cloud)."""
    return sign_compact(doc, signer)


def pesos(centavos: int | None) -> str:
    """Form value for a cap ("" for no cap)."""
    if centavos is None:
        return ""
    d = from_centavos(centavos)
    return str(d.quantize(Decimal(1))) if d == d.to_integral_value() else str(d)
