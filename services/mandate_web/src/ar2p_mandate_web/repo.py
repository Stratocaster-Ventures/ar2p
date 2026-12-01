"""What the mandate web stores: the `Mandates` row (write side) and `Approvals` ($0.01 pushes), in memory.

The `Mandates` item shape is the one `ar2p_mcp.dynamo.DynamoMandates` reads (the MCP server is the read side);
`WebMandate.record()` is that view. DynamoDB versions are in `dynamo_repo.py`; one contract test runs both.
"""

import threading
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from ar2p_mcp.stores import MandateRecord

_Rec = ConfigDict(frozen=True, extra="forbid")


class Status(StrEnum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class WebMandate(BaseModel):
    """A `Mandates` row. No code until the owner reveals it once (after the phone is verified)."""

    model_config = _Rec
    mandate_id: str
    status: Status
    rules: dict[str, Any]  # the mandate document (spec/mandate/schema.json)
    phone_enc: bytes  # PhoneCipher output, encryption context = mandate id
    phone_masked: str  # 55******78, for the pages
    owner_hash: str  # sha256 of the creating browser's owner cookie: only it may reveal the code
    created_at: datetime
    version: int = 1  # bumped on every write; MCP reads it as the row version
    code_prefix: str | None = None
    code_hash: str | None = None
    jws: str | None = None
    last_approval: str | None = None  # the approval whose effect produced this version (idempotent apply)

    def record(self) -> MandateRecord | None:
        """The MCP server's view; None while there's no code (the row isn't in the code-prefix GSI yet)."""
        if self.code_prefix is None or self.code_hash is None:
            return None
        return MandateRecord(
            mandate_id=self.mandate_id,
            code_prefix=self.code_prefix,
            code_hash=self.code_hash,
            phone_enc=self.phone_enc,
            status=self.status.value,
            rules=self.rules,
            version=self.version,
        )


class Kind(StrEnum):
    VERIFY = "verify"  # concept "Verificacion AR2P": activates a new mandate
    STORE = "store"  # concept "Agregar tienda AR2P": adds a requested store (ADR 004)
    CHANGE = "change"  # concept "Cambio reglas AR2P": applies an edit that widens the mandate (ADR 007)


class AStatus(StrEnum):
    CLAIMED = "CLAIMED"  # this approval owns the push; it may be in flight
    SENT = "SENT"  # Pey accepted the push (transaction id known)
    PAID = "PAID"  # paid and its effect applied (or deliberately not applied: see `note`)
    EXPIRED = "EXPIRED"  # unpaid past expires_at; a late payment still applies (money proves approval)
    FAILED = "FAILED"  # the push was never created


class Approval(BaseModel):
    """One $0.01 push from the platform key. `approval_id` is the Pey `metadata.chargeId`."""

    model_config = _Rec
    approval_id: str
    kind: Kind
    mandate_id: str
    status: AStatus = AStatus.CLAIMED
    created_at: datetime
    expires_at: datetime
    txn_id: str | None = None
    request_id: str | None = None  # STORE: the StoreRequests row
    proposed: dict[str, Any] | None = None  # CHANGE: the rules document to apply when paid
    base_version: int | None = None  # CHANGE: the mandate version the edit was made against
    note: str | None = None  # why a paid approval changed nothing (revoked, declined, stale edit)
    version: int = 0


class Mandates(Protocol):
    def create(self, m: WebMandate) -> bool:
        """False if `mandate_id` exists (never overwrites)."""
        ...

    def get(self, mandate_id: str) -> WebMandate | None: ...

    def save(self, m: WebMandate) -> WebMandate | None:
        """Write `m` as version + 1 only if the stored version is still `m.version`; else None."""
        ...

    def by_prefix(self, prefix: str) -> list[MandateRecord]:
        """The MCP `MandateStore` read (so in-process tests can hand this repo to the MCP server)."""
        ...

    def put(self, rec: MandateRecord) -> None: ...


class Approvals(Protocol):
    def create(self, a: Approval) -> bool: ...
    def get(self, approval_id: str) -> Approval | None: ...
    def save(self, a: Approval) -> Approval | None: ...
    def next_num_ref(self) -> str:
        """Pey `numRef` for the platform key: 1..9999999, from an atomic counter."""
        ...


def num_ref(n: int) -> str:
    return str((n - 1) % 9_999_999 + 1)  # mod 10^7 skipping 0


class MemoryMandates:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, WebMandate] = {}

    def create(self, m: WebMandate) -> bool:
        with self._lock:
            if m.mandate_id in self._rows:
                return False
            self._rows[m.mandate_id] = m
            return True

    def get(self, mandate_id: str) -> WebMandate | None:
        return self._rows.get(mandate_id)

    def save(self, m: WebMandate) -> WebMandate | None:
        with self._lock:
            cur = self._rows.get(m.mandate_id)
            if cur is None or cur.version != m.version:
                return None
            new = m.model_copy(update={"version": m.version + 1})
            self._rows[m.mandate_id] = new
            return new

    def by_prefix(self, prefix: str) -> list[MandateRecord]:
        recs = (m.record() for m in self._rows.values() if m.code_prefix == prefix)
        return [r for r in recs if r is not None]

    def put(self, rec: MandateRecord) -> None:
        raise NotImplementedError("the mandate web writes through create/save")


class MemoryApprovals:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, Approval] = {}
        self._n = 0

    def create(self, a: Approval) -> bool:
        with self._lock:
            if a.approval_id in self._rows:
                return False
            self._rows[a.approval_id] = a
            return True

    def get(self, approval_id: str) -> Approval | None:
        return self._rows.get(approval_id)

    def save(self, a: Approval) -> Approval | None:
        with self._lock:
            cur = self._rows.get(a.approval_id)
            if cur is None or cur.version != a.version:
                return None
            new = a.model_copy(update={"version": a.version + 1})
            self._rows[a.approval_id] = new
            return new

    def next_num_ref(self) -> str:
        with self._lock:
            self._n += 1
            return num_ref(self._n)
