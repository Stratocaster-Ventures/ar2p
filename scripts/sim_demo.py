"""Run two Pey simulators (TEST DOUBLES) behind cloudflared quick tunnels, for a demo on a deployed stage (ADR 009).

One simulator stands in for the platform key, one for a store's key. Each signs its webhooks with that key's
real webhook secret, read here at start-up and never printed, so the deployed endpoints verify them unchanged.
The deployed Lambdas send the simulator a fake key (ADR 009), so no real key crosses a tunnel.

    eval "$(aws configure export-credentials --profile <profile> --format env)"
    AWS_DEFAULT_REGION=<region> uv run --all-packages python scripts/sim_demo.py \\
        --platform-hook-url https://<platform>/webhooks/pey/platform --platform-secret-id /dev/ar2p/pey-webhook-secret \\
        --store-hook-url https://<app>/pey/webhooks/<shopKey> --shops-table <Shops table> --shop <shop>.myshopify.com

The store's secret can't be decrypted outside its Lambdas (key policy), so pass it as PEY_SIM_STORE_SECRET
(`read -s "PEY_SIM_STORE_SECRET?whsec: "; export PEY_SIM_STORE_SECRET`). It prints the two tunnel URLs (also in
<logs>/urls.txt) and the `cdk deploy -c pey_base_url=…` line for each stack, then runs until
Ctrl-C. Every simulated payment is fake: label it as simulated in any video.
"""

# ruff: noqa: E501, S603, S607 - an operator script: wide usage text, runs cloudflared and the simulator
import argparse
import base64
import binascii
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import boto3

TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def check_secret(secret: str, name: str) -> None:
    """Fail before starting anything if it isn't a Standard Webhooks secret (never prints the value)."""
    body = secret.removeprefix("whsec_")
    try:
        ok = secret.startswith("whsec_") and len(base64.b64decode(body, validate=True)) >= 16
    except binascii.Error:
        ok = False
    if not ok:
        raise SystemExit(
            f"{name} is not a whsec_ + base64 secret ({len(body)} chars after whsec_); re-copy it"
        )


def platform_secret(secret_id: str) -> str:
    return str(boto3.client("secretsmanager").get_secret_value(SecretId=secret_id)["SecretString"])


def store_secret(table: str, shop: str) -> str:
    # The stage CMK lets only the app's Lambdas decrypt, so an operator types the secret instead (hidden prompt).
    typed = "".join(os.environ.get("PEY_SIM_STORE_SECRET", "").split())  # drop stray spaces and newlines
    if typed:
        check_secret(typed, "PEY_SIM_STORE_SECRET")
        return typed
    item = boto3.client("dynamodb").get_item(TableName=table, Key={"shop": {"S": shop}})["Item"]
    blob = item["peyWebhookSecret"]["B"]
    ctx = {"shop": shop, "attr": "peyWebhookSecret"}
    return boto3.client("kms").decrypt(CiphertextBlob=blob, EncryptionContext=ctx)["Plaintext"].decode()


def start_sim(port: int, hook_url: str, secret: str, pay_after: str, log: Path) -> subprocess.Popen[bytes]:
    env = os.environ | {
        "PEY_SIM_PORT": str(port),
        "PEY_SIM_WEBHOOK_URL": hook_url,
        "PEY_SIM_WEBHOOK_SECRET": secret,
        "PEY_SIM_PAY_AFTER_SECONDS": pay_after,
    }
    return subprocess.Popen(
        [sys.executable, "-m", "pey_sim"], env=env, stdout=log.open("ab"), stderr=subprocess.STDOUT
    )


def start_tunnel(port: int, log: Path, procs: list[subprocess.Popen[bytes]]) -> str:
    """Start a quick tunnel and return its URL. Every cloudflared started is in `procs` at once, so the caller's
    cleanup stops it even if this raises or the operator hits Ctrl-C mid-wait."""
    for attempt in range(5):  # trycloudflare answers 429 when quick tunnels are requested too fast
        log.write_text("")
        proc = subprocess.Popen(
            ["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
            stdout=subprocess.DEVNULL,
            stderr=log.open("ab"),
        )
        procs.append(proc)
        for _ in range(60):  # cloudflared prints the quick-tunnel URL to stderr within a few seconds
            time.sleep(1)
            found = TUNNEL_URL.search(log.read_text(errors="replace"))
            if found:
                return found.group(0)
            if proc.poll() is not None:
                break
        proc.terminate()
        if attempt < 4:
            time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"no tunnel URL from cloudflared (see {log})")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--platform-hook-url", required=True)
    ap.add_argument("--platform-secret-id", required=True)
    ap.add_argument("--store-hook-url", required=True)
    ap.add_argument("--shops-table", required=True)
    ap.add_argument("--shop", required=True)
    ap.add_argument("--pay-after", default="8", help="seconds before the simulator 'approves' a push")
    ap.add_argument("--logs", default=".sim-demo", help="log directory (simulator and cloudflared output)")
    a = ap.parse_args(argv)
    logs = Path(a.logs)
    logs.mkdir(exist_ok=True)
    for f in logs.glob("*.log"):
        f.unlink()
    secrets = {
        "platform": platform_secret(a.platform_secret_id),
        "store": store_secret(a.shops_table, a.shop),
    }
    for name, value in secrets.items():
        check_secret(value, f"the {name} webhook secret")
    procs: list[subprocess.Popen[bytes]] = []
    try:
        procs.append(start_sim(8090, a.platform_hook_url, secrets["platform"], a.pay_after,
                               logs / "sim-platform.log"))  # fmt: skip
        procs.append(start_sim(8091, a.store_hook_url, secrets["store"], a.pay_after,
                               logs / "sim-store.log"))  # fmt: skip
        platform_url = start_tunnel(8090, logs / "tunnel-platform.log", procs)
        store_url = start_tunnel(8091, logs / "tunnel-store.log", procs)
        (logs / "urls.txt").write_text(f"platform={platform_url}\nstore={store_url}\n")
        print(f"platform simulator: {platform_url}\nstore simulator:    {store_url}\n")
        print(f"ar2p/infra:          cdk deploy -c stage=dev -c pey_base_url={platform_url} ...")
        print(
            f"ar2p-checkout/infra: cdk deploy -c stage=dev -c pey_base_url={store_url} -c shopifyClientId=..."
        )
        print("\nRunning. Ctrl-C stops the simulators and tunnels; then redeploy without pey_base_url.")
        while all(p.poll() is None for p in procs):
            time.sleep(2)
        print("a simulator or tunnel exited; see", logs, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:  # a public tunnel must never outlive this script
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
