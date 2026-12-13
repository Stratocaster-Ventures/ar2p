"""DynamoDB implementations of the stores in `stores.py` (tables: `infra/ar2p_infra/platform_stack.py`).

Every write that decides something is conditional: checkout records on `version`, store requests through an
"active" pointer item, rate-limit counters on `n < limit`. `client` is a boto3 DynamoDB client.
"""

import json
from datetime import datetime, timedelta
from typing import Any

from ar2p_mcp.stores import (
    CheckoutRecord,
    MandateRecord,
    MerchantRecord,
    StoreRequest,
    StoreRequestStatus,
)

CHECKOUT_TTL = timedelta(days=30)


def _ttl(at: datetime) -> dict[str, str]:
    return {"N": str(int(at.timestamp()))}


class DynamoMerchants:
    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    @staticmethod
    def _rec(it: dict[str, Any]) -> MerchantRecord:
        return MerchantRecord(
            id=it["merchantId"]["S"],
            name=it["name"]["S"],
            ucp_endpoint=it["ucpEndpoint"]["S"],
            profile_url=it["profileUrl"]["S"],
            url=it.get("url", {}).get("S"),
            verified=it.get("verified", {}).get("BOOL", False),
        )

    def list(self) -> list[MerchantRecord]:
        # shortcut: Scan; the registry is a handful of stores. Paginate/cache once it grows past ~100.
        out: list[MerchantRecord] = []
        for page in self._db.get_paginator("scan").paginate(TableName=self._t):
            out += [self._rec(it) for it in page["Items"]]
        return sorted(out, key=lambda r: r.name)

    def get(self, merchant_id: str) -> MerchantRecord | None:
        it = self._db.get_item(TableName=self._t, Key={"merchantId": {"S": merchant_id}}).get("Item")
        return None if it is None else self._rec(it)

    def put(self, rec: MerchantRecord) -> None:
        item: dict[str, Any] = {
            "merchantId": {"S": rec.id},
            "handlerId": {"S": rec.id},
            "name": {"S": rec.name},
            "ucpEndpoint": {"S": rec.ucp_endpoint},
            "profileUrl": {"S": rec.profile_url},
            "verified": {"BOOL": rec.verified},
        }
        if rec.url:
            item["url"] = {"S": rec.url}
        self._db.put_item(TableName=self._t, Item=item)


