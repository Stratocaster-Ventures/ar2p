"""Contract tests against the pinned `spec/pey-openapi.json` (docs/reference/testing.md §2). No network."""

import json
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from conftest import FAKE_BASE, PHONE
from openapi_core import OpenAPI
from openapi_core.datatypes import RequestParameters
from pydantic import BaseModel
from werkzeug.datastructures import Headers, ImmutableMultiDict

from ar2p.pey import (
    PeyClient,
    PeyError,
    PeyInvalidState,
    PeyRetryable,
    PushCreated,
    QrCreated,
    Transaction,
    TransactionPage,
)
from ar2p.pey.errors import error_from_response
from ar2p.pey.models import AmountBreakdown

SPEC_PATH = Path(__file__).resolve().parents[4] / "spec" / "pey-openapi.json"
SPEC: dict[str, Any] = json.loads(SPEC_PATH.read_text())
OPENAPI = OpenAPI.from_file_path(str(SPEC_PATH))
Make = Callable[..., PeyClient]


class _OpenAPIRequest:
    """Minimal openapi-core request adapter for an httpx.Request. Host is the spec's server."""

    def __init__(self, request: httpx.Request) -> None:
        self.request = request
        self.parameters = RequestParameters(
            query=ImmutableMultiDict(list(request.url.params.multi_items())),
            header=Headers(dict(request.headers)),
            cookie=ImmutableMultiDict(),
        )

    host_url = "https://api.pey.mx"

    @property
    def path(self) -> str:
        return self.request.url.path

    @property
    def method(self) -> str:
        return self.request.method.lower()

    @property
    def body(self) -> bytes | None:
        return self.request.content or None

    @property
    def content_type(self) -> str:
        return self.request.headers.get("content-type", "")


def _examples(media: dict[str, Any]) -> Iterator[Any]:
    if "example" in media:
        yield media["example"]
    for ex in (media.get("examples") or {}).values():
        yield ex["value"]


def _responses(path: str, method: str) -> Iterator[tuple[int, Any]]:
    for status, resp in SPEC["paths"][path][method]["responses"].items():
        for example in _examples(resp.get("content", {}).get("application/json", {})):
            yield int(status), example


# ---- 1. every request the client builds validates against the spec -----

CALLS: dict[str, Callable[[PeyClient], object]] = {
    "push": lambda c: c.create_push(
        amount=Decimal("1000000.00"),
        phone=PHONE,
        concept="Tienda Demo Pedido 1042 con un texto muy largo de verdad",
        num_ref="1234567",
        expiration=600,
        metadata={"chargeId": "ch_1", "shop": "demo", "ref": "1042"},
    ),
    "push-minimal": lambda c: c.create_push(
        amount=Decimal("0.01"), phone=PHONE, concept="", num_ref="1", metadata={"chargeId": "c"}
    ),
    "qr": lambda c: c.create_qr(
        amount=Decimal("0.01"),
        concept="Café Pedido #1",
        num_ref="1",
        expiration=360,
        metadata={"chargeId": "c"},
        generate_image=True,
    ),
    "get": lambda c: c.get_transaction("01J5KXYZ1234567890ABCD"),
    "list": lambda c: c.list_transactions(),
    "list-next": lambda c: c.list_transactions("tok"),
    "qr-list": lambda c: c.list_qr_transactions("IDC1", "tok"),
}
OK_BODIES: dict[str, tuple[int, dict[str, Any]]] = {
    "/codi/pn": (200, {"transactionId": "t"}),
    "/codi/qr": (201, {"id": "i", "qrString": "q"}),
}


@pytest.mark.parametrize("name", CALLS)
@respx.mock
def test_request_matches_spec(make_client: Make, name: str) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        status, body = OK_BODIES.get(request.url.path, (200, {"id": "x", "status": "PENDING", "items": []}))
        return httpx.Response(status, json=body)

    respx.route(host="pey.test").mock(side_effect=answer)
    CALLS[name](make_client())
    assert respx.calls.call_count == 1
    request = respx.calls.last.request
    OPENAPI.validate_request(_OpenAPIRequest(request))
    if request.method == "POST":  # the spec allows extra properties, so check for invented fields ourselves
        schema = SPEC["paths"][request.url.path]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ]
        assert set(json.loads(request.content)) <= set(schema["properties"]) - {"bankAccountId"}


def test_validator_is_not_a_no_op() -> None:
    bad = httpx.Request(
        "POST",
        f"{FAKE_BASE}/codi/pn",
        json={"amount": 1, "phoneNumber": "123"},
        headers={"Authorization": "Bearer x"},
    )
    with pytest.raises(Exception, match="does not match"):
        OPENAPI.validate_request(_OpenAPIRequest(bad))


# ---- 2. every success example in the spec parses into our models -----

