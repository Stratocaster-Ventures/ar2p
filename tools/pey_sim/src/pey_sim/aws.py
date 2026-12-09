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
from collections.abc import Callable, Mapping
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


class TenantUnavailable(Exception):
    """A tenant the stage didn't configure, or whose secret isn't seeded. Only that tenant fails."""


def check_secret(secret: str, tenant: str) -> str:
    """A Standard Webhooks secret, or a clear error that never shows the value (an unseeded store secret)."""
    try:
        ok = secret.startswith("whsec_") and len(base64.b64decode(secret[6:], validate=True)) >= 16
    except binascii.Error:
        ok = False
    if not ok:
        raise TenantUnavailable(f"the {tenant} webhook secret is not whsec_ + base64; seed it (ADR 010)")
    return secret


SimFor = Callable[[str], Simulator]  # raises TenantUnavailable


def tenant_sims(env: Mapping[str, str], get_secret: Callable[[str], str], table: Any, sqs: Any) -> SimFor:
    """Build each tenant on first use, independently: an unseeded store secret never takes `/platform` down.
    A failed build isn't cached, so seeding the secret fixes the next request without a redeploy."""
    built: dict[str, Simulator] = {}

    def sim_for(tenant: str) -> Simulator:
        if tenant in built:
            return built[tenant]
        hook = env.get(f"PEY_SIM_{tenant.upper()}_HOOK_URL")
        if tenant not in TENANTS or not hook:  # no store hook URL: the stage has no store tenant
            raise TenantUnavailable(f"no {tenant!r} tenant on this simulator")
        config = Config(
            webhook_url=hook,
            webhook_secret=check_secret(
                get_secret(env[f"PEY_SIM_{tenant.upper()}_SECRET_ARN"]).strip(), tenant
            ),
            pay_after=float(env.get("PEY_SIM_PAY_AFTER_SECONDS", "8")),
            slow_seconds=float(env.get("PEY_SIM_SLOW_SECONDS", "15")),
            access_token=get_secret(env["PEY_SIM_TOKEN_SECRET_ARN"]).strip(),
        )
        schedule = sqs_schedule(sqs, env["PEY_SIM_QUEUE_URL"], tenant)
        built[tenant] = Simulator(config, DynamoStore(table, tenant), schedule)
        return built[tenant]

    return sim_for


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "x-pey-simulator": "true"},
        "body": json.dumps(payload),
    }


def http_response(sim_for: SimFor, event: dict[str, Any]) -> dict[str, Any]:
    """API Gateway HTTP API (payload 2.0) → `dispatch` under the tenant named by the first path segment."""
    tenant, _, rest = event["rawPath"].lstrip("/").partition("/")
    try:
        sim = sim_for(tenant)
    except TenantUnavailable as exc:
        return _response(503, {"error": {"message": str(exc), "type": "SIMULATOR_NOT_CONFIGURED"}})
    target = "/" + rest + (f"?{event['rawQueryString']}" if event.get("rawQueryString") else "")
    raw = event.get("body") or ""
    body = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
    auth = (event.get("headers") or {}).get("authorization", "")
    status, payload, after = dispatch(sim, event["requestContext"]["http"]["method"], target, auth, body)
    if after:
        # shortcut: Lambda can't act after it responds, so knob 0007's two redeliveries land before the
        # create response instead of after it. Still duplicates, still out of order with the client.
        after()
    return _response(status, payload)


def consume(sim_for: SimFor, event: dict[str, Any]) -> None:
    """SQS batch (size 1): pay, deliver, raise if the webhook didn't land so SQS retries."""
    for record in event["Records"]:
        msg = json.loads(record["body"])
        if not sim_for(msg["tenant"]).pay(msg["txnId"], msg["eventType"], send_webhook=msg["sendWebhook"]):
            raise RuntimeError(f"webhook for {msg['txnId']} not delivered; SQS will retry")


@cache
def _sim_for() -> SimFor:  # pragma: no cover - boto3 wiring; tenant_sims is tested
    import boto3  # type: ignore[import-untyped]

    secrets = boto3.client("secretsmanager")
    table = boto3.resource("dynamodb").Table(os.environ["PEY_SIM_TABLE"])

    def get_secret(arn: str) -> str:
        return str(secrets.get_secret_value(SecretId=arn)["SecretString"])

    return tenant_sims(os.environ, get_secret, table, boto3.client("sqs"))


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any] | None:  # pragma: no cover
    if os.environ.get("STAGE") == "prod":  # synth refuses this too; a double must never serve prod
        raise RuntimeError("the Pey simulator never runs on prod")
    if "Records" in event:
        consume(_sim_for(), event)
        return None
    return http_response(_sim_for(), event)
