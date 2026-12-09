"""The Pey simulator (TEST DOUBLE) on AWS Lambda, for a non-prod stage (ADR 010). Never Pey, never money.

Same routes and knobs as the local server (`server.dispatch`). One function serves two tenants by path prefix,
`/platform/…` and `/store/…`, one per Pey key it stands in for; each signs its webhooks with that key's
secret (Secrets Manager, read at cold start, never logged). State lives in DynamoDB; "pays after N s" is an
SQS message with `DelaySeconds` that comes back to this function, which marks the transaction paid and posts
the webhook. A failed delivery raises, so SQS retries (same webhook-id each time) and then dead-letters.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import time
from collections.abc import Mapping
from functools import cache
from typing import Any

from pey_sim.server import Config, Schedule, Simulator, dispatch, paid_fields

logging.getLogger("pey_sim").setLevel(logging.INFO)  # Lambda's root logger defaults to WARNING
TENANTS = ("platform", "store")
TTL_SECONDS = 7 * 24 * 3600  # demo state only; DynamoDB TTL clears it


class DynamoStore:
    """`server.Store` on one DynamoDB table (pk `id`, TTL `ttl`) shared by the tenants; rows carry their
    tenant and a tenant only sees its own, like two Pey keys. `table` is a boto3 Table resource."""

    def __init__(self, table: Any, tenant: str) -> None:
        self._t, self._tenant = table, tenant
        self._conflict = table.meta.client.exceptions.ConditionalCheckFailedException

    @staticmethod
    def _load(item: dict[str, Any]) -> dict[str, Any]:
        # DynamoDB returns every number as Decimal; only `amount` stays one.
        for k in ("seq", "dateCreated", "datePaid"):
            if item.get(k) is not None:
                item[k] = int(item[k])
        return item

    def add(self, txn: dict[str, Any]) -> None:
        txn["seq"] = time.time_ns()
        self._t.put_item(Item={**txn, "tenant": self._tenant, "ttl": int(time.time()) + TTL_SECONDS})

    def get(self, txn_id: str) -> dict[str, Any] | None:
        item = self._t.get_item(Key={"id": txn_id}, ConsistentRead=True).get("Item")
        return self._load(item) if item and item.get("tenant") == self._tenant else None

    def newest_first(self) -> list[dict[str, Any]]:
        # shortcut: a full scan; fine for a demo table that TTL keeps small. A GSI if it ever grows.
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "FilterExpression": "tenant = :t",
            "ExpressionAttributeValues": {":t": self._tenant},
            "ConsistentRead": True,
        }
        while True:
            page = self._t.scan(**kwargs)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return sorted((self._load(i) for i in items), key=lambda t: t["seq"], reverse=True)

    def mark_paid(self, txn_id: str) -> dict[str, Any]:
        paid = paid_fields()
        try:
            out = self._t.update_item(
                Key={"id": txn_id},
                UpdateExpression="SET #s = :paid, datePaid = :d, trackingKey = :k",
                ConditionExpression="#s = :pending AND tenant = :t",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":paid": "PAID",
                    ":pending": "PENDING",
                    ":d": paid["datePaid"],
                    ":k": paid["trackingKey"],
                    ":t": self._tenant,
                },
                ReturnValues="ALL_NEW",
            )
            return self._load(out["Attributes"])
        except self._conflict:  # already paid (an SQS redelivery): keep the first datePaid and trackingKey
            txn = self.get(txn_id)
            if txn is None:
                raise KeyError(txn_id) from None
            return txn

    def first_request(self, phone: str) -> bool:
        # No `tenant` attribute, so the marker never shows up in newest_first.
        try:
            self._t.put_item(
                Item={"id": f"slow#{self._tenant}#{phone}", "ttl": int(time.time()) + TTL_SECONDS},
                ConditionExpression="attribute_not_exists(id)",
            )
            return True
        except self._conflict:
            return False


def sqs_schedule(sqs: Any, queue_url: str, tenant: str) -> Schedule:
    def schedule(txn_id: str, event_type: str, send_webhook: bool, delay: float) -> None:
        body = {"tenant": tenant, "txnId": txn_id, "eventType": event_type, "sendWebhook": send_webhook}
        delay_s = min(900, max(0, round(delay)))  # SQS's DelaySeconds range
        sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(body), DelaySeconds=delay_s)

    return schedule


def check_secret(secret: str, tenant: str) -> str:
    """A Standard Webhooks secret, or a clear error that never shows the value (an unseeded store secret)."""
    try:
        ok = secret.startswith("whsec_") and len(base64.b64decode(secret[6:], validate=True)) >= 16
    except binascii.Error:
        ok = False
    if not ok:
        raise RuntimeError(f"the {tenant} webhook secret is not whsec_ + base64; seed it (runbook, ADR 010)")
    return secret


def http_response(sims: Mapping[str, Simulator], event: dict[str, Any]) -> dict[str, Any]:
    """API Gateway HTTP API (payload 2.0) → `dispatch` under the tenant named by the first path segment."""
    tenant, _, rest = event["rawPath"].lstrip("/").partition("/")
    sim = sims.get(tenant)
    if sim is None:
        status, payload = 404, {"error": {"message": "Route not found", "type": "NOT_FOUND"}}
    else:
        target = "/" + rest + (f"?{event['rawQueryString']}" if event.get("rawQueryString") else "")
        raw = event.get("body") or ""
        body = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
        auth = (event.get("headers") or {}).get("authorization", "")
        method = event["requestContext"]["http"]["method"]
        status, payload, after = dispatch(sim, method, target, auth, body)
        if after:
            # shortcut: Lambda can't act after it responds, so knob 0007's two redeliveries land before the
            # create response instead of after it. Still duplicates, still out of order with the client.
            after()
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "x-pey-simulator": "true"},
        "body": json.dumps(payload),
    }


def consume(sims: Mapping[str, Simulator], event: dict[str, Any]) -> None:
    """SQS batch (size 1): pay, deliver, raise if the webhook didn't land so SQS retries."""
    for record in event["Records"]:
        msg = json.loads(record["body"])
        if not sims[msg["tenant"]].pay(msg["txnId"], msg["eventType"], send_webhook=msg["sendWebhook"]):
            raise RuntimeError(f"webhook for {msg['txnId']} not delivered; SQS will retry")


