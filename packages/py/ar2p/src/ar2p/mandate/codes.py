"""Mandate codes: shown once, stored only as an Argon2id hash.

See docs/architecture.md §4.2 and docs/features/mcp-server.md §2.

Format `MDT-XXXX-XXXX`, 8 Crockford base32 chars (40 bits) as in the documented example `MDT-7K2Q-9XD4`.
The first 4 random chars are the lookup prefix (`codePrefix`, via a GSI); the hash proves the rest.
Never log a code: `NewCode.code` is a `SecretStr`.
"""

import secrets
from functools import cache
from typing import NamedTuple

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import SecretStr

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U
RANDOM_CHARS = 8
PREFIX_CHARS = 4
_READ_AS = str.maketrans({"O": "0", "I": "1", "L": "1"})  # Crockford decoding of look-alikes

_hasher = PasswordHasher()  # argon2-cffi defaults are Argon2id (RFC 9106 low-memory profile)


class NewCode(NamedTuple):
    code: SecretStr  # show to the user once, then drop
    prefix: str  # store as codePrefix
    hash: str  # store as codeHash


def normalize_code(raw: str) -> str | None:
    """Return the 8 random chars, uppercase and Crockford-decoded, or None if it isn't a mandate code.

    Accepts `MDT-7K2Q-9XD4`, `mdt 7k2q 9xd4`, `7K2Q9XD4` (users paste codes in odd shapes).
    """
    if not isinstance(raw, str):
        return None
    s = "".join(raw.split()).replace("-", "").upper()
    s = s.removeprefix("MDT").translate(_READ_AS)
    if len(s) != RANDOM_CHARS or any(c not in ALPHABET for c in s):
        return None
    return s


def format_code(body: str) -> str:
    return f"MDT-{body[:4]}-{body[4:]}"


def generate_code() -> NewCode:
    body = "".join(secrets.choice(ALPHABET) for _ in range(RANDOM_CHARS))
    return NewCode(SecretStr(format_code(body)), body[:PREFIX_CHARS], _hasher.hash(body))


def code_prefix(raw: str) -> str | None:
    """The lookup key for a pasted code, or None if it can't be a code (don't even query)."""
    body = normalize_code(raw)
    return None if body is None else body[:PREFIX_CHARS]


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_hex(16))


def verify_code(raw: str, stored_hash: str | None) -> bool:
    """True only if `raw` is the code behind `stored_hash`. argon2's verify compares in constant time.

    Pass `stored_hash=None` when the prefix lookup found no mandate: Argon2 still runs (on a dummy hash),
    so an unknown prefix and a wrong code take the same time and don't reveal which prefixes exist.
    Callers must still rate-limit attempts (docs/features/mcp-server.md §2: 5 per fixed 15-min window per
    prefix).
    Malformed input returns False without hashing; its shape is public, so timing reveals nothing.
    """
    body = normalize_code(raw)
    if body is None:
        return False
    try:
        return _hasher.verify(stored_hash or _dummy_hash(), body) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
