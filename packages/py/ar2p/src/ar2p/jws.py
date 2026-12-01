"""Compact JWS (RFC 7515), ES256 only: sign with a pluggable `Signer`, verify against public JWKs.

Used for purchase authorizations (protocol.md §3.5). The platform signs with a KMS key in the cloud
(`KmsSigner`) and with an in-process key locally and in tests (`LocalSigner`). Both expose the public key as a
JWK for the platform profile `keys[]`.
"""

import base64
import json
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

ALG = "ES256"
_COORD = 32  # P-256 coordinate and signature-half size in bytes


class JwsError(ValueError):
    """Malformed token, unknown key, wrong algorithm or bad signature. The message never echoes the token."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Signer(Protocol):
    kid: str

    def sign(self, data: bytes) -> bytes:
        """ES256 signature over `data` as the raw 64-byte r||s that JWS uses (not DER)."""
        ...

    def public_jwk(self) -> dict[str, str]: ...


def _jwk(key: ec.EllipticCurvePublicKey, kid: str) -> dict[str, str]:
    if not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("ES256 needs a P-256 key")
    n = key.public_numbers()
    return {
        "kid": kid,
        "kty": "EC",
        "crv": "P-256",
        "alg": ALG,
        "use": "sig",
        "x": b64url(n.x.to_bytes(_COORD, "big")),
        "y": b64url(n.y.to_bytes(_COORD, "big")),
    }


def _der_to_raw(der: bytes) -> bytes:
    r, s = decode_dss_signature(der)
    return r.to_bytes(_COORD, "big") + s.to_bytes(_COORD, "big")


class LocalSigner:
    """In-process P-256 key: tests and local dev only. The deployed platform uses `KmsSigner`."""

    def __init__(self, key: ec.EllipticCurvePrivateKey, kid: str) -> None:
        if not isinstance(key.curve, ec.SECP256R1):
            raise ValueError("ES256 needs a P-256 key")
        self._key = key
        self.kid = kid

    @classmethod
    def generate(cls, kid: str = "ar2p-local-1") -> "LocalSigner":
        return cls(ec.generate_private_key(ec.SECP256R1()), kid)

    def __repr__(self) -> str:
        return f"LocalSigner(kid={self.kid!r})"

    def sign(self, data: bytes) -> bytes:
        return _der_to_raw(self._key.sign(data, ec.ECDSA(hashes.SHA256())))

    def public_jwk(self) -> dict[str, str]:
        return _jwk(self._key.public_key(), self.kid)


class KmsSigner:
    """AWS KMS asymmetric key (ECC_NIST_P256, SIGN_VERIFY). The private key never leaves KMS."""

    def __init__(self, client: Any, key_id: str, kid: str) -> None:
        """`client` is a boto3 KMS client; `kid` is the JWK id published in the platform profile."""
        self._kms = client
        self._key_id = key_id
        self.kid = kid
        self._jwk: dict[str, str] | None = None

    def __repr__(self) -> str:
        return f"KmsSigner(kid={self.kid!r})"

    def sign(self, data: bytes) -> bytes:
        res = self._kms.sign(
            KeyId=self._key_id, Message=data, MessageType="RAW", SigningAlgorithm="ECDSA_SHA_256"
        )
        return _der_to_raw(res["Signature"])

    def public_jwk(self) -> dict[str, str]:
        if self._jwk is None:
            der = self._kms.get_public_key(KeyId=self._key_id)["PublicKey"]
            key = serialization.load_der_public_key(der)
            if not isinstance(key, ec.EllipticCurvePublicKey):
                raise ValueError("KMS signing key is not an EC key")
            self._jwk = _jwk(key, self.kid)
        return self._jwk


def sign_compact(claims: dict[str, Any], signer: Signer) -> str:
    header = {"alg": ALG, "kid": signer.kid, "typ": "JWT"}
    signing_input = ".".join(
        b64url(json.dumps(part, separators=(",", ":"), sort_keys=True).encode()) for part in (header, claims)
    )
    return f"{signing_input}.{b64url(signer.sign(signing_input.encode()))}"


def _public_key(jwk: dict[str, Any]) -> ec.EllipticCurvePublicKey:
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise JwsError("key is not an EC P-256 JWK")
    x = int.from_bytes(b64url_decode(str(jwk["x"])), "big")
    y = int.from_bytes(b64url_decode(str(jwk["y"])), "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


def verify_compact(token: str, keys: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify an ES256 compact JWS against `keys` (a JWKS `keys` list) and return its claims.

    Checks only the signature, `alg` and `kid`; the caller checks the claims (`exp`, `aud`, ...).
    """
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        raise JwsError("not a compact JWS")
    try:
        header = json.loads(b64url_decode(parts[0]))
        claims = json.loads(b64url_decode(parts[1]))
        sig = b64url_decode(parts[2])
    except ValueError:
        raise JwsError("undecodable JWS") from None
    if not isinstance(header, dict) or header.get("alg") != ALG:
        raise JwsError("alg must be ES256")
    jwk = next((k for k in keys if k.get("kid") == header.get("kid")), None)
    if jwk is None:
        raise JwsError("unknown kid")
    if len(sig) != 2 * _COORD or not isinstance(claims, dict):
        raise JwsError("bad signature length or claims")
    der = encode_dss_signature(int.from_bytes(sig[:_COORD], "big"), int.from_bytes(sig[_COORD:], "big"))
    try:
        _public_key(jwk).verify(der, f"{parts[0]}.{parts[1]}".encode(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise JwsError("bad signature") from None
    return claims