@cache
def _sims() -> dict[str, Simulator]:  # pragma: no cover - AWS wiring; the parts above are tested
    import boto3  # type: ignore[import-untyped]

    table = boto3.resource("dynamodb").Table(os.environ["PEY_SIM_TABLE"])
    sqs, secrets = boto3.client("sqs"), boto3.client("secretsmanager")
    sims = {}
    for tenant in TENANTS:
        arn = os.environ[f"PEY_SIM_{tenant.upper()}_SECRET_ARN"]
        secret = check_secret(secrets.get_secret_value(SecretId=arn)["SecretString"].strip(), tenant)
        config = Config(
            webhook_url=os.environ.get(f"PEY_SIM_{tenant.upper()}_HOOK_URL") or None,
            webhook_secret=secret,
            pay_after=float(os.environ.get("PEY_SIM_PAY_AFTER_SECONDS", "8")),
            slow_seconds=float(os.environ.get("PEY_SIM_SLOW_SECONDS", "15")),
        )
        schedule = sqs_schedule(sqs, os.environ["PEY_SIM_QUEUE_URL"], tenant)
        sims[tenant] = Simulator(config, DynamoStore(table, tenant), schedule)
    return sims


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any] | None:  # pragma: no cover
    if os.environ.get("STAGE") == "prod":  # synth refuses this too; a double must never serve prod
        raise RuntimeError("the Pey simulator never runs on prod")
    if "Records" in event:
        consume(_sims(), event)
        return None
    return http_response(_sims(), event)
