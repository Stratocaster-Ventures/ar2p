"""The real client against the Prism mock of the pinned spec (`make up`, localhost:4010).

Prism validates every request (body, phone pattern, bearer auth) and answers with the spec's examples.
Skips cleanly when Prism isn't running, so `make test` stays offline-safe.
"""

import os
from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from ar2p.pey import PeyClient, PeyError
from ar2p.pey.errors import error_from_response

PRISM_URL = os.environ.get("PEY_MOCK_URL", "http://localhost:4010")


def _prism_up() -> bool:
    try:
        httpx.get(PRISM_URL, timeout=1.0)
    except httpx.HTTPError:
        return False
    return True


pytestmark = [
    pytest.mark.prism,
    pytest.mark.skipif(not _prism_up(), reason=f"Prism mock not reachable at {PRISM_URL} (run `make up`)"),
]


@pytest.fixture
def client() -> Iterator[PeyClient]:
    with PeyClient(
        SecretStr("test-key-not-real"),
        base_url=PRISM_URL,
        allowed_phones={"0000000000"},
        sleep=lambda _: None,
    ) as c:
        yield c


def test_create_push(client: PeyClient) -> None:
    created = client.create_push(
        amount=Decimal("0.01"),
        phone="0000000000",
        concept="Tienda Demo Pedido 1042",
        num_ref="1042",
        expiration=600,
        metadata={"chargeId": "ch_prism", "shop": "demo", "ref": "1042"},
    )
    assert created.transactionId and created.codiId


def test_create_qr(client: PeyClient) -> None:
    qr = client.create_qr(
        amount=Decimal("0.01"),
        concept="Tienda",
        num_ref="1",
        expiration=600,
        metadata={"chargeId": "ch_prism"},
    )
    assert qr.id and qr.qrString


def test_get_and_list_transactions(client: PeyClient) -> None:
    txn = client.get_transaction("01J5KXYZ1234567890ABCD")
    assert txn.status in {"PENDING", "PAID"}
    page = client.list_transactions()
    assert isinstance(page.items, list)
    qr_page = client.list_qr_transactions("IDC1", next_token="tok")
    assert isinstance(qr_page.items, list)


def test_prism_rejects_missing_auth_and_we_map_it() -> None:
    # Prism enforces bearer auth with a non-Pey envelope: exercises the defensive path.
    resp = httpx.get(f"{PRISM_URL}/transaction/01J5KXYZ1234567890ABCD", timeout=5.0)
    exc = error_from_response(resp)
    assert exc.status == 401 and type(exc) is PeyError
