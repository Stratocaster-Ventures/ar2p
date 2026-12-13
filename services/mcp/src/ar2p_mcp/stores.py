"""Records the MCP server keeps, the store interfaces, and in-memory implementations (tests, local dev).

DynamoDB implementations with the same semantics are in `dynamo.py`; the shared contract tests run both.
"""

import threading
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from ar2p.mandate import Mandate

_Rec = ConfigDict(frozen=True, extra="forbid")


class MerchantRecord(BaseModel):
    """A `Merchants` row. `id` is the business's `dev.ar2p.codi_push` handler instance id."""

    model_config = _Rec
    id: str
    name: str
    ucp_endpoint: str
    profile_url: str
    url: str | None = None
    verified: bool = False


class MandateRecord(BaseModel):
    """The `Mandates` row as the MCP server reads it. Written by the mandate web."""

    model_config = _Rec
    mandate_id: str
    code_prefix: str
    code_hash: str
    phone_enc: bytes  # PhoneCipher output; decrypted only to build the payment instrument
    status: str  # PENDING_VERIFICATION | ACTIVE | REVOKED | EXPIRED
    rules: dict[str, Any]  # the signed mandate document (spec/mandate/schema.json)
    version: int = 1

    def mandate(self) -> Mandate:
        # The row status is the operational truth (revoke flips it first); the engine reads the document's.
        return Mandate.model_validate({**self.rules, "status": self.status.lower()})


class PayState(StrEnum):
    NEW = "NEW"  # created through create_checkout, never paid
    PAYING = (
        "PAYING"  # claimed: reservation made, complete may be in flight (outcome unknown until reconciled)
    )
    AWAITING = "AWAITING"  # business returned the await-bank-approval Action
    PAID = "PAID"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class CheckoutRecord(BaseModel):
    """One checkout this server created (`AgentCheckouts`). The payment idempotency anchor: one live request
    per checkout, keyed by `checkout_id`, guarded by `version` on every write."""

    model_config = _Rec
    checkout_id: str
    store_id: str
    currency: str
    quoted_total: int  # centavos the user was last shown; pay refuses if the business total differs
    state: PayState = PayState.NEW
    mandate_id: str | None = None
    attempt: int = 0
    spend_id: str | None = None
    idem_key: str | None = None
    amount: int | None = None
    action: dict[str, Any] | None = None  # the Action config, replayed on retries
    created_at: datetime
    updated_at: datetime
    version: int = 0


class StoreRequestStatus(StrEnum):
    PENDING = "PENDING"
    PUSH_SENT = "PUSH_SENT"
    APPROVED = "APPROVED"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"


ACTIVE_REQUEST = frozenset({StoreRequestStatus.PENDING, StoreRequestStatus.PUSH_SENT})


class StoreRequest(BaseModel):
    model_config = _Rec
    request_id: str
    mandate_id: str
    store_id: str
    store_name: str
    status: StoreRequestStatus = StoreRequestStatus.PENDING
    push_count: int = 0
    created_at: datetime
    expires_at: datetime

    def active(self, now: datetime) -> bool:
        return self.status in ACTIVE_REQUEST and now < self.expires_at


class MerchantStore(Protocol):
    def list(self) -> list[MerchantRecord]: ...
    def get(self, merchant_id: str) -> MerchantRecord | None: ...
    def put(self, rec: MerchantRecord) -> None: ...


class MandateStore(Protocol):
    def by_prefix(self, prefix: str) -> list[MandateRecord]: ...
    def get(self, mandate_id: str) -> MandateRecord | None: ...
    def put(self, rec: MandateRecord) -> None: ...


class CheckoutStore(Protocol):
    def create(self, rec: CheckoutRecord) -> bool:
        """False if `checkout_id` already exists (never overwrites)."""
        ...

    def get(self, checkout_id: str) -> CheckoutRecord | None: ...

    def live_for_mandate(self, mandate_id: str) -> list[CheckoutRecord]:
        """PAYING/AWAITING checkouts of a mandate (holding reservations), for lazy reconciliation."""
        ...

    def save(self, rec: CheckoutRecord) -> CheckoutRecord | None:
        """Write `rec` as version + 1 only if the stored version is still `rec.version`; else None."""
        ...


