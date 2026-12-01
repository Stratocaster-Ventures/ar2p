"""PeyClient behavior at the HTTP boundary (respx). Fake base URL only; never the live API."""

import json
import logging
import random
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from conftest import FAKE_BASE, FAKE_KEY, PHONE
from pydantic import SecretStr

from ar2p.pey import (
    PeyClient,
    PeyError,
    PeyGuardError,
    PeyInvalidState,
    PeyOutcomeUnknown,
    PeyRetryable,
    PushCreated,
)

NOW = 1_790_000_000
PUSH_OK = {"transactionId": "01J5KXYZ1234567890ABCD", "codiId": "12345678901234567890"}
Make = Callable[..., PeyClient]


def push(client: PeyClient, **overrides: Any) -> PushCreated:
    kwargs: dict[str, Any] = {
        "amount": Decimal("0.01"),
        "phone": PHONE,
        "concept": "Tienda Demo Pedido #1042",
        "num_ref": "1042",
        "metadata": {"chargeId": "ch_1", "shop": "demo", "ref": "1042"},
    }
    kwargs.update(overrides)
    return client.create_push(**kwargs)


def err(status: int, type_: str, message: str = "boom") -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "type": type_, "requestId": "req-1"}})


def txn(charge_id: str = "ch_1", **overrides: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "id": "01TXN",
        "status": "PENDING",
        "amount": 0.01,
        "payableType": "API_CODI_PN",
        "dateCreated": NOW,
        "metadata": {"externalMetadata": {"chargeId": charge_id}},
    }
    t.update(overrides)
    return t


# ---- construction guards -----


@pytest.mark.parametrize(
    "url", ["https://api.pey.mx", "https://api.pey.mx/", "https://API.PEY.MX/v1", "https://api.pey.mx./"]
)
def test_live_url_refused_without_acknowledgement(url: str) -> None:
    with pytest.raises(PeyGuardError, match="live"):
        PeyClient(SecretStr(FAKE_KEY), base_url=url)


def test_default_base_url_is_live_so_default_construction_fails_closed() -> None:
    with pytest.raises(PeyGuardError):
        PeyClient(SecretStr(FAKE_KEY))


def test_live_true_constructs_without_any_call() -> None:
    with respx.mock(assert_all_called=False) as router, PeyClient(SecretStr(FAKE_KEY), live=True) as c:
        assert c.base_url == "https://api.pey.mx"
    assert router.calls.call_count == 0


def test_api_key_must_be_secretstr() -> None:
    with pytest.raises(TypeError):
        PeyClient(FAKE_KEY, base_url=FAKE_BASE)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        PeyClient(SecretStr(" "), base_url=FAKE_BASE)


# ---- money / phone guards (no request leaves) -----


@respx.mock
def test_amount_above_live_cap_refused_outside_prod(make_client: Make) -> None:
    c = make_client(max_live_amount=Decimal("0.01"))
    with pytest.raises(PeyGuardError, match="max_live_amount"):
        push(c, amount=Decimal("0.02"))
    with pytest.raises(PeyGuardError):
        c.create_qr(
            amount=Decimal("0.02"), concept="x", num_ref="1", expiration=600, metadata={"chargeId": "c"}
        )
    assert respx.calls.call_count == 0


@respx.mock
def test_amount_cap_does_not_apply_in_prod(make_client: Make) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json=PUSH_OK)
    c = make_client(max_live_amount=Decimal("0.01"), stage="prod")
    assert push(c, amount=Decimal("150.00")).transactionId == PUSH_OK["transactionId"]


@respx.mock
def test_phone_not_allowed_refused_and_masked(make_client: Make) -> None:
    c = make_client()
    with pytest.raises(PeyGuardError) as exc:
        push(c, phone="0000000001")
    assert "00******01" in str(exc.value) and "0000000001" not in str(exc.value)
    assert respx.calls.call_count == 0


@respx.mock
def test_no_allowlist_outside_prod_refuses_every_phone(make_client: Make) -> None:
    with pytest.raises(PeyGuardError):
        push(make_client(allowed_phones=None))


@respx.mock
def test_prod_without_allowlist_accepts_any_phone_but_allowlist_still_applies(make_client: Make) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json=PUSH_OK)
    push(make_client(stage="prod", allowed_phones=None), phone="0000000009")
    with pytest.raises(PeyGuardError):
        push(make_client(stage="prod"), phone="0000000009")


