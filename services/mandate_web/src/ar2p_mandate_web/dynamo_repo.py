"""DynamoDB versions of `repo.py` (tables: `infra/ar2p_infra/platform_stack.py`). Writes are conditional.

`Mandates` items carry the attributes `ar2p_mcp.dynamo.DynamoMandates` reads (`mandateId`, `codePrefix`,
`codeHash`, `phoneEnc`, `status`, `rules`, `version`) plus the web's own. `codePrefix` is absent until the
code is revealed, so a pending mandate is not in the `byCodePrefix` GSI and the MCP server never sees it.
"""

import json
from datetime import datetime, timedelta
from typing import Any

from ar2p_mandate_web.repo import Approval, AStatus, Kind, Status, WebMandate, num_ref
from ar2p_mcp.dynamo import DynamoMandates as McpMandates
from ar2p_mcp.stores import MandateRecord

APPROVAL_TTL = timedelta(days=30)
_COUNTER = "counter#numref"


def _s(v: str) -> dict[str, str]:
    return {"S": v}


class DynamoMandates:
    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table
        self._read = McpMandates(client, table)

    @staticmethod
    def _item(m: WebMandate) -> dict[str, Any]:
        item: dict[str, Any] = {
            "mandateId": _s(m.mandate_id),
            "status": _s(m.status.value),
            "rules": _s(json.dumps(m.rules)),
            "phoneEnc": {"B": m.phone_enc},
            "phoneMasked": _s(m.phone_masked),
            "ownerHash": _s(m.owner_hash),
            "createdAt": _s(m.created_at.isoformat()),
            "expiresAt": _s(str(m.rules["expires_at"])),
            "version": {"N": str(m.version)},
        }
        opt = {
            "codePrefix": m.code_prefix,
            "codeHash": m.code_hash,
            "jws": m.jws,
            "lastApproval": m.last_approval,
        }
        return item | {k: _s(v) for k, v in opt.items() if v is not None}

    @staticmethod
    def _rec(it: dict[str, Any]) -> WebMandate:
        def opt(k: str) -> str | None:
            return it[k]["S"] if k in it else None

        return WebMandate(
            mandate_id=it["mandateId"]["S"],
            status=Status(it["status"]["S"]),
            rules=json.loads(it["rules"]["S"]),
            phone_enc=bytes(it["phoneEnc"]["B"]),
            phone_masked=it["phoneMasked"]["S"],
            owner_hash=it["ownerHash"]["S"],
            created_at=datetime.fromisoformat(it["createdAt"]["S"]),
            version=int(it["version"]["N"]),
            code_prefix=opt("codePrefix"),
            code_hash=opt("codeHash"),
            jws=opt("jws"),
            last_approval=opt("lastApproval"),
        )

    def create(self, m: WebMandate) -> bool:
        try:
            self._db.put_item(
                TableName=self._t, Item=self._item(m), ConditionExpression="attribute_not_exists(mandateId)"
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def get(self, mandate_id: str) -> WebMandate | None:
        it = self._db.get_item(TableName=self._t, Key={"mandateId": _s(mandate_id)}, ConsistentRead=True)
        return None if "Item" not in it else self._rec(it["Item"])

    def save(self, m: WebMandate) -> WebMandate | None:
        new = m.model_copy(update={"version": m.version + 1})
        try:
            self._db.put_item(
                TableName=self._t,
                Item=self._item(new),
                ConditionExpression="version = :v",
                ExpressionAttributeValues={":v": {"N": str(m.version)}},
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return None
        return new

    def by_prefix(self, prefix: str) -> list[MandateRecord]:
        return self._read.by_prefix(prefix)

    def put(self, rec: MandateRecord) -> None:
        raise NotImplementedError("the mandate web writes through create/save")


class DynamoApprovals:
    """`Approvals`: the record as JSON in `doc`, plus `version` for the conditional write and a TTL."""

    def __init__(self, client: Any, table: str) -> None:
        self._db, self._t = client, table

    def _item(self, a: Approval) -> dict[str, Any]:
        return {
            "approvalId": _s(a.approval_id),
            "doc": _s(a.model_dump_json()),
            "version": {"N": str(a.version)},
            "ttl": {"N": str(int((a.created_at + APPROVAL_TTL).timestamp()))},
        }

    def create(self, a: Approval) -> bool:
        try:
            self._db.put_item(
                TableName=self._t, Item=self._item(a), ConditionExpression="attribute_not_exists(approvalId)"
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def get(self, approval_id: str) -> Approval | None:
        it = self._db.get_item(TableName=self._t, Key={"approvalId": _s(approval_id)}, ConsistentRead=True)
        if "Item" not in it or "doc" not in it["Item"]:
            return None
        return Approval.model_validate_json(it["Item"]["doc"]["S"])

    def save(self, a: Approval) -> Approval | None:
        new = a.model_copy(update={"version": a.version + 1})
        try:
            self._db.put_item(
                TableName=self._t,
                Item=self._item(new),
                ConditionExpression="version = :v",
                ExpressionAttributeValues={":v": {"N": str(a.version)}},
            )
        except self._db.exceptions.ConditionalCheckFailedException:
            return None
        return new

    def next_num_ref(self) -> str:
        res = self._db.update_item(
            TableName=self._t,
            Key={"approvalId": _s(_COUNTER)},
            UpdateExpression="ADD n :one",
            ExpressionAttributeValues={":one": {"N": "1"}},
            ReturnValues="UPDATED_NEW",
        )
        return num_ref(int(res["Attributes"]["n"]["N"]))


__all__ = ["AStatus", "DynamoApprovals", "DynamoMandates", "Kind"]
