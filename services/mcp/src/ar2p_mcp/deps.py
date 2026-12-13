"""Everything a tool needs, injected: stores, signer, clock, and a UCP client per merchant.

`Deps.from_env()` wires DynamoDB + KMS when the table env vars are set (Lambda), and in-memory stores with an
ephemeral local key otherwise (tests, local dev). Prod refuses the in-memory wiring.
"""

import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ar2p.jws import KmsSigner, LocalSigner, Signer
from ar2p.mandate import DynamoSpendStore, InMemorySpendStore, SpendStore
from ar2p.ucp import UcpClient
from ar2p_mcp.stores import (
    CheckoutStore,
    GrantStore,
    KmsPhoneCipher,
    Limiter,
    LocalPhoneCipher,
    MandateStore,
    MemoryCheckouts,
    MemoryGrants,
    MemoryLimiter,
    MemoryMandates,
    MemoryMerchants,
    MemoryStoreRequests,
    MerchantRecord,
    MerchantStore,
    PhoneCipher,
    StoreRequestStore,
)

logger = logging.getLogger("ar2p.mcp")


class ToolFail(Exception):
    """A tool outcome that is an error for the agent: becomes `isError: true` with a `reason` code."""

    def __init__(self, reason: str, message: str, **extra: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = message
        self.extra = extra


@dataclass
class Deps:
    merchants: MerchantStore
    mandates: MandateStore
    checkouts: CheckoutStore
    store_requests: StoreRequestStore
    limiter: Limiter
    spends: SpendStore
    phones: PhoneCipher
    signer: Signer
    platform_host: str
    mandate_web_url: str
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    grants: GrantStore = field(default_factory=MemoryGrants)  # OAuth (oauth.py); Dynamo on Lambda
    ucp_factory: Callable[[MerchantRecord], UcpClient] | None = None

    @property
    def issuer(self) -> str:
        return f"https://{self.platform_host}"

    @property
    def profile_url(self) -> str:
        return f"{self.issuer}/.well-known/ucp"

    def ucp(self, store: MerchantRecord) -> UcpClient:
        if self.ucp_factory is not None:
            return self.ucp_factory(store)
        return UcpClient(store.ucp_endpoint, agent_profile_url=self.profile_url)

    @classmethod
    def memory(cls, platform_host: str, **overrides: Any) -> "Deps":
        base: dict[str, Any] = {
            "merchants": MemoryMerchants(),
            "mandates": MemoryMandates(),
            "checkouts": MemoryCheckouts(),
            "store_requests": MemoryStoreRequests(),
            "limiter": MemoryLimiter(),
            "spends": InMemorySpendStore(),
            "phones": LocalPhoneCipher(),
            "signer": LocalSigner.generate(),
            "platform_host": platform_host,
            "mandate_web_url": f"https://{platform_host}",
        }
        return cls(**(base | overrides))

    @classmethod
    def from_env(cls, platform_host: str) -> "Deps":
        env = os.environ
        web = env.get("MANDATE_WEB_URL") or f"https://{platform_host}"
        if "MERCHANTS_TABLE" not in env:
            if env.get("STAGE") == "prod":
                raise RuntimeError("prod needs DynamoDB tables and the KMS signing key")
            return cls.memory(platform_host, mandate_web_url=web)
        import boto3  # type: ignore[import-untyped]

        from ar2p_mcp.dynamo import (
            DynamoCheckouts,
            DynamoGrants,
            DynamoLimiter,
            DynamoMandates,
            DynamoMerchants,
            DynamoStoreRequests,
        )

        ddb = boto3.client("dynamodb", endpoint_url=env.get("DYNAMODB_ENDPOINT") or None)
        if env.get("OAUTH_ISSUER") and not env.get("OAUTH_TABLE"):
            # In memory, OAuth state would live on one Lambda instance and /token would land on another.
            raise RuntimeError("OAUTH_ISSUER needs OAUTH_TABLE (DynamoDB)")
        if env.get("SIGNING_KEY_ID"):
            kms = boto3.client("kms")
            signer: Signer = KmsSigner(
                kms, env["SIGNING_KEY_ID"], kid=env.get("SIGNING_KID", "ar2p-platform-1")
            )
            phones: PhoneCipher = KmsPhoneCipher(kms, env["DATA_KEY_ID"])
        elif env.get("STAGE") in {"dev", "prod"}:
            raise RuntimeError("deployed stages sign with KMS: set SIGNING_KEY_ID and DATA_KEY_ID")
        else:  # local run against DynamoDB Local
            signer, phones = LocalSigner.generate(), LocalPhoneCipher()
        return cls(
            merchants=DynamoMerchants(ddb, env["MERCHANTS_TABLE"]),
            mandates=DynamoMandates(ddb, env["MANDATES_TABLE"]),
            checkouts=DynamoCheckouts(ddb, env["CHECKOUTS_TABLE"]),
            store_requests=DynamoStoreRequests(ddb, env["STORE_REQUESTS_TABLE"]),
            limiter=DynamoLimiter(ddb, env["RATE_LIMITS_TABLE"]),
            grants=DynamoGrants(ddb, env["OAUTH_TABLE"]) if env.get("OAUTH_TABLE") else MemoryGrants(),
            spends=DynamoSpendStore(ddb, env["SPENDS_TABLE"]),
            phones=phones,
            signer=signer,
            platform_host=platform_host,
            mandate_web_url=web,
        )


def mandate_hash(mandate_id: str | None) -> str | None:
    return None if mandate_id is None else hashlib.sha256(mandate_id.encode()).hexdigest()[:12]


# The ar2p library's own loggers: push create/recover/retry (ar2p.pey), webhook dedupe (ar2p.webhooks).
# Without a handler their INFO lines are dropped and warnings reach stderr as bare text. They keep
# propagating: in Lambda the root logger has no handler, and in tests caplog needs them.
LIBRARY_LOGGERS = ("ar2p.pey", "ar2p.webhooks")


class JsonFormatter(logging.Formatter):
    """One JSON object per line; only fields passed in `extra=` (never message interpolation of data)."""

    _KEYS = (
        *("event", "tool", "mandate", "store", "reason", "ms", "checkout", "state", "error"),
        # the library's push and webhook events (LIBRARY_LOGGERS); `phone` arrives masked (mask_phone)
        *("chargeId", "transactionId", "phone", "path", "status", "attempt", "fields", "webhookId"),
        *("client", "redirect_host"),  # OAuth: public client ids and hosts, never codes or tokens
    )

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        out |= {k: getattr(record, k) for k in self._KEYS if hasattr(record, k)}
        if record.exc_info:
            out["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(out)


def configure_logging() -> None:
    for name in (logger.name, *LIBRARY_LOGGERS):
        log = logging.getLogger(name)
        if not any(isinstance(h.formatter, JsonFormatter) for h in log.handlers):
            h = logging.StreamHandler(sys.stdout)
            h.setFormatter(JsonFormatter())
            log.addHandler(h)
        log.setLevel(logging.INFO)
    logger.propagate = False


def elapsed_ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