ENDPOINTS: list[tuple[str, str, Callable[[PeyClient], BaseModel], type[BaseModel]]] = [
    ("/codi/pn", "post", CALLS["push-minimal"], PushCreated),  # type: ignore[list-item]
    ("/codi/qr", "post", CALLS["qr"], QrCreated),  # type: ignore[list-item]
    ("/transaction/{id}", "get", CALLS["get"], Transaction),  # type: ignore[list-item]
    ("/transaction/api-key", "get", CALLS["list"], TransactionPage),  # type: ignore[list-item]
    ("/transaction/codi/qr/{id}", "get", CALLS["qr-list"], TransactionPage),  # type: ignore[list-item]
]
SUCCESS = [
    pytest.param(call, model, status, ex, id=f"{method} {path} {status}")
    for path, method, call, model in ENDPOINTS
    for status, ex in _responses(path, method)
    if status < 300
]


def test_spec_has_success_examples_for_every_endpoint() -> None:
    assert len(SUCCESS) == len(ENDPOINTS)


@pytest.mark.parametrize(("call", "model", "status", "example"), SUCCESS)
@respx.mock
def test_success_examples_parse(
    make_client: Make,
    call: Callable[[PeyClient], BaseModel],
    model: type[BaseModel],
    status: int,
    example: Any,
) -> None:
    respx.route(host="pey.test").respond(status, json=example)
    result = call(make_client())
    assert isinstance(result, model)


# ---- 3. every documented error status maps to a typed exception with requestId -----

ERRORS = [
    pytest.param(status, ex, id=f"{method} {path} {status} {ex['error']['type']}")
    for path, ops in SPEC["paths"].items()
    for method in ops
    for status, ex in _responses(path, method)
    if status >= 400
]


def test_every_error_status_is_covered() -> None:
    assert {p.values[0] for p in ERRORS} == {400, 403, 404, 409, 429, 500, 503}


@pytest.mark.parametrize(("status", "example"), ERRORS)
def test_error_examples_map_to_typed_exceptions(status: int, example: dict[str, Any]) -> None:
    exc = error_from_response(httpx.Response(status, json=example))
    assert exc.status == status
    assert exc.type == example["error"]["type"]
    assert exc.request_id == example["error"]["requestId"]
    if status in (429, 500, 503):
        assert isinstance(exc, PeyRetryable)
    else:
        assert not isinstance(exc, PeyRetryable)
    assert isinstance(exc, PeyInvalidState) == (example["error"]["type"] == "INVALID_STATE")


@pytest.mark.parametrize(
    ("response", "expected_type"),
    [
        (httpx.Response(401, json={"message": "Unauthorized"}), "UNKNOWN"),  # API Gateway style, undocumented
        (httpx.Response(401, text="<html>nope</html>"), "UNKNOWN"),
        (httpx.Response(502, text="Bad Gateway"), "UNKNOWN"),
        (httpx.Response(400, json={"error": "flat string"}), "UNKNOWN"),
        (httpx.Response(400, json=[1]), "UNKNOWN"),
    ],
)
def test_undocumented_errors_are_handled_defensively(response: httpx.Response, expected_type: str) -> None:
    exc = error_from_response(response)
    assert isinstance(exc, PeyError) and exc.type == expected_type and exc.request_id is None
    assert isinstance(exc, PeyRetryable) == (response.status_code >= 500)


@respx.mock
def test_401_from_client_is_not_retried(make_client: Make) -> None:
    route = respx.get(f"{FAKE_BASE}/transaction/x").respond(401, json={"message": "Unauthorized"})
    with pytest.raises(PeyError) as exc:
        make_client().get_transaction("x")
    assert exc.value.status == 401 and route.call_count == 1


# ---- 4. models only contain fields that exist in the spec -----


def _props(schema: dict[str, Any]) -> set[str]:
    return set(schema.get("properties", {}))


def _schema(path: str, method: str, status: str) -> dict[str, Any]:
    s: dict[str, Any] = SPEC["paths"][path][method]["responses"][status]["content"]["application/json"][
        "schema"
    ]
    return s


@pytest.mark.parametrize(
    ("model", "spec_fields"),
    [
        (PushCreated, _props(_schema("/codi/pn", "post", "200"))),
        (QrCreated, _props(_schema("/codi/qr", "post", "201"))),
        (Transaction, _props(_schema("/transaction/{id}", "get", "200"))),
        (Transaction, _props(_schema("/transaction/api-key", "get", "200")["properties"]["items"]["items"])),
        (TransactionPage, _props(_schema("/transaction/api-key", "get", "200"))),
        (TransactionPage, _props(_schema("/transaction/codi/qr/{id}", "get", "200"))),
        (
            AmountBreakdown,
            _props(_schema("/transaction/{id}", "get", "200")["properties"]["amountBreakdown"]),
        ),
    ],
)
def test_model_fields_exist_in_spec(model: type[BaseModel], spec_fields: set[str]) -> None:
    assert set(model.model_fields) <= spec_fields
