"""Pure mandate evaluation: docs/features/protocol.md §3.6.

No I/O, no clock: `now` and the ledger are passed in.
"""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StrictStr


class Reason(StrEnum):
    """Reason codes, in check order (§3.6). Pinned by spec/test-vectors/mandate_eval.json."""

    ALLOW = "ALLOW"
    MANDATE_NOT_FOUND = "MANDATE_NOT_FOUND"
    MANDATE_NOT_ACTIVE = "MANDATE_NOT_ACTIVE"
    MANDATE_EXPIRED = "MANDATE_EXPIRED"
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"
    MERCHANT_NOT_ALLOWED = "MERCHANT_NOT_ALLOWED"
    HANDLER_NOT_ALLOWED = "HANDLER_NOT_ALLOWED"
    OVER_PER_PURCHASE = "OVER_PER_PURCHASE"
    OVER_PER_DAY = "OVER_PER_DAY"
    OVER_PER_WEEK = "OVER_PER_WEEK"
    OVER_PER_MONTH = "OVER_PER_MONTH"
    RATE_LIMITED = "RATE_LIMITED"


class SpendState(StrEnum):
    RESERVED = "RESERVED"
    CONFIRMED = "CONFIRMED"
    RELEASED = "RELEASED"


class Period(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


OVER_PERIOD = {
    Period.DAY: Reason.OVER_PER_DAY,
    Period.WEEK: Reason.OVER_PER_WEEK,
    Period.MONTH: Reason.OVER_PER_MONTH,
}
RATE_WINDOW = timedelta(minutes=10)
RATE_MAX = 3  # at most 3 purchase requests per RATE_WINDOW, counting this one's predecessors

_Frozen = ConfigDict(frozen=True, extra="ignore")


class Limits(BaseModel):
    model_config = _Frozen
    per_purchase: StrictInt = Field(ge=1)
    per_day: StrictInt | None = Field(default=None, ge=0)
    per_week: StrictInt | None = Field(default=None, ge=0)
    per_month: StrictInt | None = Field(default=None, ge=0)

    def cap(self, period: Period) -> int | None:
        return {Period.DAY: self.per_day, Period.WEEK: self.per_week, Period.MONTH: self.per_month}[period]


class AllowedMerchant(BaseModel):
    model_config = _Frozen
    id: StrictStr


class Merchants(BaseModel):
    model_config = _Frozen
    mode: Literal["allowlist"]
    allow: tuple[AllowedMerchant, ...]


class Payer(BaseModel):
    model_config = _Frozen
    phone_binding: StrictStr
    phone_last4: StrictStr


class Mandate(BaseModel):
    """The rules part of the stored mandate document (spec/mandate/schema.json); extra fields are ignored.

    The payer is only ever identified through this document. Nothing in `PurchaseRequest` can name a phone.
    """

    model_config = _Frozen
    id: StrictStr
    status: Literal["pending_verification", "active", "revoked", "expired"]
    expires_at: AwareDatetime
    payer: Payer
    currency: StrictStr
    limits: Limits
    merchants: Merchants
    handlers: tuple[StrictStr, ...]
    timezone: StrictStr = "America/Mexico_City"


class PurchaseRequest(BaseModel):
    """What the agent side asks for. `extra="forbid"`: a `phone` (or anything else) is rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    merchant: StrictStr
    handler: StrictStr
    amount: StrictInt = Field(gt=0)  # centavos
    currency: StrictStr


class LedgerEntry(BaseModel):
    model_config = _Frozen
    ts: AwareDatetime
    amount: StrictInt = Field(gt=0)
    state: SpendState


class Decision(BaseModel):
    model_config = ConfigDict(frozen=True)
    allow: bool
    reason: Reason
    # Centavos left per period before this purchase (None = no cap). Empty if denied before the cap checks.
    remaining: dict[Period, int | None] = Field(default_factory=dict)


def period_keys(ts: datetime, tz: str) -> dict[Period, str]:
    """Calendar buckets of `ts` in the mandate's zone: local day, ISO week (Monday start), calendar month."""
    if ts.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    local = ts.astimezone(ZoneInfo(tz))
    iso = local.isocalendar()
    return {
        Period.DAY: f"day#{local.date().isoformat()}",
        Period.WEEK: f"week#{iso.year}-W{iso.week:02d}",
        Period.MONTH: f"month#{local.year}-{local.month:02d}",
    }


def period_usage(ledger: list[LedgerEntry], now: datetime, tz: str) -> dict[Period, int]:
    """RESERVED + CONFIRMED centavos in the periods containing `now` (RELEASED never counts)."""
    current = period_keys(now, tz)
    used = dict.fromkeys(Period, 0)
    for e in ledger:
        if e.state is SpendState.RELEASED:
            continue
        keys = period_keys(e.ts, tz)
        for p in Period:
            if keys[p] == current[p]:
                used[p] += e.amount
    return used


def evaluate(
    mandate: Mandate | None, ledger: list[LedgerEntry], request: PurchaseRequest, now: datetime
) -> Decision:
    """§3.6: run the checks in order and return the first failure, or ALLOW.

    Pass `mandate=None` when the lookup or the code check failed (check 1). ALLOW does not reserve: the caller
    must then `SpendStore.reserve`, which re-checks the period caps atomically.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    def deny(reason: Reason, remaining: dict[Period, int | None] | None = None) -> Decision:
        return Decision(allow=False, reason=reason, remaining=remaining or {})

    if mandate is None:
        return deny(Reason.MANDATE_NOT_FOUND)
    if mandate.status != "active":
        return deny(Reason.MANDATE_NOT_ACTIVE)
    if not now < mandate.expires_at:
        return deny(Reason.MANDATE_EXPIRED)
    if request.currency != mandate.currency:
        return deny(Reason.CURRENCY_MISMATCH)
    if request.merchant not in {m.id for m in mandate.merchants.allow}:
        return deny(Reason.MERCHANT_NOT_ALLOWED)
    if request.handler not in mandate.handlers:
        return deny(Reason.HANDLER_NOT_ALLOWED)
    if request.amount > mandate.limits.per_purchase:
        return deny(Reason.OVER_PER_PURCHASE)

    used = period_usage(ledger, now, mandate.timezone)
    remaining: dict[Period, int | None] = {}
    for p in Period:
        cap = mandate.limits.cap(p)
        remaining[p] = None if cap is None else cap - used[p]
    for p in Period:
        left = remaining[p]
        if left is not None and request.amount > left:
            return deny(OVER_PERIOD[p], remaining)

    # Every request reserves a ledger row, so recent rows (any state, RELEASED too) are recent requests.
    recent = sum(1 for e in ledger if now - RATE_WINDOW < e.ts <= now)
    if recent >= RATE_MAX:
        return deny(Reason.RATE_LIMITED, remaining)
    return Decision(allow=True, reason=Reason.ALLOW, remaining=remaining)
