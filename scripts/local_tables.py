"""Create the platform's DynamoDB tables in DynamoDB Local (never real AWS), with a name prefix per run.

Key schemas mirror `infra/ar2p_infra/platform_stack.py`; the infra tests check they agree.

    uv run python scripts/local_tables.py --endpoint http://localhost:8011 --prefix mytest-
"""

import argparse
from typing import Any

# logical name -> (partition key, sort key or None, GSIs as {name: (pk, sk or None)})
TABLES: dict[str, tuple[str, str | None, dict[str, tuple[str, str | None]]]] = {
    "Mandates": ("mandateId", None, {"byCodePrefix": ("codePrefix", None)}),
    "Spends": ("mandateId", "sk", {}),
    "Merchants": ("merchantId", None, {}),
    "AgentCheckouts": ("checkoutId", None, {"byMandate": ("mandateId", None)}),
    "StoreRequests": ("requestId", None, {"byMandate": ("mandateId", "createdAt")}),
    "RateLimits": ("key", None, {}),
    "Approvals": ("approvalId", None, {}),
    "Events": ("eventKey", None, {}),
    "OAuthGrants": ("pk", None, {}),
}
ENV = {
    "Mandates": "MANDATES_TABLE",
    "Spends": "SPENDS_TABLE",
    "Merchants": "MERCHANTS_TABLE",
    "AgentCheckouts": "CHECKOUTS_TABLE",
    "StoreRequests": "STORE_REQUESTS_TABLE",
    "RateLimits": "RATE_LIMITS_TABLE",
    "Approvals": "APPROVALS_TABLE",
    "Events": "EVENTS_TABLE",
    "OAuthGrants": "OAUTH_TABLE",
}


def local_client(endpoint: str) -> Any:
    import boto3

    if not endpoint.startswith(("http://localhost", "http://127.0.0.1")):
        raise SystemExit(f"refusing {endpoint}: DynamoDB Local only")
    return boto3.client(
        "dynamodb",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",  # noqa: S106 (DynamoDB Local ignores credentials)
    )


def create_all(client: Any, prefix: str) -> dict[str, str]:
    """Create every table (idempotent); return env var -> table name."""
    existing = set(client.list_tables()["TableNames"])
    for name, (pk, sk, gsis) in TABLES.items():
        table = prefix + name
        if table in existing:
            continue
        attrs = {pk, *(k for k in (sk,) if k)} | {k for g in gsis.values() for k in g if k}
        keys = [{"AttributeName": pk, "KeyType": "HASH"}] + (
            [{"AttributeName": sk, "KeyType": "RANGE"}] if sk else []
        )
        kw: dict[str, Any] = {
            "TableName": table,
            "KeySchema": keys,
            "AttributeDefinitions": [{"AttributeName": a, "AttributeType": "S"} for a in sorted(attrs)],
            "BillingMode": "PAY_PER_REQUEST",
        }
        if gsis:
            kw["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": g,
                    "KeySchema": [{"AttributeName": gp, "KeyType": "HASH"}]
                    + ([{"AttributeName": gs, "KeyType": "RANGE"}] if gs else []),
                    "Projection": {"ProjectionType": "ALL"},
                }
                for g, (gp, gs) in gsis.items()
            ]
        client.create_table(**kw)
    return {ENV[n]: prefix + n for n in TABLES}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://localhost:8000")
    ap.add_argument("--prefix", required=True)
    a = ap.parse_args()
    for k, v in create_all(local_client(a.endpoint), a.prefix).items():
        print(f"{k}={v}")
