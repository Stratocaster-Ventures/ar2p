"""ES256 compact JWS and the purchase authorization (protocol.md §3.5): sign, verify, every business check."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from ar2p.jws import JwsError, KmsSigner, LocalSigner, b64url, b64url_decode, sign_compact, verify_compact
from ar2p.mandate import (
    AuthorizationError,
    Mandate,
    phone_binding,
    sign_purchase_authorization,
    verify_purchase_authorization,
)

EXAMPLE = Path(__file__).resolve().parents[4] / "spec" / "mandate" / "examples" / "mandate.json"
NOW = datetime.fromisoformat("2026-12-06T18:00:00-06:00")
PHONE = "0000000000"


def test_phone_binding_matches_the_published_example() -> None:
    doc = json.loads(EXAMPLE.read_text())
    assert phone_binding(doc["id"], PHONE) == doc["payer"]["phone_binding"]


def test_roundtrip_and_tamper() -> None:
    s = LocalSigner.generate("k1")
    tok = sign_compact({"a": 1}, s)
    assert verify_compact(tok, [s.public_jwk()]) == {"a": 1}
    h, p, sig = tok.split(".")
    forged = f"{h}.{b64url(json.dumps({'a': 2}).encode())}.{sig}"
    with pytest.raises(JwsError):
        verify_compact(forged, [s.public_jwk()])
    with pytest.raises(JwsError):
        verify_compact(tok, [LocalSigner.generate("k1").public_jwk()])  # same kid, other key
    with pytest.raises(JwsError):
        verify_compact(tok, [])
    none_alg = f"{b64url(json.dumps({'alg': 'none', 'kid': 'k1'}).encode())}.{p}."
    with pytest.raises(JwsError):
        verify_compact(none_alg, [s.public_jwk()])
    with pytest.raises(JwsError):
        verify_compact("garbage", [s.public_jwk()])


class FakeKms:
    """boto3 KMS client double at the API layer: DER signatures and a DER public key, like the real one."""

    def __init__(self) -> None:
        from cryptography.hazmat.primitives import hashes, serialization

        self.key = ec.generate_private_key(ec.SECP256R1())
        self._h, self._s = hashes, serialization

    def sign(self, **kw: Any) -> dict[str, Any]:
        assert kw["SigningAlgorithm"] == "ECDSA_SHA_256" and kw["MessageType"] == "RAW"
        return {"Signature": self.key.sign(kw["Message"], ec.ECDSA(self._h.SHA256()))}

    def get_public_key(self, **_: Any) -> dict[str, Any]:
        der = self.key.public_key().public_bytes(
            self._s.Encoding.DER, self._s.PublicFormat.SubjectPublicKeyInfo
        )
        return {"PublicKey": der}


def test_kms_signer_produces_raw_signatures_a_jwk_verifies() -> None:
    s = KmsSigner(FakeKms(), "alias/test", kid="ar2p-platform-1")
    tok = sign_compact({"x": "y"}, s)
    assert len(b64url_decode(tok.split(".")[2])) == 64
    assert verify_compact(tok, [s.public_jwk()]) == {"x": "y"}
    assert s.public_jwk()["kid"] == "ar2p-platform-1" and "d" not in s.public_jwk()


@pytest.fixture
def mandate() -> Mandate:
    doc = json.loads(EXAMPLE.read_text())
    doc["payer"]["phone_binding"] = phone_binding(doc["id"], PHONE)
    return Mandate.model_validate(doc)


def _verify(tok: str, keys: list[dict[str, str]], **over: Any) -> dict[str, Any]:
    seen: set[str] = set()

    def seen_jti(j: str) -> bool:
        hit = j in seen
        seen.add(j)
        return hit

    kw: dict[str, Any] = {
        "handler_id": "codi_push_tienda_demo",
        "checkout_id": "chk_1",
        "amount": 64900,
        "phone10": PHONE,
        "now": NOW,
        "seen_jti": seen_jti,
    } | over
    return verify_purchase_authorization(tok, keys, **kw)


def test_business_checks(mandate: Mandate) -> None:
    s = LocalSigner.generate()
    tok = sign_purchase_authorization(
        signer=s,
        issuer="https://platform.test",
        mandate=mandate,
        handler_id="codi_push_tienda_demo",
        checkout_id="chk_1",
        amount=64900,
        currency="MXN",
        now=NOW,
    )
    keys = [s.public_jwk()]
    claims = _verify(tok, keys)
    assert claims["sub"] == mandate.id and claims["exp"] - claims["iat"] == 600
    for over, name in (
        ({"handler_id": "other"}, "aud"),
        ({"checkout_id": "chk_2"}, "checkout"),
        ({"amount": 65000}, "amount"),
        ({"phone10": "0000000001"}, "phone_binding"),
        ({"now": NOW + timedelta(seconds=601)}, "exp"),
    ):
        with pytest.raises(AuthorizationError, match=name):
            _verify(tok, keys, **over)
    with pytest.raises(AuthorizationError, match="signature"):
        _verify(tok, [LocalSigner.generate().public_jwk()])

    seen: set[str] = set()

    def once(j: str) -> bool:
        hit = j in seen
        seen.add(j)
        return hit

    _verify(tok, keys, seen_jti=once)
    with pytest.raises(AuthorizationError, match="replay"):
        _verify(tok, keys, seen_jti=once)


def test_over_per_purchase_is_caught_by_the_business(mandate: Mandate) -> None:
    s = LocalSigner.generate()
    tok = sign_purchase_authorization(
        signer=s,
        issuer="https://platform.test",
        mandate=mandate,
        handler_id="codi_push_tienda_demo",
        checkout_id="chk_1",
        amount=100001,
        currency="MXN",
        now=NOW,
    )
    with pytest.raises(AuthorizationError, match="per_purchase"):
        _verify(tok, [s.public_jwk()], amount=100001)


def test_ttl_is_capped(mandate: Mandate) -> None:
    with pytest.raises(ValueError):
        sign_purchase_authorization(
            signer=LocalSigner.generate(),
            issuer="https://p",
            mandate=mandate,
            handler_id="h",
            checkout_id="c",
            amount=1,
            currency="MXN",
            now=NOW,
            ttl_seconds=601,
        )