class StoreRequestStore(Protocol):
    def active(self, mandate_id: str, store_id: str, now: datetime) -> StoreRequest | None: ...

    def create(self, req: StoreRequest, now: datetime) -> StoreRequest:
        """Create `req` unless an active request for its mandate and store exists; return the winner."""
        ...

    def for_mandate(self, mandate_id: str) -> list[StoreRequest]: ...


class Limiter(Protocol):
    def hit(self, key: str, limit: int, ttl: timedelta, now: datetime) -> bool:
        """Count one event under `key`; False (and not counted) once `limit` is reached. Fixed window: the
        caller puts the window in `key` and `ttl` covers it."""
        ...

    def count(self, key: str, now: datetime) -> int: ...


class GrantStore(Protocol):
    """`OAuthGrants`: JSON docs under opaque keys, with an expiry (epoch seconds) the reads enforce.

    The OAuth provider (`oauth.py`) owns the key scheme; secrets (codes, tokens) only ever appear hashed."""

    def put(self, key: str, doc: dict[str, Any], expires_at: int | None) -> None: ...

    def get(self, key: str, now: float) -> dict[str, Any] | None:
        """The doc, with `"used": True` merged in once `mark_used` ran; None if missing or expired."""
        ...

    def take(self, key: str, now: float) -> dict[str, Any] | None:
        """Delete and return the doc; None if it was already taken or expired (single use)."""
        ...

    def mark_used(self, key: str, now: float) -> bool:
        """Flag the doc used; False if it was already used, missing or expired (one winner)."""
        ...


class PhoneCipher(Protocol):
    def encrypt(self, mandate_id: str, phone10: str) -> bytes: ...
    def decrypt(self, mandate_id: str, blob: bytes) -> str: ...


# --- in-memory ---------------------------------------------------------------------------------------------


class MemoryMerchants:
    def __init__(self, records: list[MerchantRecord] | None = None) -> None:
        self._rows = {r.id: r for r in records or []}

    def list(self) -> list[MerchantRecord]:
        return sorted(self._rows.values(), key=lambda r: r.name)

    def get(self, merchant_id: str) -> MerchantRecord | None:
        return self._rows.get(merchant_id)

    def put(self, rec: MerchantRecord) -> None:
        self._rows[rec.id] = rec


class MemoryMandates:
    def __init__(self) -> None:
        self._rows: dict[str, MandateRecord] = {}

    def by_prefix(self, prefix: str) -> list[MandateRecord]:
        return [r for r in self._rows.values() if r.code_prefix == prefix]

    def get(self, mandate_id: str) -> MandateRecord | None:
        return self._rows.get(mandate_id)

    def put(self, rec: MandateRecord) -> None:
        self._rows[rec.mandate_id] = rec


class MemoryCheckouts:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, CheckoutRecord] = {}

    def create(self, rec: CheckoutRecord) -> bool:
        with self._lock:
            if rec.checkout_id in self._rows:
                return False
            self._rows[rec.checkout_id] = rec
            return True

    def get(self, checkout_id: str) -> CheckoutRecord | None:
        return self._rows.get(checkout_id)

    def live_for_mandate(self, mandate_id: str) -> list[CheckoutRecord]:
        live = {PayState.PAYING, PayState.AWAITING}
        return [r for r in self._rows.values() if r.mandate_id == mandate_id and r.state in live]

    def save(self, rec: CheckoutRecord) -> CheckoutRecord | None:
        with self._lock:
            cur = self._rows.get(rec.checkout_id)
            if cur is None or cur.version != rec.version:
                return None
            new = rec.model_copy(update={"version": rec.version + 1})
            self._rows[rec.checkout_id] = new
            return new