class DynamoMandates:
    """Read side of `Mandates` (GSI `byCodePrefix`). `put` exists for seeding local runs and tests."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    def by_prefix(self, prefix: str) -> list[MandateRecord]:
        res = self._db.query(
            TableName=self._t,
            IndexName="byCodePrefix",
            KeyConditionExpression="codePrefix = :p",
            ExpressionAttributeValues={":p": {"S": prefix}},
            Limit=5,  # a 4-char prefix rarely collides; never run Argon2 on an unbounded list
        )
        keys = [{"mandateId": it["mandateId"]} for it in res["Items"]]
        # The GSI may project only keys and lags writes: read each row from the table itself.
        rows = [self._db.get_item(TableName=self._t, Key=k, ConsistentRead=True).get("Item") for k in keys]
        return [self._rec(it) for it in rows if it]

    def get(self, mandate_id: str) -> MandateRecord | None:
        it = self._db.get_item(TableName=self._t, Key={"mandateId": {"S": mandate_id}}, ConsistentRead=True)
        return self._rec(it["Item"]) if "Item" in it else None

    @staticmethod
    def _rec(it: dict[str, Any]) -> MandateRecord:
        return MandateRecord(
            mandate_id=it["mandateId"]["S"],
            code_prefix=it["codePrefix"]["S"],
            code_hash=it["codeHash"]["S"],
            phone_enc=bytes(it["phoneEnc"]["B"]),
            status=it["status"]["S"],
            rules=json.loads(it["rules"]["S"]),
            version=int(it["version"]["N"]),
        )

    def put(self, rec: MandateRecord) -> None:
        self._db.put_item(
            TableName=self._t,
            Item={
                "mandateId": {"S": rec.mandate_id},
                "codePrefix": {"S": rec.code_prefix},
                "codeHash": {"S": rec.code_hash},
                "phoneEnc": {"B": rec.phone_enc},
                "status": {"S": rec.status},
                "rules": {"S": json.dumps(rec.rules)},
                "version": {"N": str(rec.version)},
            },
        )


class DynamoCheckouts:
    """`AgentCheckouts`: the record as JSON in `doc`, plus `version` for the conditional write."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    def _item(self, rec: CheckoutRecord) -> dict[str, Any]:
        return {
            "checkoutId": {"S": rec.checkout_id},
            "doc": {"S": rec.model_dump_json()},
            "version": {"N": str(rec.version)},
            "state": {"S": rec.state.value},
            "ttl": _ttl(rec.created_at + CHECKOUT_TTL),
        } | ({"mandateId": {"S": rec.mandate_id}} if rec.mandate_id else {})  # sparse GSI byMandate

    def create(self, rec: CheckoutRecord) -> bool:
        try:
            self._db.put_item(
                TableName=self._t,
                Item=self._item(rec),
                ConditionExpression="attribute_not_exists(checkoutId)",
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def get(self, checkout_id: str) -> CheckoutRecord | None:
        it = self._db.get_item(
            TableName=self._t, Key={"checkoutId": {"S": checkout_id}}, ConsistentRead=True
        ).get("Item")
        return None if it is None else CheckoutRecord.model_validate_json(it["doc"]["S"])

    def live_for_mandate(self, mandate_id: str) -> list[CheckoutRecord]:
        res = self._db.query(
            TableName=self._t,
            IndexName="byMandate",
            KeyConditionExpression="mandateId = :m",
            FilterExpression="#s IN (:p, :a)",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={
                ":m": {"S": mandate_id},
                ":p": {"S": "PAYING"},
                ":a": {"S": "AWAITING"},
            },
        )
        return [CheckoutRecord.model_validate_json(it["doc"]["S"]) for it in res["Items"]]

    def save(self, rec: CheckoutRecord) -> CheckoutRecord | None:
        new = rec.model_copy(update={"version": rec.version + 1})
        try:
            self._db.put_item(
                TableName=self._t,
                Item=self._item(new),
                ConditionExpression="version = :v",
                ExpressionAttributeValues={":v": {"N": str(rec.version)}},
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return None
        return new


def _pointer(mandate_id: str, store_id: str) -> dict[str, Any]:
    # Lives in the same table, without mandateId/createdAt, so the byMandate GSI stays requests-only.
    return {"requestId": {"S": f"active#{mandate_id}#{store_id}"}}


class DynamoStoreRequests:
    """`StoreRequests` (architecture §6). Idempotent per (mandate, store) through a pointer item that one
    transaction writes together with the request; the mandate web owns later status changes."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    @staticmethod
    def _rec(it: dict[str, Any]) -> StoreRequest:
        return StoreRequest(
            request_id=it["requestId"]["S"],
            mandate_id=it["mandateId"]["S"],
            store_id=it["storeId"]["S"],
            store_name=it["storeName"]["S"],
            status=StoreRequestStatus(it["status"]["S"]),
            push_count=int(it.get("pushCount", {"N": "0"})["N"]),
            created_at=datetime.fromisoformat(it["createdAt"]["S"]),
            expires_at=datetime.fromisoformat(it["expiresAt"]["S"]),
        )

    def _get(self, key: dict[str, Any]) -> dict[str, Any] | None:
        item: dict[str, Any] | None = self._db.get_item(TableName=self._t, Key=key, ConsistentRead=True).get(
            "Item"
        )
        return item

    def _current(self, mandate_id: str, store_id: str) -> tuple[str | None, StoreRequest | None]:
        ptr = self._get(_pointer(mandate_id, store_id))
        if ptr is None:
            return None, None
        rid = ptr["current"]["S"]
        it = self._get({"requestId": {"S": rid}})
        return rid, None if it is None else self._rec(it)

    def active(self, mandate_id: str, store_id: str, now: datetime) -> StoreRequest | None:
        _, req = self._current(mandate_id, store_id)
        return req if req is not None and req.active(now) else None

    def create(self, req: StoreRequest, now: datetime) -> StoreRequest:
        old_id, old = self._current(req.mandate_id, req.store_id)
        if old is not None and old.active(now):
            return old
        cond: dict[str, Any] = (
            {"ConditionExpression": "attribute_not_exists(requestId)"}
            if old_id is None
            else {"ConditionExpression": "#c = :old", "ExpressionAttributeValues": {":old": {"S": old_id}}}
        )
        if old_id is not None:
            cond["ExpressionAttributeNames"] = {"#c": "current"}
        ttl = _ttl(req.expires_at + timedelta(days=7))
        items = [
            {
                "Put": {
                    "TableName": self._t,
                    "Item": {
                        **_pointer(req.mandate_id, req.store_id),
                        "current": {"S": req.request_id},
                        "ttl": ttl,  # expires with the request it points to, so pointers don't pile up
                    },
                    **cond,
                }
            },
            {
                "Put": {
                    "TableName": self._t,
                    "Item": {
                        "requestId": {"S": req.request_id},
                        "mandateId": {"S": req.mandate_id},
                        "storeId": {"S": req.store_id},
                        "storeName": {"S": req.store_name},
                        "status": {"S": req.status.value},
                        "pushCount": {"N": str(req.push_count)},
                        "createdAt": {"S": req.created_at.isoformat()},
                        "expiresAt": {"S": req.expires_at.isoformat()},
                        "ttl": ttl,
                    },
                    "ConditionExpression": "attribute_not_exists(requestId)",
                }
            },
        ]
        try:
            self._db.transact_write_items(TransactItems=items)
        except self._db.exceptions.TransactionCanceledException:
            # A concurrent call won: return its request.
            if (won := self.active(req.mandate_id, req.store_id, now)) is not None:
                return won
            raise
        return req

    def get(self, request_id: str) -> StoreRequest | None:
        it = self._get({"requestId": {"S": request_id}})
        return None if it is None or "mandateId" not in it else self._rec(it)

    def transition(
        self, cur: StoreRequest, status: StoreRequestStatus, push_count: int
    ) -> StoreRequest | None:
        """Mandate web: write `status`/`push_count` only if the row still has `cur`'s; else None."""
        try:
            self._db.update_item(
                TableName=self._t,
                Key={"requestId": {"S": cur.request_id}},
                UpdateExpression="SET #s = :s, pushCount = :n",
                ConditionExpression="#s = :cs AND pushCount = :cn",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": {"S": status.value},
                    ":n": {"N": str(push_count)},
                    ":cs": {"S": cur.status.value},
                    ":cn": {"N": str(cur.push_count)},
                },
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return None
        return cur.model_copy(update={"status": status, "push_count": push_count})

    def for_mandate(self, mandate_id: str) -> list[StoreRequest]:
        res = self._db.query(
            TableName=self._t,
            IndexName="byMandate",
            KeyConditionExpression="mandateId = :m",
            ExpressionAttributeValues={":m": {"S": mandate_id}},
            Limit=50,
        )
        return [self._rec(it) for it in res["Items"]]


class DynamoLimiter:
    """`RateLimits`: one counter item per key (the caller puts the window in the key), expired by TTL."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    def count(self, key: str, now: datetime) -> int:
        it = self._db.get_item(TableName=self._t, Key={"key": {"S": key}}, ConsistentRead=True).get("Item")
        if it is None or int(it["ttl"]["N"]) <= int(now.timestamp()):  # TTL deletion lags; check ourselves
            return 0
        return int(it["n"]["N"])

    def hit(self, key: str, limit: int, ttl: timedelta, now: datetime) -> bool:
        ts = str(int(now.timestamp()))
        try:
            self._db.update_item(
                TableName=self._t,
                Key={"key": {"S": key}},
                UpdateExpression="SET n = if_not_exists(n, :zero) + :one, #t = if_not_exists(#t, :ttl)",
                ConditionExpression="attribute_not_exists(n) OR (n < :limit AND #t > :now)",
                ExpressionAttributeNames={"#t": "ttl"},
                ExpressionAttributeValues={
                    ":zero": {"N": "0"},
                    ":one": {"N": "1"},
                    ":limit": {"N": str(limit)},
                    ":ttl": _ttl(now + ttl),
                    ":now": {"N": ts},
                },
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            # A stale counter (TTL not yet swept) must not block forever: reset it if its window passed.
            try:
                self._db.put_item(
                    TableName=self._t,
                    Item={"key": {"S": key}, "n": {"N": "1"}, "ttl": _ttl(now + ttl)},
                    ConditionExpression="#t <= :now",
                    ExpressionAttributeNames={"#t": "ttl"},
                    ExpressionAttributeValues={":now": {"N": ts}},
                )
            except self._db.exceptions.ConditionalCheckFailedException:
                return False
        return True


class DynamoGrants:
    """`OAuthGrants` (pk `pk`, TTL `ttl`). TTL deletion lags up to days, so every read checks `ttl` itself.

    Single use is a conditional write: `take` deletes only a live row, `mark_used` flags it only once."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    def put(self, key: str, doc: dict[str, Any], expires_at: int | None) -> None:
        item: dict[str, Any] = {"pk": {"S": key}, "doc": {"S": json.dumps(doc)}}
        if expires_at is not None:
            item["ttl"] = {"N": str(expires_at)}
        self._db.put_item(TableName=self._t, Item=item)

    _LIVE = "attribute_exists(pk) AND (attribute_not_exists(#t) OR #t > :now)"

    def get(self, key: str, now: float) -> dict[str, Any] | None:
        it = self._db.get_item(TableName=self._t, Key={"pk": {"S": key}}, ConsistentRead=True).get("Item")
        if it is None or ("ttl" in it and int(it["ttl"]["N"]) <= now):
            return None
        doc: dict[str, Any] = json.loads(it["doc"]["S"])
        return doc | ({"used": True} if it.get("used", {}).get("BOOL") else {})

    def take(self, key: str, now: float) -> dict[str, Any] | None:
        try:
            res = self._db.delete_item(
                TableName=self._t,
                Key={"pk": {"S": key}},
                ConditionExpression=self._LIVE,
                ExpressionAttributeNames={"#t": "ttl"},
                ExpressionAttributeValues={":now": {"N": str(int(now))}},
                ReturnValues="ALL_OLD",
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return None
        doc: dict[str, Any] = json.loads(res["Attributes"]["doc"]["S"])
        return doc

    def mark_used(self, key: str, now: float) -> bool:
        try:
            self._db.update_item(
                TableName=self._t,
                Key={"pk": {"S": key}},
                UpdateExpression="SET #u = :y",
                ConditionExpression=self._LIVE + " AND attribute_not_exists(#u)",
                ExpressionAttributeNames={"#t": "ttl", "#u": "used"},
                ExpressionAttributeValues={":now": {"N": str(int(now))}, ":y": {"BOOL": True}},
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return False
        return True
