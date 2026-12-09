"""Wiring from the environment: DynamoDB + KMS + Secrets Manager on Lambda; memory or DynamoDB Local + the Pey
simulator locally. The real-money guards stay in `PeyClient`: outside prod only `CODI_TEST_PHONE` and $0.01.
"""

import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import SecretStr

from ar2p.jws import KmsSigner, LocalSigner, Signer
from ar2p.pey import PeyClient, PeyError, PeyGuardError, PushCreated, Transaction
from ar2p.webhooks import DedupeStore, DynamoDedupeStore, InMemoryDedupeStore
from ar2p_mandate_web.app import WebDeps
from ar2p_mandate_web.flows import Flows, Pey
from ar2p_mandate_web.repo import MemoryApprovals, MemoryMandates
from ar2p_mcp.stores import (
    KmsPhoneCipher,
    LocalPhoneCipher,
    MemoryLimiter,
    MemoryMerchants,
    MemoryStoreRequests,
)

SIM_KEY = "sim-key-not-real"


class NoPey:
    """A stage with no Pey configured (deployed dev without a simulator URL): every push fails closed."""

    def create_push(self, **_: Any) -> PushCreated:
        raise PeyGuardError("no Pey base URL for this stage")

    def get_transaction(self, transaction_id: str) -> Transaction:
        raise PeyError(None, "NOT_CONFIGURED", "no Pey base URL for this stage")


def pey_client(env: Mapping[str, str]) -> Pey:
    """The platform key's client. Outside prod, a `PEY_BASE_URL` (a Pey double) gets a fake key; else the
    key comes from Secrets Manager. Live Pey in prod, or outside prod only with the `PEY_LIVE=1` opt-in
    (ADR 008), where the client still allows only `CODI_TEST_PHONE` and $0.01."""
    stage = env.get("STAGE", "local")
    base = env.get("PEY_BASE_URL", "")
    test_phone = env.get("CODI_TEST_PHONE")
    allowed = {test_phone} if test_phone else None
    common: dict[str, Any] = {"stage": stage, "allowed_phones": allowed, "max_live_amount": Decimal("0.01")}
    if base and stage != "prod":
        # A Pey double never sees the real key. The hosted one (ADR 010) wants its stage token; a local or
        # tunnelled one takes any bearer.
        token = env.get("PEY_SIM_TOKEN_SECRET_ARN")
        if token:
            import boto3  # type: ignore[import-untyped]

            key = boto3.client("secretsmanager").get_secret_value(SecretId=token)["SecretString"]
            return PeyClient(SecretStr(key), base_url=base, **common)
        return PeyClient(SecretStr(SIM_KEY), base_url=base, **common)
    opted_in = env.get("PEY_LIVE") == "1" and stage != "prod"
    if opted_in and not test_phone:
        raise PeyGuardError("PEY_LIVE=1 outside prod needs CODI_TEST_PHONE")
    if stage != "prod" and not opted_in:
        return NoPey()
    import boto3

    key = boto3.client("secretsmanager").get_secret_value(SecretId=env["PEY_KEY_SECRET_ARN"])["SecretString"]
    return PeyClient(SecretStr(key), live=True, **common)  # prod, or the opt-in with its guards


def memory(issuer: str, pey: Pey, clock: Callable[[], datetime] | None = None, **over: Any) -> WebDeps:
    """In-memory wiring for tests and a quick local run."""
    parts: dict[str, Any] = {
        "mandates": MemoryMandates(),
        "approvals": MemoryApprovals(),
        "merchants": MemoryMerchants(),
        "store_requests": MemoryStoreRequests(),
        "limiter": MemoryLimiter(),
        "phones": LocalPhoneCipher(),
        "signer": LocalSigner.generate(),
    } | over
    flows = Flows(pey=pey, issuer=issuer, clock=clock or (lambda: datetime.now(UTC)), **parts)
    return WebDeps(flows=flows, dedupe=InMemoryDedupeStore(), webhook_secret=None)


def from_env() -> WebDeps:
    env = os.environ
    issuer = env.get("ISSUER") or f"https://{env.get('PLATFORM_HOST', 'localhost')}"
    pey = pey_client(env)
    secret = env.get("PEY_WEBHOOK_SECRET")  # local runs only (a generated test secret)
    if "MANDATES_TABLE" not in env:
        if env.get("STAGE") in {"dev", "prod"}:
            raise RuntimeError("deployed stages need DynamoDB tables")
        deps = memory(issuer, pey)
        deps.webhook_secret = secret
        return deps
    import boto3

    from ar2p_mandate_web.dynamo_repo import DynamoApprovals, DynamoMandates
    from ar2p_mcp.dynamo import DynamoLimiter, DynamoMerchants, DynamoStoreRequests

    ddb = boto3.client("dynamodb", endpoint_url=env.get("DYNAMODB_ENDPOINT") or None)
    if env.get("SIGNING_KEY_ID"):
        kms = boto3.client("kms")
        signer: Signer = KmsSigner(kms, env["SIGNING_KEY_ID"], kid=env.get("SIGNING_KID", "ar2p-platform-1"))
        phones: Any = KmsPhoneCipher(kms, env["DATA_KEY_ID"])
        secret = boto3.client("secretsmanager").get_secret_value(SecretId=env["PEY_WEBHOOK_SECRET_ARN"])[
            "SecretString"
        ]
    elif env.get("STAGE") in {"dev", "prod"}:
        raise RuntimeError("deployed stages sign with KMS: set SIGNING_KEY_ID and DATA_KEY_ID")
    else:  # local run against DynamoDB Local
        signer, phones = LocalSigner.generate(), LocalPhoneCipher()
    flows = Flows(
        mandates=DynamoMandates(ddb, env["MANDATES_TABLE"]),
        approvals=DynamoApprovals(ddb, env["APPROVALS_TABLE"]),
        merchants=DynamoMerchants(ddb, env["MERCHANTS_TABLE"]),
        store_requests=DynamoStoreRequests(ddb, env["STORE_REQUESTS_TABLE"]),
        limiter=DynamoLimiter(ddb, env["RATE_LIMITS_TABLE"]),
        phones=phones,
        signer=signer,
        pey=pey,
        issuer=issuer,
        clock=lambda: datetime.now(UTC),
    )
    dedupe: DedupeStore = DynamoDedupeStore(ddb, env["EVENTS_TABLE"])
    return WebDeps(flows=flows, dedupe=dedupe, webhook_secret=secret)
