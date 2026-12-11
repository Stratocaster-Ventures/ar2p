"""Spend reservations: RESERVED -> CONFIRMED | RELEASED (docs/features/mandate.md §2 "Spend accounting").

`evaluate()` reads a snapshot, so two concurrent checkouts can both pass it. `reserve()` is the atomic gate:
each calendar period has a counter of RESERVED + CONFIRMED centavos, and the reservation only lands if every
capped counter stays within its cap (DynamoDB: one transaction with conditional updates).
"""

import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ar2p.mandate.engine import (
    OVER_PERIOD,
    Decision,
    LedgerEntry,
    Mandate,
    Period,
    Reason,
    SpendState,
    period_keys,
)


class SpendNotFoundError(LookupError):
    pass


class SpendStateError(RuntimeError):
    """An illegal transition, e.g. releasing a CONFIRMED spend or confirming a RELEASED one."""


class SpendConflictError(SpendStateError):
    """A spend id reused with a different amount or merchant: a bug or tampering, never a retry."""


class SpendStore(Protocol):
    def entries(self, mandate_id: str) -> list[LedgerEntry]: ...

    def reserve(
        self, mandate: Mandate, spend_id: str, merchant: str, amount: int, now: datetime, expires_at: datetime
    ) -> Decision:
        """ALLOW, or OVER_PER_DAY/WEEK/MONTH if the reservation would break a cap right now.

        Idempotent per `spend_id` (use the charge id): a retry of a live reservation with the same amount and
        merchant returns ALLOW without counting twice; different ones raise `SpendConflictError`.
        Re-reserving a RELEASED spend id raises `SpendStateError`; a resend is a new charge.
        """
        ...

    def confirm(self, mandate_id: str, spend_id: str) -> None:
        """RESERVED -> CONFIRMED (no-op if already CONFIRMED)."""
        ...

    def release(self, mandate_id: str, spend_id: str) -> None:
        """RESERVED -> RELEASED and give the amount back (no-op if already RELEASED)."""
        ...


def _check_amount(amount: int) -> None:
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise ValueError("amount must be positive integer centavos")


def _over(mandate: Mandate, used: dict[Period, int], amount: int) -> Reason | None:
    for p in Period:
        cap = mandate.limits.cap(p)
        if cap is not None and used[p] + amount > cap:
            return OVER_PERIOD[p]
    return None


_ALLOW = Decision(allow=True, reason=Reason.ALLOW)


def _same_retry(
    state: SpendState, amount: int, merchant: str, want_amount: int, want_merchant: str
) -> Decision:
    if (amount, merchant) != (want_amount, want_merchant):
        raise SpendConflictError("spend id already reserved with a different amount or merchant")
    if state is SpendState.RELEASED:
        raise SpendStateError("spend was released; reserve a new spend id")
    return _ALLOW


# --- in-memory (tests, local dev) -------------------------------------------------------------------------


@dataclass
class _Spend:
    ts: datetime
    amount: int
    merchant: str
    state: SpendState
    keys: dict[Period, str]