@respx.mock
def test_allowlist_matches_after_normalization(make_client: Make) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json=PUSH_OK)
    push(make_client(allowed_phones={"+52 000 000 0000"}), phone="52-000-000-0000")
    assert json.loads(respx.calls.last.request.content)["phoneNumber"] == PHONE


@pytest.mark.parametrize(
    "overrides",
    [
        {"num_ref": "12345678"},
        {"num_ref": "12a"},
        {"num_ref": ""},
        {"expiration": 359},
        {"metadata": {"shop": "demo"}},
        {"metadata": {"chargeId": ""}},
        {"metadata": {"chargeId": "c", "k" * 41: "v"}},
        {"metadata": {"chargeId": "c", "k": "v" * 501}},
        {"metadata": {"chargeId": "c", **{f"k{i}": "v" for i in range(50)}}},
        {"metadata": {"chargeId": "c", "n": 1}},
        {"amount": 0.01},
        {"amount": Decimal("0")},
        {"phone": "123"},
    ],
)
@respx.mock
def test_invalid_input_rejected_before_sending(make_client: Make, overrides: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        push(make_client(), **overrides)
    assert respx.calls.call_count == 0


# ---- request shape -----


@respx.mock
def test_push_body_is_exact_and_amount_is_a_two_decimal_literal(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json=PUSH_OK)
    result = push(make_client())
    req = route.calls.last.request
    assert req.content.startswith(b'{"amount":0.01,')
    assert json.loads(req.content) == {
        "amount": 0.01,
        "phoneNumber": PHONE,
        "concept": "Tienda Demo Pedido 1042",
        "expiration": 360,
        "numRef": "1042",
        "metadata": {"chargeId": "ch_1", "shop": "demo", "ref": "1042"},
    }
    assert "bankAccountId" not in json.loads(req.content)
    assert req.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert result == PushCreated(**PUSH_OK)


@respx.mock
def test_empty_concept_after_sanitizing_is_omitted(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json=PUSH_OK)
    push(make_client(), concept="###")
    assert "concept" not in json.loads(route.calls.last.request.content)


@respx.mock
def test_qr_body(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/qr").respond(
        201, json={"id": "IDC1", "qrString": "q", "qrImage": None}
    )
    qr = make_client().create_qr(
        amount=Decimal("150"), concept="Tienda", num_ref="7", expiration=600, metadata={"chargeId": "c"}
    )
    assert qr.id == "IDC1"
    assert route.calls.last.request.content.startswith(b'{"amount":150.00,')
    assert json.loads(route.calls.last.request.content)["generateImage"] is False


@respx.mock
def test_qr_expiration_is_mandatory_minimum(make_client: Make) -> None:
    with pytest.raises(ValueError):
        make_client().create_qr(
            amount=Decimal("1"), concept="x", num_ref="1", expiration=0, metadata={"chargeId": "c"}
        )


# ---- create retries: clean rejections only -----


@respx.mock
def test_push_429_is_resent_with_backoff(make_client: Make, sleeps: list[float]) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").mock(
        side_effect=[err(429, "CALL_LIMIT_REACHED"), httpx.Response(200, json=PUSH_OK)]
    )
    assert push(make_client()).transactionId == PUSH_OK["transactionId"]
    assert route.call_count == 2 and len(sleeps) == 1
    assert 0 <= sleeps[0] <= 4


@respx.mock
def test_push_503_exhausts_three_attempts(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").mock(return_value=err(503, "SERVICE_UNAVAILABLE"))
    with pytest.raises(PeyRetryable) as exc:
        push(make_client())
    assert route.call_count == 3
    assert exc.value.status == 503 and exc.value.request_id == "req-1"


@respx.mock
def test_push_flags_unavailable_is_resent(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").mock(
        side_effect=[err(503, "FLAGS_UNAVAILABLE"), httpx.Response(200, json=PUSH_OK)]
    )
    push(make_client())
    assert route.call_count == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, text="<html><body>503 Service Temporarily Unavailable</body></html>"),
        httpx.Response(503, json={"message": "Service Unavailable"}),  # gateway envelope, not Pey's
        httpx.Response(429, json={"message": "Too Many Requests"}),
        httpx.Response(
            503, json={"error": {"type": "INTERNAL_SERVER_ERROR", "message": "x", "requestId": "r"}}
        ),
    ],
)
@respx.mock
def test_non_pey_rejection_is_not_resent_but_looked_up(make_client: Make, response: httpx.Response) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(return_value=response)
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").respond(200, json={"items": [], "nextToken": None})
    with pytest.raises(PeyOutcomeUnknown, match="NOT_FOUND_AFTER_TIMEOUT"):
        push(make_client())
    assert post.call_count == 1, "a 503 that isn't Pey's own rejection proves nothing: no second POST"
    assert lookup.call_count == 1