class MemoryStoreRequests:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, StoreRequest] = {}

    def active(self, mandate_id: str, store_id: str, now: datetime) -> StoreRequest | None:
        for r in self._rows.values():
            if r.mandate_id == mandate_id and r.store_id == store_id and r.active(now):
                return r
        return None

    def create(self, req: StoreRequest, now: datetime) -> StoreRequest:
        with self._lock:
            if (cur := self.active(req.mandate_id, req.store_id, now)) is not None:
                return cur
            self._rows[req.request_id] = req
            return req

    def for_mandate(self, mandate_id: str) -> list[StoreRequest]:
        return sorted(
            (r for r in self._rows.values() if r.mandate_id == mandate_id), key=lambda r: r.created_at
        )

    def set_status(self, request_id: str, status: StoreRequestStatus) -> None:
        """Test helper standing in for the mandate web (it owns status changes)."""
        self._rows[request_id] = self._rows[request_id].model_copy(update={"status": status})

    def get(self, request_id: str) -> StoreRequest | None:
        return self._rows.get(request_id)

    def transition(
        self, cur: StoreRequest, status: StoreRequestStatus, push_count: int
    ) -> StoreRequest | None:
        """Mandate web: write `status`/`push_count` only if the row still has `cur`'s; else None."""
        with self._lock:
            row = self._rows.get(cur.request_id)
            if row is None or (row.status, row.push_count) != (cur.status, cur.push_count):
                return None
            new = row.model_copy(update={"status": status, "push_count": push_count})
            self._rows[cur.request_id] = new
            return new


class MemoryLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._n: dict[str, tuple[int, datetime]] = {}

    def count(self, key: str, now: datetime) -> int:
        n, until = self._n.get(key, (0, now))
        return n if now < until else 0

    def hit(self, key: str, limit: int, ttl: timedelta, now: datetime) -> bool:
        with self._lock:
            n = self.count(key, now)
            if n >= limit:
                return False
            until = self._n[key][1] if n else now + ttl
            self._n[key] = (n + 1, until)
            return True


class MemoryGrants:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, tuple[dict[str, Any], int | None, bool]] = {}

    def put(self, key: str, doc: dict[str, Any], expires_at: int | None) -> None:
        with self._lock:
            self._rows[key] = (doc, expires_at, False)

    def _live(self, key: str, now: float) -> tuple[dict[str, Any], int | None, bool] | None:
        row = self._rows.get(key)
        return row if row is not None and (row[1] is None or row[1] > now) else None

    def get(self, key: str, now: float) -> dict[str, Any] | None:
        row = self._live(key, now)
        return None if row is None else row[0] | ({"used": True} if row[2] else {})

    def take(self, key: str, now: float) -> dict[str, Any] | None:
        with self._lock:
            row = self._live(key, now)
            if row is None:
                return None
            del self._rows[key]
            return row[0]

    def mark_used(self, key: str, now: float) -> bool:
        with self._lock:
            row = self._live(key, now)
            if row is None or row[2]:
                return False
            self._rows[key] = (row[0], row[1], True)
            return True


class LocalPhoneCipher:
    """NOT encryption: tags the phone so code paths match KMS. Local dev and tests only (refused in prod)."""

    def encrypt(self, mandate_id: str, phone10: str) -> bytes:
        return f"local:{mandate_id}:{phone10}".encode()

    def decrypt(self, mandate_id: str, blob: bytes) -> str:
        tag, mid, phone = blob.decode().split(":", 2)
        if tag != "local" or mid != mandate_id:
            raise ValueError("phone blob does not belong to this mandate")
        return phone


class KmsPhoneCipher:
    """KMS symmetric CMK. The mandate id is the encryption context: a blob can't move between mandates."""

    def __init__(self, client: Any, key_id: str) -> None:
        self._kms = client
        self._key_id = key_id

    def encrypt(self, mandate_id: str, phone10: str) -> bytes:
        res = self._kms.encrypt(
            KeyId=self._key_id, Plaintext=phone10.encode(), EncryptionContext={"mandateId": mandate_id}
        )
        blob: bytes = res["CiphertextBlob"]
        return blob

    def decrypt(self, mandate_id: str, blob: bytes) -> str:
        res = self._kms.decrypt(
            KeyId=self._key_id, CiphertextBlob=blob, EncryptionContext={"mandateId": mandate_id}
        )
        return bytes(res["Plaintext"]).decode()
