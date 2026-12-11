"""Pey webhooks: Standard Webhooks verification, typed payment events, and dedupe by `webhook-id`.

Fields come only from docs/reference/pey-api.md §7. The payer's `clabe`, `bankCode` and `accountType` inside
`metadata` are deliberately not modelled (payer PII: never stored or logged), so pydantic drops them on parse.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

logger = logging.getLogger(__name__)

EVENTS_TTL_SECONDS = 7 * 24 * 3600  # ARCHITECTURE §5: webhook dedupe rows live 7 days
LEASE_SECONDS = 60  # a crashed handler's claim expires after this, so a redelivery can take over


class WebhookError(Exception):
    """The request is not a valid Pey webhook. Answer 4xx; never mark anything paid."""


class PaymentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    description: str | None = None
    trackingKey: str | None = None  # Banxico tracking key, for CEP lookup
    externalMetadata: dict[str, str] = Field(default_factory=dict)  # our metadata, values as strings


class _PaymentReceived(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount: Decimal
    apiKeyId: str
    transactionId: str
    datePaid: int
    concept: str | None = None
    numRef: str | None = None
    bankAccountId: str | None = None  # only present if we sent one, and we never do
    metadata: PaymentMetadata = Field(default_factory=PaymentMetadata)


class PnPaymentReceived(_PaymentReceived):
    type: Literal["codi.pn.payment_received"]


class QrPaymentReceived(_PaymentReceived):
    type: Literal["codi.qr.payment_received"]
    codiQrId: str  # the QR's IDC; every payment of one QR sends its own event


PaymentReceived = PnPaymentReceived | QrPaymentReceived
_payment_adapter: TypeAdapter[PaymentReceived] = TypeAdapter(
    Annotated[PaymentReceived, Field(discriminator="type")]
)
_HANDLED_TYPES = {"codi.pn.payment_received", "codi.qr.payment_received"}


@dataclass(frozen=True)
class VerifiedWebhook:
    webhook_id: str
    event: PaymentReceived | None  # None: signed by Pey, but a type we don't handle (ack it and move on)


def verify_and_parse(secret: str, body: bytes, headers: Mapping[str, str]) -> VerifiedWebhook:
    """Verify a Pey webhook signature over the raw body, then parse it.

    Raises WebhookError on a bad signature, stale timestamp, missing headers, or a malformed handled event.
    """
    lowered = {k.lower(): v for k, v in headers.items()}
    webhook_id = lowered.get("webhook-id", "")
    try:
        Webhook(secret).verify(body, lowered, json_parse=False)
    except WebhookVerificationError as exc:
        logger.warning(
            "Pey webhook signature rejected",
            extra={"event": "webhook.signature_invalid", "webhookId": webhook_id, "reason": str(exc)},
        )
        raise WebhookError("invalid webhook signature") from exc
    try:
        # parse_float=Decimal: amounts never pass through float (pydantic's JSON parser would use f64).
        data = json.loads(body, parse_float=Decimal)
        event_type = data.get("type") if isinstance(data, dict) else None
        if event_type not in _HANDLED_TYPES:
            logger.info(
                "Unhandled Pey webhook type", extra={"event": "webhook.ignored", "webhookId": webhook_id}
            )
            return VerifiedWebhook(webhook_id, None)
        return VerifiedWebhook(webhook_id, _payment_adapter.validate_python(data))
    except (ValueError, ValidationError) as exc:  # json.JSONDecodeError is a ValueError
        raise WebhookError("malformed Pey webhook payload") from exc


class Claim(StrEnum):
    ACQUIRED = "acquired"  # this caller owns the event until the lease ends
    DONE = "done"  # already processed: ack the duplicate with 2xx
    IN_FLIGHT = "in_flight"  # another handler holds a live lease: answer retryable so Pey redelivers


class Outcome(StrEnum):
    PROCESSED = "processed"  # 2xx
    DUPLICATE = "duplicate"  # 2xx
    IN_FLIGHT = "in_flight"  # retryable (e.g. 409/503) so Pey redelivers after the lease


class DedupeStore(Protocol):
    def claim(self, key: str) -> Claim:
        """Take `key` as PROCESSING with a lease, or reclaim it if a previous lease expired."""
        ...

    def complete(self, key: str) -> None:
        """Mark `key` DONE; later deliveries are duplicates."""
        ...

    def release(self, key: str) -> None:
        """Drop a PROCESSING claim so a redelivery is processed at once (used when the effect failed)."""
        ...


class InMemoryDedupeStore:
    """For tests and local runs. Not shared across processes."""

    def __init__(self, lease_seconds: float = LEASE_SECONDS, clock: Callable[[], float] = time.time) -> None:
        self._lease, self._clock = lease_seconds, clock
        self._rows: dict[str, tuple[str, float]] = {}  # key -> (state, leaseUntil)

    def claim(self, key: str) -> Claim:
        now = self._clock()
        row = self._rows.get(key)
        if row is not None:
            state, lease_until = row
            if state == "DONE":
                return Claim.DONE
            if lease_until >= now:
                return Claim.IN_FLIGHT
        self._rows[key] = ("PROCESSING", now + self._lease)
        return Claim.ACQUIRED

    def complete(self, key: str) -> None:
        self._rows[key] = ("DONE", 0)

    def release(self, key: str) -> None:
        if self._rows.get(key, ("",))[0] == "PROCESSING":
            del self._rows[key]


class DynamoDedupeStore:
    """`Events` table (ARCHITECTURE §7.1): PK `eventKey`, plus `state`, `leaseUntil`, `receivedAt`, `ttl`.

    `client` is a boto3 DynamoDB client; boto3 isn't a dependency of `ar2p` (Lambda ships it).
    """

    def __init__(
        self,
        client: Any,
        table_name: str,
        ttl_seconds: int = EVENTS_TTL_SECONDS,
        lease_seconds: int = LEASE_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client, self._table = client, table_name
        self._ttl, self._lease, self._clock = ttl_seconds, lease_seconds, clock

    def claim(self, key: str) -> Claim:
        now = int(self._clock())
        try:
            # One conditional write covers both a first claim and reclaiming an expired lease.
            self._client.put_item(
                TableName=self._table,
                Item={
                    "eventKey": {"S": key},
                    "state": {"S": "PROCESSING"},
                    "leaseUntil": {"N": str(now + self._lease)},
                    "receivedAt": {"N": str(now)},
                    "ttl": {"N": str(now + self._ttl)},
                },
                ConditionExpression=(
                    "attribute_not_exists(eventKey) OR (#s = :processing AND leaseUntil < :now)"
                ),
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":processing": {"S": "PROCESSING"}, ":now": {"N": str(now)}},
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            item = self._client.get_item(
                TableName=self._table, Key={"eventKey": {"S": key}}, ConsistentRead=True
            ).get("Item")
            # Row vanished between the two calls (a release): retryable is the safe answer.
            return Claim.DONE if item and item["state"]["S"] == "DONE" else Claim.IN_FLIGHT
        return Claim.ACQUIRED

    def complete(self, key: str) -> None:
        self._client.update_item(
            TableName=self._table,
            Key={"eventKey": {"S": key}},
            UpdateExpression="SET #s = :done REMOVE leaseUntil",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":done": {"S": "DONE"}},
        )

    def release(self, key: str) -> None:
        # Already DONE or gone: nothing to release.
        with contextlib.suppress(self._client.exceptions.ConditionalCheckFailedException):
            self._client.delete_item(
                TableName=self._table,
                Key={"eventKey": {"S": key}},
                ConditionExpression="#s = :processing",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":processing": {"S": "PROCESSING"}},
            )


def process_once(store: DedupeStore, webhook_id: str, effect: Callable[[], None]) -> Outcome:
    """Run `effect` at most once per Pey `webhook-id` while its lease holds.

    PROCESSED and DUPLICATE mean answer 2xx; IN_FLIGHT means answer a retryable status so Pey redelivers.
    If `effect` raises, the claim is released (a failed release is logged; lease expiry recovers it) and
    the error propagates. This is at-least-once, not exactly-once: an effect that partly succeeded, a crash,
    or a failed `complete` leads to a redelivery that runs `effect` again. The downstream consumer must
    therefore apply effects with conditional (state + version) updates, so a second run is a no-op.
    """
    key = f"pey#{webhook_id}"
    claim = store.claim(key)
    if claim is Claim.DONE:
        logger.warning("Duplicate Pey webhook", extra={"event": "webhook.duplicate", "webhookId": webhook_id})
        return Outcome.DUPLICATE
    if claim is Claim.IN_FLIGHT:
        logger.warning("Pey webhook in flight", extra={"event": "webhook.in_flight", "webhookId": webhook_id})
        return Outcome.IN_FLIGHT
    try:
        effect()
    except Exception:
        try:
            store.release(key)
        except Exception:
            logger.exception(
                "Releasing webhook claim failed",
                extra={"event": "webhook.release_failed", "webhookId": webhook_id},
            )
        raise
    store.complete(key)
    return Outcome.PROCESSED
