import base64
import json
import os
import secrets
import socket
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from standardwebhooks.webhooks import Webhook

from ar2p.webhooks import (
    DynamoDedupeStore,
    InMemoryDedupeStore,
    Outcome,
    PnPaymentReceived,
    QrPaymentReceived,
    WebhookError,
    process_once,
    verify_and_parse,
)

PN_BODY = {
    "amount": 150.10,
    "apiKeyId": "01M3QMMR6X9CBVDY1SF3G8QWNW",
    "concept": "Tienda Demo Pedido 1042",
    "datePaid": 1790724758,
    "metadata": {
        "clabe": "000000000000000000",
        "bankCode": 40012,
        "accountType": 40,
        "description": "Tienda Demo Pedido 1042",
        "trackingKey": "0192191042",
        "externalMetadata": {"chargeId": "01CHARGE", "shop": "demo.myshopify.com", "ref": "1042"},
    },
    "numRef": "4567",
    "transactionId": "01M3QR5E7XHXMNZDEPFH3JAWS0",
    "type": "codi.pn.payment_received",
}


def new_secret() -> str:
    return "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()


def signed(secret: str, body: bytes, *, msg_id: str = "msg_1", at: datetime | None = None) -> dict[str, str]:
    at = at or datetime.now(tz=UTC)
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": str(int(at.timestamp())),
        "webhook-signature": Webhook(secret).sign(msg_id, at, body),
    }


def raw(payload: dict[str, object]) -> bytes:
    return json.dumps(payload).encode()


def test_valid_signature_parses_push_event_with_exact_amount() -> None:
    secret, body = new_secret(), raw(PN_BODY)
    result = verify_and_parse(secret, body, signed(secret, body))
    assert result.webhook_id == "msg_1"
    assert isinstance(result.event, PnPaymentReceived)
    assert result.event.amount == Decimal("150.10")
    assert result.event.metadata.externalMetadata["chargeId"] == "01CHARGE"
    assert result.event.metadata.trackingKey == "0192191042"


def test_payer_clabe_is_not_kept_on_the_model() -> None:
    secret, body = new_secret(), raw(PN_BODY)
    event = verify_and_parse(secret, body, signed(secret, body)).event
    assert event is not None
    assert "000000000000000000" not in event.model_dump_json()


def test_qr_event_parses_with_codi_qr_id() -> None:
    secret = new_secret()
    body = raw({**PN_BODY, "type": "codi.qr.payment_received", "codiQrId": "AB12CD34EF"})
    event = verify_and_parse(secret, body, signed(secret, body)).event
    assert isinstance(event, QrPaymentReceived)
    assert event.codiQrId == "AB12CD34EF"


def test_headers_are_case_insensitive() -> None:
    secret, body = new_secret(), raw(PN_BODY)
    headers = {k.title(): v for k, v in signed(secret, body).items()}
    assert verify_and_parse(secret, body, headers).event is not None


@pytest.mark.parametrize(
    "case",
    ["wrong_secret", "tampered_body", "old_timestamp", "future_timestamp", "missing_signature", "missing_id"],
)
def test_rejected_deliveries(case: str) -> None:
    secret, body = new_secret(), raw(PN_BODY)
    headers = signed(secret, body)
    if case == "wrong_secret":
        headers = signed(new_secret(), body)
    elif case == "tampered_body":
        body = raw({**PN_BODY, "amount": 1500.10})
    elif case == "old_timestamp":
        headers = signed(secret, body, at=datetime.now(tz=UTC) - timedelta(minutes=6))
    elif case == "future_timestamp":
        headers = signed(secret, body, at=datetime.now(tz=UTC) + timedelta(minutes=6))
    elif case == "missing_signature":
        del headers["webhook-signature"]
    elif case == "missing_id":
        del headers["webhook-id"]
    with pytest.raises(WebhookError):
        verify_and_parse(secret, body, headers)


def test_multiple_signatures_pass_if_any_matches() -> None:
    # Standard Webhooks sends several space-separated signatures during secret rotation.
    old, current, body = new_secret(), new_secret(), raw(PN_BODY)
    headers = signed(current, body)
    headers["webhook-signature"] = f"{signed(old, body)['webhook-signature']} {headers['webhook-signature']}"
    assert verify_and_parse(current, body, headers).event is not None


def test_multiple_signatures_none_matching_is_rejected() -> None:
    secret, body = new_secret(), raw(PN_BODY)
    other = signed(new_secret(), body)["webhook-signature"]
    headers = signed(secret, body)
    headers["webhook-signature"] = f"{other} {other}"
    with pytest.raises(WebhookError):
        verify_and_parse(secret, body, headers)


def test_signed_unknown_type_is_acknowledged_without_event() -> None:
    secret = new_secret()
    body = raw({"type": "payment_link.status_updated"})
    result = verify_and_parse(secret, body, signed(secret, body))
    assert result.event is None
    assert result.webhook_id == "msg_1"


def test_signed_but_malformed_payment_event_is_rejected() -> None:
    secret = new_secret()
    body = raw({k: v for k, v in PN_BODY.items() if k != "transactionId"})
    with pytest.raises(WebhookError):
        verify_and_parse(secret, body, signed(secret, body))


def test_signature_failure_log_never_contains_the_secret(caplog: pytest.LogCaptureFixture) -> None:
    secret, body = new_secret(), raw(PN_BODY)
    with pytest.raises(WebhookError):
        verify_and_parse(secret, body, signed(new_secret(), body))
    logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "webhook.signature_invalid" in logged
    assert secret not in logged and secret.removeprefix("whsec_") not in logged