@respx.mock
def test_push_400_not_retried(make_client: Make) -> None:
    route = respx.post(f"{FAKE_BASE}/codi/pn").mock(return_value=err(400, "INVALID_PARAMETER"))
    with pytest.raises(PeyError) as exc:
        push(make_client())
    assert type(exc.value) is PeyError and route.call_count == 1


@respx.mock
def test_codi_not_enabled_is_invalid_state(make_client: Make) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").mock(
        return_value=err(400, "INVALID_STATE", "API key does not have CoDi enabled")
    )
    with pytest.raises(PeyInvalidState) as exc:
        push(make_client())
    assert exc.value.request_id == "req-1"


# ---- no double charge -----


@respx.mock
def test_timeout_then_found_by_lookup_does_not_resend(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=httpx.ReadTimeout("slow"))
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").respond(
        200, json={"items": [txn("other"), txn(id="01OURS")], "nextToken": None}
    )
    result = push(make_client())
    assert post.call_count == 1, "a push that may have gone out must never be sent again"
    assert lookup.call_count == 1
    assert result == PushCreated(transactionId="01OURS", codiId=None)


@respx.mock
def test_timeout_then_not_found_does_not_resend_by_default(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{FAKE_BASE}/transaction/api-key").respond(200, json={"items": [], "nextToken": None})
    with pytest.raises(PeyOutcomeUnknown, match="NOT_FOUND_AFTER_TIMEOUT"):
        push(make_client())
    assert post.call_count == 1, "Q-PEY-PENDING default: no automatic resend after a timeout"


@respx.mock
def test_timeout_then_not_found_resends_once_when_enabled(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(
        side_effect=[httpx.ConnectError("reset"), httpx.Response(200, json=PUSH_OK)]
    )
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").respond(200, json={"items": [], "nextToken": None})
    assert push(make_client(resend_after_lookup_miss=True)).transactionId == PUSH_OK["transactionId"]
    assert post.call_count == 2 and lookup.call_count == 1


@respx.mock
def test_every_post_attempt_is_preceded_by_a_lookup_after_ambiguity(make_client: Make) -> None:
    order: list[str] = []
    respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=lambda r: order.append("POST") or err(500, "X"))
    respx.get(f"{FAKE_BASE}/transaction/api-key").mock(
        side_effect=lambda r: (
            order.append("GET") or httpx.Response(200, json={"items": [], "nextToken": None})
        )
    )
    with pytest.raises(PeyRetryable):
        push(make_client(resend_after_lookup_miss=True))
    assert order == ["POST", "GET", "POST", "GET", "POST", "GET"]


@respx.mock
def test_success_with_unreadable_body_is_outcome_unknown(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").respond(200, json={"codiId": "1"})
    with pytest.raises(PeyOutcomeUnknown, match="INVALID_RESPONSE"):
        push(make_client())
    assert post.call_count == 1


@respx.mock
def test_lookup_failure_raises_outcome_unknown_without_resending(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{FAKE_BASE}/transaction/api-key").mock(return_value=err(500, "INTERNAL_SERVER_ERROR"))
    with pytest.raises(PeyOutcomeUnknown):
        push(make_client())
    assert post.call_count == 1
    assert not isinstance(PeyOutcomeUnknown(None, "x", "y"), PeyRetryable)


@respx.mock
def test_lookup_ignores_lookalikes_and_stops_at_old_pages(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(
        side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=PUSH_OK)]
    )
    page1 = {
        "items": [
            txn(payableType="API_CODI_QR"),
            txn(amount=0.02),
            txn(dateCreated=NOW - 10_000),  # an older push for the same charge
            {"id": "01NOMETA", "status": "PAID"},
        ],
        "nextToken": "t2",
    }
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").respond(200, json=page1)
    assert push(make_client(resend_after_lookup_miss=True)).transactionId == PUSH_OK["transactionId"]
    assert lookup.call_count == 1, "page 1 already predates the push, so page 2 isn't needed"
    assert post.call_count == 2


@respx.mock
def test_lookup_follows_next_token(make_client: Make) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=httpx.ReadTimeout("slow"))
    route = respx.get(f"{FAKE_BASE}/transaction/api-key").mock(
        side_effect=[
            httpx.Response(200, json={"items": [txn("other")], "nextToken": "t2"}),
            httpx.Response(200, json={"items": [txn(id="01OURS")], "nextToken": None}),
        ]
    )
    assert push(make_client()).transactionId == "01OURS"
    assert route.calls[1].request.url.params["nextToken"] == "t2"


@respx.mock
def test_qr_timeout_with_existing_payment_is_outcome_unknown(make_client: Make) -> None:
    post = respx.post(f"{FAKE_BASE}/codi/qr").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{FAKE_BASE}/transaction/api-key").respond(
        200, json={"items": [txn(payableType="API_CODI_QR", status="PAID")], "nextToken": None}
    )
    with pytest.raises(PeyOutcomeUnknown, match="QR_PAYMENT_EXISTS"):
        make_client().create_qr(
            amount=Decimal("0.01"), concept="x", num_ref="1", expiration=600, metadata={"chargeId": "ch_1"}
        )
    assert post.call_count == 1


