"""Pey webhooks: Standard Webhooks verification, typed payment events, and dedupe by `webhook-id`.

Fields come only from PEY_API.md §7. The payer's `clabe`, `bankCode` and `accountType` inside `metadata` are
deliberately not modelled (payer PII: never stored or logged), so pydantic drops them on parse.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

logger = logging.getLogger(__name__)

EVENTS_TTL_SECONDS = 7 * 24 * 3600  # ARCHITECTURE §5: webhook dedupe rows live 7 days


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
        event_type = TypeAdapter(dict[str, Any]).validate_json(body).get("type")
        if event_type not in _HANDLED_TYPES:
            logger.info(
                "Unhandled Pey webhook type", extra={"event": "webhook.ignored", "webhookId": webhook_id}
            )
            return VerifiedWebhook(webhook_id, None)
        # validate_json on the raw bytes keeps `amount` exact (no float round trip).
        return VerifiedWebhook(webhook_id, _payment_adapter.validate_json(body))
    except ValidationError as exc:
        raise WebhookError("malformed Pey webhook payload") from exc


class DedupeStore(Protocol):
    def claim(self, key: str) -> bool:
        """Record `key`; True only for the first caller."""
        ...

    def release(self, key: str) -> None:
        """Forget `key` so a redelivery is processed again (used when the effect failed)."""
        ...


class InMemoryDedupeStore:
    """For tests and local runs. Not shared across processes."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def claim(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen.add(key)
        return True

    def release(self, key: str) -> None:
        self._seen.discard(key)


class DynamoDedupeStore:
    """`Events` table (ARCHITECTURE §7.1): PK `eventKey`, plus `receivedAt` and a `ttl` attribute.

    `client` is a boto3 DynamoDB client; boto3 isn't a dependency of `ar2p` (Lambda ships it).
    """

    def __init__(self, client: Any, table_name: str, ttl_seconds: int = EVENTS_TTL_SECONDS) -> None:
        self._client = client
        self._table = table_name
        self._ttl = ttl_seconds

    def claim(self, key: str) -> bool:
        now = int(time.time())
        try:
            self._client.put_item(
                TableName=self._table,
                Item={
                    "eventKey": {"S": key},
                    "receivedAt": {"N": str(now)},
                    "ttl": {"N": str(now + self._ttl)},
                },
                ConditionExpression="attribute_not_exists(eventKey)",
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def release(self, key: str) -> None:
        self._client.delete_item(TableName=self._table, Key={"eventKey": {"S": key}})


def process_once(store: DedupeStore, webhook_id: str, effect: Callable[[], None]) -> bool:
    """Run `effect` once per Pey `webhook-id`. Returns False for a duplicate delivery.

    If `effect` raises, the claim is released so Pey's redelivery can try again.
    """
    key = f"pey#{webhook_id}"
    if not store.claim(key):
        logger.warning("Duplicate Pey webhook", extra={"event": "webhook.duplicate", "webhookId": webhook_id})
        return False
    try:
        effect()
    except Exception:
        store.release(key)
        raise
    return True
