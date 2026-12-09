"""Register (or update) a store in the `Merchants` table: what list_stores shows.

A store is written `verified` only if its UCP profile advertises `dev.ar2p.codi_push` with this handler id
and a REST `dev.ucp.shopping` endpoint (mcp-server.md §7). The endpoint comes from the profile, never by hand.

    # the demo store, once its UCP endpoint exists (until then: --demo prints the placeholder and exits)
    uv run python scripts/register_merchant.py --demo \\
        --profile-url https://<APP_HOST>/s/<shopKey>/ucp/profile \\
        --table <MerchantsTable output>  [--endpoint-url http://localhost:8011]

Writing to a deployed table needs AWS credentials (the operator's); no money is involved.
"""

import argparse
import sys
from typing import Any

import httpx

from ar2p.ucp import CODI_PUSH
from ar2p_mcp.dynamo import DynamoMerchants
from ar2p_mcp.stores import MerchantRecord

DEMO = {"id": "codi_push_tienda_demo", "name": "AR2P Tienda Demo", "url": None}
PLACEHOLDER = "https://REPLACE-ME.invalid/s/<shopKey>/ucp/profile"


def check_profile(profile: dict[str, Any], handler_id: str) -> str:
    """Return the REST endpoint if the profile advertises our handler with this id, else raise ValueError."""
    ucp = profile.get("ucp", {})
    ids = [h.get("id") for h in ucp.get("payment_handlers", {}).get(CODI_PUSH, [])]
    if handler_id not in ids:
        raise ValueError(f"profile does not advertise {CODI_PUSH} with id {handler_id!r} (found {ids})")
    rest = [s for s in ucp.get("services", {}).get("dev.ucp.shopping", []) if s.get("transport") == "rest"]
    if len(rest) != 1 or not str(rest[0].get("endpoint", "")).startswith("https://"):
        raise ValueError("profile must have exactly one https REST dev.ucp.shopping endpoint")
    return str(rest[0]["endpoint"])


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="register ar2p-tienda-demo")
    ap.add_argument("--id", help="the store's codi_push handler instance id")
    ap.add_argument("--name")
    ap.add_argument("--url", help="store home page (shown to the agent)")
    ap.add_argument("--profile-url", default=PLACEHOLDER)
    ap.add_argument("--table", required=True)
    ap.add_argument("--endpoint-url", help="DynamoDB Local URL; omit for AWS")
    a = ap.parse_args(argv)
    ident = DEMO if a.demo else {"id": a.id, "name": a.name, "url": a.url}
    if not ident["id"] or not ident["name"]:
        ap.error("--id and --name (or --demo) are required")
    if "REPLACE-ME" in a.profile_url:
        print(f"{ident['id']}: no UCP profile URL yet (placeholder {PLACEHOLDER}); nothing written.")
        return 2
    profile = httpx.get(a.profile_url, timeout=10).raise_for_status().json()
    endpoint = check_profile(profile, str(ident["id"]))
    import boto3

    rec = MerchantRecord(
        id=str(ident["id"]),
        name=str(ident["name"]),
        ucp_endpoint=endpoint,
        profile_url=a.profile_url,
        url=ident["url"],
        verified=True,
    )
    DynamoMerchants(boto3.client("dynamodb", endpoint_url=a.endpoint_url), a.table).put(rec)
    print(f"registered {rec.id} -> {rec.ucp_endpoint}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