class MaxJitter(random.Random):
    """Jitter always at its upper bound, so the deadline cap is what decides the sleep."""

    def uniform(self, a: float, b: float) -> float:
        return b


class FakeClock:
    def __init__(self) -> None:
        self.now = float(NOW)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@respx.mock
def test_create_deadline_stops_before_lookup_when_post_ate_the_budget(make_client: Make) -> None:
    clock = FakeClock()

    def slow_timeout(request: httpx.Request) -> httpx.Response:
        clock.advance(21)  # the POST hung past the 20 s deadline
        raise httpx.ReadTimeout("slow")

    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=slow_timeout)
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").respond(200, json={"items": [], "nextToken": None})
    with pytest.raises(PeyOutcomeUnknown, match="DEADLINE_EXCEEDED"):
        push(make_client(clock=clock, resend_after_lookup_miss=True))
    assert post.call_count == 1 and lookup.call_count == 0


@respx.mock
def test_create_deadline_bounds_lookup_paging_and_request_timeouts(make_client: Make) -> None:
    clock = FakeClock()

    def timeout_after(seconds: float) -> Callable[[httpx.Request], httpx.Response]:
        def handler(request: httpx.Request) -> httpx.Response:
            clock.advance(seconds)
            raise httpx.ReadTimeout("slow")

        return handler

    def page(request: httpx.Request) -> httpx.Response:
        clock.advance(6)  # each page is slow; items stay inside the window so paging would continue
        return httpx.Response(200, json={"items": [txn("other")], "nextToken": "more"})

    post = respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=timeout_after(5))
    lookup = respx.get(f"{FAKE_BASE}/transaction/api-key").mock(side_effect=page)
    with pytest.raises(PeyOutcomeUnknown, match="DEADLINE_EXCEEDED"):
        push(make_client(clock=clock, resend_after_lookup_miss=True, create_deadline=20.0))
    assert post.call_count == 1
    assert lookup.call_count == 3  # 5 + 6 + 6 + 6 = 23 s: the 4th page is never requested
    timeouts = [c.request.extensions["timeout"]["read"] for c in lookup.calls]
    assert timeouts == [8.0, 8.0, 3.0], "a request never gets more time than the deadline leaves"
    assert clock.now - NOW <= 20.0 + 6


@respx.mock
def test_backoff_is_capped_by_the_deadline(make_client: Make, sleeps: list[float]) -> None:
    clock = FakeClock()

    def rejected(request: httpx.Request) -> httpx.Response:
        clock.advance(19.9)
        return err(429, "CALL_LIMIT_REACHED")

    respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=rejected)
    with pytest.raises(PeyOutcomeUnknown, match="DEADLINE_EXCEEDED"):
        push(make_client(clock=clock, rng=MaxJitter(), sleep=lambda d: (sleeps.append(d), clock.advance(d))))
    assert len(sleeps) == 1 and sleeps[0] <= 0.1 + 1e-9


def test_create_deadline_must_be_positive(make_client: Make) -> None:
    with pytest.raises(ValueError):
        make_client(create_deadline=0)


# ---- GETs -----