def test_amount_never_passes_through_float() -> None:
    # 9007199254740993.01 has no exact float; via f64 it would come back as ...992.
    secret = new_secret()
    body = raw(PN_BODY).replace(b'"amount": 150.1', b'"amount": 9007199254740993.01')
    assert b"9007199254740993.01" in body
    event = verify_and_parse(secret, body, signed(secret, body)).event
    assert event is not None
    assert event.amount == Decimal("9007199254740993.01")


def test_two_decimal_amount_is_exact() -> None:
    secret = new_secret()
    body = raw(PN_BODY).replace(b'"amount": 150.1', b'"amount": 0.29')
    event = verify_and_parse(secret, body, signed(secret, body)).event
    assert event is not None
    assert event.amount == Decimal("0.29")
    assert str(event.amount) == "0.29"


# ---- dedupe ---------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _crash() -> None:
    raise RuntimeError("queue down")


def test_same_webhook_twice_has_one_effect() -> None:
    store, effects = InMemoryDedupeStore(), []
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.PROCESSED
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.DUPLICATE
    assert effects == [1]


def test_failed_effect_releases_the_claim_so_redelivery_retries() -> None:
    store, effects = InMemoryDedupeStore(), []
    with pytest.raises(RuntimeError):
        process_once(store, "msg_1", _crash)
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.PROCESSED
    assert effects == [1]


class CrashingReleaseStore(InMemoryDedupeStore):
    """A process that dies mid-effect: its release never lands, so only the lease can free the claim."""

    def release(self, key: str) -> None:
        raise ConnectionError("lambda died / DynamoDB unreachable")


def test_release_failure_is_logged_and_original_error_propagates(caplog: pytest.LogCaptureFixture) -> None:
    store = CrashingReleaseStore(clock=Clock())
    with pytest.raises(RuntimeError, match="queue down"):
        process_once(store, "msg_1", _crash)
    assert any(getattr(r, "event", None) == "webhook.release_failed" for r in caplog.records)


def test_crash_mid_effect_is_in_flight_within_lease_and_reprocessed_after() -> None:
    clock, effects = Clock(), []
    store = CrashingReleaseStore(lease_seconds=60, clock=clock)
    with pytest.raises(RuntimeError):
        process_once(store, "msg_1", _crash)
    clock.now += 30
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.IN_FLIGHT
    clock.now += 31
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.PROCESSED
    assert process_once(store, "msg_1", lambda: effects.append(1)) is Outcome.DUPLICATE
    assert effects == [1]


def _dynamodb_local_up() -> bool:
    try:
        socket.create_connection(("localhost", 8000), timeout=0.5).close()
        return True
    except OSError:
        return False


@pytest.fixture
def dynamo():  # type: ignore[no-untyped-def]
    if not _dynamodb_local_up():
        if os.environ.get("CI"):
            pytest.fail("DynamoDB Local must run in CI (service on localhost:8000)")
        pytest.skip("DynamoDB Local not reachable on localhost:8000 (run `make up`)")
    import boto3

    # DynamoDB Local ignores credentials; these are obviously fake placeholders.
    client = boto3.client(
        "dynamodb",
        endpoint_url="http://localhost:8000",
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    table = f"feat-pey-sim-Events-{os.getpid()}-{secrets.token_hex(3)}"
    client.create_table(
        TableName=table,
        KeySchema=[{"AttributeName": "eventKey", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "eventKey", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    yield client, table
    client.delete_table(TableName=table)


def test_dynamo_store_dedupes_with_conditional_put(dynamo) -> None:  # type: ignore[no-untyped-def]
    client, table = dynamo
    store, effects = DynamoDedupeStore(client, table), []
    assert process_once(store, "msg_dyn", lambda: effects.append(1)) is Outcome.PROCESSED
    assert process_once(store, "msg_dyn", lambda: effects.append(1)) is Outcome.DUPLICATE
    assert effects == [1]
    item = client.get_item(TableName=table, Key={"eventKey": {"S": "pey#msg_dyn"}})["Item"]
    assert item["state"]["S"] == "DONE"
    assert int(item["ttl"]["N"]) - int(item["receivedAt"]["N"]) == 7 * 24 * 3600


class CrashingDynamoStore(DynamoDedupeStore):
    def release(self, key: str) -> None:
        raise ConnectionError("lambda died")


def test_dynamo_crash_mid_effect_uses_lease(dynamo) -> None:  # type: ignore[no-untyped-def]
    client, table = dynamo
    clock, effects = Clock(), []
    crashed = CrashingDynamoStore(client, table, lease_seconds=60, clock=clock)
    with pytest.raises(RuntimeError):
        process_once(crashed, "msg_crash", _crash)
    store = DynamoDedupeStore(client, table, lease_seconds=60, clock=clock)
    clock.now += 30
    assert process_once(store, "msg_crash", lambda: effects.append(1)) is Outcome.IN_FLIGHT
    clock.now += 31
    assert process_once(store, "msg_crash", lambda: effects.append(1)) is Outcome.PROCESSED
    assert process_once(store, "msg_crash", lambda: effects.append(1)) is Outcome.DUPLICATE
    assert effects == [1]


def test_dynamo_failed_effect_release_allows_immediate_retry(dynamo) -> None:  # type: ignore[no-untyped-def]
    client, table = dynamo
    store, effects = DynamoDedupeStore(client, table), []
    with pytest.raises(RuntimeError):
        process_once(store, "msg_rel", _crash)
    assert process_once(store, "msg_rel", lambda: effects.append(1)) is Outcome.PROCESSED
    assert effects == [1]