class InMemorySpendStore:
    """Same semantics as the DynamoDB store, one lock instead of conditional writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spends: dict[str, dict[str, _Spend]] = {}
        self._used: dict[tuple[str, str], int] = {}

    def entries(self, mandate_id: str) -> list[LedgerEntry]:
        with self._lock:
            spends = list(self._spends.get(mandate_id, {}).values())
        return [LedgerEntry(ts=s.ts, amount=s.amount, state=s.state) for s in spends]

    def reserve(
        self, mandate: Mandate, spend_id: str, merchant: str, amount: int, now: datetime, expires_at: datetime
    ) -> Decision:
        _check_amount(amount)
        keys = period_keys(now, mandate.timezone)
        with self._lock:
            spends = self._spends.setdefault(mandate.id, {})
            if (e := spends.get(spend_id)) is not None:
                return _same_retry(e.state, e.amount, e.merchant, amount, merchant)
            used = {p: self._used.get((mandate.id, keys[p]), 0) for p in Period}
            if (reason := _over(mandate, used, amount)) is not None:
                return Decision(allow=False, reason=reason)
            spends[spend_id] = _Spend(now, amount, merchant, SpendState.RESERVED, keys)
            for p in Period:
                self._used[(mandate.id, keys[p])] = used[p] + amount
        return _ALLOW

    def _get(self, mandate_id: str, spend_id: str) -> _Spend:
        if (s := self._spends.get(mandate_id, {}).get(spend_id)) is None:
            raise SpendNotFoundError(spend_id)
        return s

    def confirm(self, mandate_id: str, spend_id: str) -> None:
        with self._lock:
            s = self._get(mandate_id, spend_id)
            if s.state is SpendState.RELEASED:
                raise SpendStateError("cannot confirm a released spend")
            s.state = SpendState.CONFIRMED

    def release(self, mandate_id: str, spend_id: str) -> None:
        with self._lock:
            s = self._get(mandate_id, spend_id)
            if s.state is SpendState.CONFIRMED:
                raise SpendStateError("cannot release a confirmed spend")
            if s.state is SpendState.RESERVED:
                s.state = SpendState.RELEASED
                for p in Period:
                    self._used[(mandate_id, s.keys[p])] -= s.amount


# --- DynamoDB ---------------------------------------------------------------------------------------------
# Table `Spends`: PK `mandateId` (S), SK `sk` (S).
#   spend rows:   sk = "spend#<spendId>"  ts, merchant, amountCentavos, state, expiresAt, periods
#   counter rows: sk = "cap#day#2026-12-06" | "cap#week#2026-W49" | "cap#month#2026-12"  used (N)
# No TTL on this table: CONFIRMED rows are the spend history.

_ATTEMPTS = 6  # TransactionConflict retries: concurrent transactions on one counter cancel each other
_RELEASE_ATTEMPTS = 3  # re-reads after the spend row changed under a release


class DynamoSpendStore:
    def __init__(self, client: Any, table: str, sleep: Any = time.sleep) -> None:
        """`client` is a boto3 DynamoDB client; inject it (tests point it at DynamoDB Local)."""
        self._db = client
        self._table = table
        self._sleep = sleep

    def _key(self, mandate_id: str, sk: str) -> dict[str, Any]:
        return {"mandateId": {"S": mandate_id}, "sk": {"S": sk}}

    def entries(self, mandate_id: str) -> list[LedgerEntry]:
        # shortcut: reads the mandate's whole history; add a ts range on a GSI once mandates live > 90 days.
        out: list[LedgerEntry] = []
        pages = self._db.get_paginator("query").paginate(
            TableName=self._table,
            KeyConditionExpression="mandateId = :m AND begins_with(sk, :p)",
            ExpressionAttributeValues={":m": {"S": mandate_id}, ":p": {"S": "spend#"}},
            ConsistentRead=True,
        )
        for page in pages:
            for it in page["Items"]:
                out.append(
                    LedgerEntry(
                        ts=datetime.fromisoformat(it["ts"]["S"]),
                        amount=int(it["amountCentavos"]["N"]),
                        state=SpendState(it["state"]["S"]),
                    )
                )
        return out

    def _spend(self, mandate_id: str, spend_id: str) -> dict[str, Any] | None:
        res = self._db.get_item(
            TableName=self._table, Key=self._key(mandate_id, f"spend#{spend_id}"), ConsistentRead=True
        )
        item: dict[str, Any] | None = res.get("Item")
        return item

    def _transact(self, items: list[dict[str, Any]]) -> list[str] | None:
        """Run the transaction; None on success, else the per-item cancellation codes. Retries conflicts."""
        for attempt in range(_ATTEMPTS):
            try:
                self._db.transact_write_items(TransactItems=items)
                return None
            except self._db.exceptions.TransactionCanceledException as e:
                codes = [r.get("Code", "None") for r in e.response.get("CancellationReasons", [])]
                if "ConditionalCheckFailed" in codes or "TransactionConflict" not in codes:
                    return codes
            self._sleep(random.uniform(0, 0.02 * 2**attempt))  # noqa: S311 (jitter, not crypto)
        raise RuntimeError("spend transaction kept conflicting; retry the request")

    def reserve(
        self, mandate: Mandate, spend_id: str, merchant: str, amount: int, now: datetime, expires_at: datetime
    ) -> Decision:
        _check_amount(amount)
        keys = period_keys(now, mandate.timezone)
        items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        **self._key(mandate.id, f"spend#{spend_id}"),
                        "ts": {"S": now.isoformat()},
                        "merchant": {"S": merchant},
                        "amountCentavos": {"N": str(amount)},
                        "state": {"S": SpendState.RESERVED.value},
                        "expiresAt": {"S": expires_at.isoformat()},
                        "periods": {"L": [{"S": keys[p]} for p in Period]},
                    },
                    "ConditionExpression": "attribute_not_exists(sk)",
                }
            }
        ]
        for p in Period:
            update: dict[str, Any] = {
                "TableName": self._table,
                "Key": self._key(mandate.id, f"cap#{keys[p]}"),
                "UpdateExpression": "ADD used :a",
                "ExpressionAttributeValues": {":a": {"N": str(amount)}},
            }
            # Counted even for uncapped periods, so a later cap edit sees the real usage.
            cap = mandate.limits.cap(p)
            if cap is not None:
                if amount > cap:
                    return Decision(allow=False, reason=OVER_PERIOD[p])
                update["ConditionExpression"] = "attribute_not_exists(used) OR used <= :room"
                update["ExpressionAttributeValues"][":room"] = {"N": str(cap - amount)}
            items.append({"Update": update})

        codes = self._transact(items)
        if codes is None:
            return _ALLOW
        if codes and codes[0] == "ConditionalCheckFailed":  # spend id already exists: maybe a retry
            e = self._spend(mandate.id, spend_id)
            if e is None:  # deleted between the two calls; never happens in normal operation
                raise RuntimeError("spend reservation cancelled and the spend row is gone")
            state, stored = SpendState(e["state"]["S"]), int(e["amountCentavos"]["N"])
            return _same_retry(state, stored, e["merchant"]["S"], amount, merchant)
        for p, code in zip(Period, codes[1:], strict=False):
            if code == "ConditionalCheckFailed":
                return Decision(allow=False, reason=OVER_PERIOD[p])
        raise RuntimeError(f"spend reservation cancelled: {codes}")

    def confirm(self, mandate_id: str, spend_id: str) -> None:
        try:
            self._db.update_item(
                TableName=self._table,
                Key=self._key(mandate_id, f"spend#{spend_id}"),
                UpdateExpression="SET #s = :c",
                ConditionExpression="#s IN (:r, :c)",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={
                    ":c": {"S": SpendState.CONFIRMED.value},
                    ":r": {"S": SpendState.RESERVED.value},
                },
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            if self._spend(mandate_id, spend_id) is None:
                raise SpendNotFoundError(spend_id) from None
            raise SpendStateError("cannot confirm a released spend") from None

    def release(self, mandate_id: str, spend_id: str) -> None:
        for attempt in range(_RELEASE_ATTEMPTS):
            item = self._spend(mandate_id, spend_id)
            if item is None:
                raise SpendNotFoundError(spend_id)
            state = SpendState(item["state"]["S"])
            if state is SpendState.CONFIRMED:
                raise SpendStateError("cannot release a confirmed spend")
            if state is SpendState.RELEASED:
                return
            codes = self._transact(self._release_items(mandate_id, spend_id, item))
            if codes is None:
                return
            if not codes or codes[0] != "ConditionalCheckFailed":
                raise RuntimeError(f"spend release cancelled: {codes}")
            # The spend's state changed under us (a concurrent confirm/release): re-read and decide again.
            self._sleep(random.uniform(0, 0.02 * 2**attempt))  # noqa: S311 (jitter, not crypto)
        raise RuntimeError("spend release kept racing; retry the request")

    def _release_items(self, mandate_id: str, spend_id: str, item: dict[str, Any]) -> list[dict[str, Any]]:
        neg = {"N": str(-int(item["amountCentavos"]["N"]))}
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": self._key(mandate_id, f"spend#{spend_id}"),
                    "UpdateExpression": "SET #s = :rel",
                    "ConditionExpression": "#s = :r",
                    "ExpressionAttributeNames": {"#s": "state"},
                    "ExpressionAttributeValues": {
                        ":rel": {"S": SpendState.RELEASED.value},
                        ":r": {"S": SpendState.RESERVED.value},
                    },
                }
            }
        ]
        for key in item["periods"]["L"]:
            items.append(
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": self._key(mandate_id, f"cap#{key['S']}"),
                        "UpdateExpression": "ADD used :a",
                        "ExpressionAttributeValues": {":a": neg},
                    }
                }
            )
        return items