@respx.mock
def test_get_retries_5xx_and_429_then_succeeds(make_client: Make, sleeps: list[float]) -> None:
    route = respx.get(f"{FAKE_BASE}/transaction/01TXN").mock(
        side_effect=[
            err(500, "INTERNAL_SERVER_ERROR"),
            err(429, "CALL_LIMIT_REACHED"),
            httpx.Response(200, json=txn()),
        ]
    )
    t = make_client().get_transaction("01TXN")
    assert t.status == "PENDING" and t.amount == Decimal("0.01") and t.charge_id == "ch_1"
    assert route.call_count == 3 and len(sleeps) == 2


@respx.mock
def test_get_gives_up_after_three_network_errors(make_client: Make) -> None:
    route = respx.get(f"{FAKE_BASE}/transaction/01TXN").mock(side_effect=httpx.ConnectTimeout("x"))
    with pytest.raises(PeyRetryable, match="TRANSPORT_ERROR"):
        make_client().get_transaction("01TXN")
    assert route.call_count == 3


@respx.mock
def test_get_404_is_not_retried(make_client: Make) -> None:
    route = respx.get(f"{FAKE_BASE}/transaction/nope").mock(return_value=err(404, "NOT_FOUND"))
    with pytest.raises(PeyError) as exc:
        make_client().get_transaction("nope")
    assert exc.value.status == 404 and route.call_count == 1


@pytest.mark.parametrize("bad", ["", "../codi/pn", "a/b", ".."])
def test_path_ids_are_validated(make_client: Make, bad: str) -> None:
    with pytest.raises(ValueError):
        make_client().get_transaction(bad)


@respx.mock
def test_list_qr_transactions(make_client: Make) -> None:
    route = respx.get(f"{FAKE_BASE}/transaction/codi/qr/IDC1").respond(
        200, json={"items": [txn(status="PAID", datePaid=NOW + 5)], "nextToken": None}
    )
    page = make_client().list_qr_transactions("IDC1", next_token="abc")
    assert page.items[0].datePaid == NOW + 5
    assert route.calls.last.request.url.params["nextToken"] == "abc"


@respx.mock
def test_unknown_fields_ignored_and_logged_by_name(
    make_client: Make, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(f"{FAKE_BASE}/transaction/01TXN").respond(200, json={**txn(), "brandNewField": "secret-value"})
    with caplog.at_level(logging.INFO, logger="ar2p.pey"):
        t = make_client().get_transaction("01TXN")
    assert not hasattr(t, "brandNewField")
    assert "brandNewField" in str([r.__dict__.get("fields") for r in caplog.records])
    assert "secret-value" not in caplog.text


@pytest.mark.parametrize("body", [{"id": "x", "status": "EXPIRED"}, {"status": "PAID"}, [1, 2], "not json"])
@respx.mock
def test_shape_mismatch_is_typed_error_without_body(make_client: Make, body: Any) -> None:
    content = body if isinstance(body, str) else json.dumps(body)
    respx.get(f"{FAKE_BASE}/transaction/01TXN").respond(200, content=content)
    with pytest.raises(PeyError, match="INVALID_RESPONSE") as exc:
        make_client().get_transaction("01TXN")
    assert "EXPIRED" not in str(exc.value)


@respx.mock
def test_amounts_keep_decimal_precision(make_client: Make) -> None:
    respx.get(f"{FAKE_BASE}/transaction/01TXN").respond(
        200,
        content=b'{"id":"x","status":"PAID","amount":0.1,"amountBreakdown":{"base":0.07,"tip":0,"fee":0.03}}',
    )
    t = make_client().get_transaction("01TXN")
    assert t.amount == Decimal("0.1")
    assert t.amountBreakdown is not None and t.amountBreakdown.fee == Decimal("0.03")


# ---- secret redaction -----


@respx.mock
def test_api_key_never_in_repr_errors_or_logs(make_client: Make, caplog: pytest.LogCaptureFixture) -> None:
    respx.post(f"{FAKE_BASE}/codi/pn").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{FAKE_BASE}/transaction/api-key").mock(return_value=err(500, "INTERNAL_SERVER_ERROR"))
    c = make_client()
    with caplog.at_level(logging.DEBUG), pytest.raises(PeyOutcomeUnknown) as exc:
        push(c)
    req = respx.calls.last.request
    texts = [
        repr(c),
        str(exc.value),
        repr(exc.value),
        str(exc.value.__cause__),
        caplog.text,
        repr(req.headers),
    ]
    assert all(FAKE_KEY not in t for t in texts)
    assert "0000000000" not in caplog.text, "phones are logged masked"
