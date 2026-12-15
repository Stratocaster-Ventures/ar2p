"""Local end-to-end run of the mandate web: DynamoDB Local + the Pey simulator (TEST DOUBLE) + the real server
under uvicorn + the MCP service layer in-process on the same tables. Never AWS, never Pey.

    uv run --all-packages python scripts/mandate_web_e2e.py                      # scenario table
    uv run --all-packages --with playwright==1.58.0 python scripts/mandate_web_e2e.py --screens out/   # + screenshots

Phones are placeholders: 0000000001 (simulator pays after PEY_SIM_PAY_AFTER_SECONDS), 0000000009 (refused by the
CODI_TEST_PHONE guard). The simulator delivers its signed webhooks to the server, as Pey would.
"""

import argparse
import base64
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from local_tables import create_all, local_client

ROOT = Path(__file__).resolve().parents[1]
SIM, WEB = 8095, 8097
BASE = f"http://127.0.0.1:{WEB}"
PHONE = "0000000001"
STORES = [
    ("codi_push_tienda_demo", "Tienda Demo", "https://demo.example.com"),
    ("codi_push_tienda_dos", "Tienda Dos", "https://dos.example.com"),
]
rows: list[tuple[str, str, str]] = []


class Browser:
    """httpx with a hand-kept cookie jar: the server's cookies are `Secure`, which httpx won't send over http."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=BASE, timeout=20, follow_redirects=True)
        self.jar: dict[str, str] = {}

    def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        cookie = "; ".join(f"{k}={v}" for k, v in self.jar.items())
        r = self.http.request(method, url, headers={"cookie": cookie}, **kw)
        for c in r.headers.get_list("set-cookie"):
            k, v = c.split(";")[0].split("=", 1)
            self.jar[k] = v
        return r

    def get(self, url: str) -> httpx.Response:
        return self._send("GET", url)

    def post(self, url: str, data: dict[str, Any], form_from: str) -> httpx.Response:
        html = self.get(form_from).text
        hidden = dict(re.findall(r'name="(csrf|nonce)" value="([^"]+)"', html))
        return self._send("POST", url, data={**hidden, **data})


def wait_done(b: Browser, wait_path: str, timeout: float = 20) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = b.get(wait_path + "/status").json()
        if st["done"]:
            return str(st["status"])
        time.sleep(0.5)
    raise AssertionError(f"{wait_path} never settled")


def row(name: str, ok: bool, evidence: str) -> None:
    rows.append((name, "PASS" if ok else "FAIL", evidence))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {evidence}", flush=True)


def start(env: dict[str, str], log: Path) -> tuple[subprocess.Popen[bytes], subprocess.Popen[bytes]]:
    sim_env = env | {
        "PEY_SIM_PORT": str(SIM),
        "PEY_SIM_WEBHOOK_URL": f"{BASE}/webhooks/pey/platform",
        "PEY_SIM_PAY_AFTER_SECONDS": "2",
    }
    out = log.open("wb")
    sim = subprocess.Popen([sys.executable, "-m", "pey_sim"], env=sim_env, stdout=out, stderr=out)
    cmd = [sys.executable, "-m", "uvicorn", "ar2p_mandate_web.app:app", "--port", str(WEB), "--no-access-log"]
    web = subprocess.Popen(cmd, env=env, stdout=out, stderr=out)  # noqa: S603
    for _ in range(80):
        try:
            if httpx.get(f"{BASE}/healthz").status_code == 200 and httpx.get(
                f"http://127.0.0.1:{SIM}/healthz"
            ):
                return sim, web
        except httpx.HTTPError:
            time.sleep(0.25)
    raise SystemExit(f"servers didn't start; see {log}")


def scenarios(env: dict[str, str]) -> dict[str, Any]:
    from ar2p_mcp.deps import Deps, ToolFail
    from ar2p_mcp.service import Service

    os.environ.update(
        {k: v for k, v in env.items() if k.endswith("_TABLE") or k.startswith(("AWS_", "DYNAMODB"))}
    )
    os.environ["MANDATE_WEB_URL"] = BASE
    mcp = Service(Deps.from_env("platform.local"))
    b = Browser()
    expires = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()

    # 1. create → $0.01 paid (webhook) → active → code shown once
    form = {
        "phone": "00 0000 0001",
        "per_purchase": "1000",
        "per_day": "1500",
        "per_month": "3000",
        "stores": ["codi_push_tienda_demo"],
        "expires_on": expires,
        "consent": "yes",
    }
    r = b.post("/m/new", form, "/m/new")
    wait = str(r.url.path)
    mid = wait.split("/")[2]
    t0 = time.monotonic()
    status = wait_done(b, wait)
    page = b.post(f"/m/{mid}/code", {}, f"/m/{mid}")
    code = re.search(r"MDT-[0-9A-Z]{4}-[0-9A-Z]{4}", page.text).group(0)  # type: ignore[union-attr]
    again = b.post(f"/m/{mid}/code", {}, "/m/new")
    rules = mcp.get_spending_rules(code)
    row(
        "create → $0.01 paid → active + code shown once",
        status == "PAID" and rules.status == "active" and again.status_code == 410,
        f"push paid by webhook in {time.monotonic() - t0:.1f}s; MCP get_spending_rules status={rules.status}, "
        f"stores={[s.id for s in rules.stores or []]}; second reveal → {again.status_code}",
    )

    # 2. the agent asks for a store (MCP tool) → user taps Aprobar → paid → store allowed
    acc = mcp.request_store_access("codi_push_tienda_dos", code)
    path = acc.url.removeprefix(BASE) if acc.url else ""
    store_page = b.get(path)
    rid = path.split("req=")[1]
    r = b.post(f"/m/{mid}/stores/add", {"req": rid, "action": "approve"}, path)
    st = wait_done(b, str(r.url.path))
    rules = mcp.get_spending_rules(code)
    allowed = [s.id for s in rules.stores or []]
    pend = [p.status for p in rules.pending_store_requests or []]
    row(
        "add store (request_store_access → Aprobar → paid) → APPROVED",
        st == "PAID" and "codi_push_tienda_dos" in allowed and "Tienda Dos" in store_page.text,
        f"allowlist={allowed}; MCP pending_store_requests statuses={pend}",
    )

    # 3. edit that widens → bank approval → applied; narrowing → immediate
    edit = {
        "action": "save",
        "code": code,
        "per_purchase": "1200",
        "per_day": "2000",
        "per_month": "3000",
        "stores": allowed,
        "expires_on": expires,
    }
    r = b.post(f"/m/{mid}/edit", edit, f"/m/{mid}/edit")
    pending = mcp.get_spending_rules(code).limits
    st = wait_done(b, str(r.url.path))
    after = mcp.get_spending_rules(code).limits
    r2 = b.post(f"/m/{mid}/edit", edit | {"per_purchase": "900"}, f"/m/{mid}/edit")
    narrowed = mcp.get_spending_rules(code).limits
    row(
        "edit widen → $0.01 bank approval → applied; narrow → immediate",
        pending is not None
        and pending.per_purchase == "$1,000.00 MXN"
        and st == "PAID"
        and after is not None
        and after.per_purchase == "$1,200.00 MXN"
        and "Cambios guardados" in r2.text
        and narrowed is not None
        and narrowed.per_purchase == "$900.00 MXN",
        f"per_purchase before approval={pending and pending.per_purchase}, after paid={after and after.per_purchase}, "
        f"after narrowing={narrowed and narrowed.per_purchase}",
    )

    # 4. revoke with the code → the agent is refused
    r = b.post(f"/m/{mid}/edit", {"action": "revoke", "code": code}, f"/m/{mid}/edit")
    try:
        mcp.request_store_access("codi_push_tienda_demo", code)
        reason = "none"
    except ToolFail as e:
        reason = e.reason
    row(
        "revoke → MCP refuses MANDATE_NOT_ACTIVE",
        "Reglas revocadas" in r.text and reason == "MANDATE_NOT_ACTIVE",
        f"MCP request_store_access → {reason}",
    )

    # 5. guard: a phone other than CODI_TEST_PHONE never gets a push
    b2 = Browser()
    r = b2.post("/m/new", form | {"phone": "0000000009"}, "/m/new")
    row(
        "non-test phone refused by the Pey client guard",
        r.status_code == 502,
        f"HTTP {r.status_code}, no push",
    )
    return {"mid": mid}


def screens(out: Path) -> None:
    from playwright.sync_api import sync_playwright

    from ar2p_mcp.deps import Deps
    from ar2p_mcp.service import Service

    mcp = Service(Deps.from_env("platform.local"))
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2).new_page()

        def shot(name: str) -> None:  # one flow (the per-phone push limit is real), both widths per step
            for label, w, h in (("mobile", 390, 844), ("desktop", 1280, 900)):
                pg.set_viewport_size({"width": w, "height": h})
                pg.screenshot(path=str(out / f"{name}-{label}.png"), full_page=True)
            pg.set_viewport_size({"width": 390, "height": 844})

        pg.goto(f"{BASE}/m/new")
        shot("01-new")
        pg.click("button[type=submit]")
        shot("02-new-errors")
        pg.fill("#phone", PHONE)
        pg.fill("#per_purchase", "1000")
        pg.fill("#per_day", "1500")
        pg.check("input[value=codi_push_tienda_demo]")
        pg.check("input[name=consent]")
        pg.click("button[type=submit]")
        shot("03-wait-verify")
        pg.wait_for_selector("text=Ver mi código", timeout=20000)
        shot("04-verified")
        pg.click("text=Ver mi código")
        shot("05-code")
        code = pg.inner_text("#code")
        mid = pg.url.split("/")[4]
        pg.goto(f"{BASE}/m/{mid}")
        shot("06-mandate")
        pg.goto(f"{BASE}/m/{mid}/edit")
        shot("07-edit")
        acc = mcp.request_store_access("codi_push_tienda_dos", code)
        pg.goto(acc.url or "")
        shot("08-store-add")
        pg.click("button[value=approve]")
        shot("09-wait-store")
        pg.wait_for_selector("text=Tienda agregada", timeout=20000)
        shot("10-store-approved")
        pg.goto(f"{BASE}/m/{mid}/edit")
        pg.fill("#code_revoke", code)
        pg.click("button.btn-danger")
        shot("11-revoked")
        pg.goto(f"{BASE}/m/{mid}/a/apr_nope")
        shot("12-not-found")
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default=os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000"))
    ap.add_argument("--screens", type=Path)
    a = ap.parse_args()
    if os.environ.get("PEY_API_KEY"):
        raise SystemExit("PEY_API_KEY is set; this run never needs it")
    db = local_client(a.endpoint)
    tables = create_all(db, f"feat-mandate-web-e2e-{uuid.uuid4().hex[:6]}-")
    from ar2p_mcp.dynamo import DynamoMerchants
    from ar2p_mcp.stores import MerchantRecord

    for sid, name, url in STORES:
        DynamoMerchants(db, tables["MERCHANTS_TABLE"]).put(
            MerchantRecord(
                id=sid,
                name=name,
                ucp_endpoint=f"{url}/ucp",
                profile_url=f"{url}/.well-known/ucp",
                url=url,
                verified=True,
            )
        )
    secret = "whsec_" + base64.b64encode(os.urandom(24)).decode()  # generated per run, never logged
    env = (
        {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "VIRTUAL_ENV", "PYTHONPATH"}}
        | tables
        | {
            "STAGE": "local",
            "DYNAMODB_ENDPOINT": a.endpoint,
            "AWS_REGION": "us-east-1",
            "AWS_DEFAULT_REGION": "us-east-1",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_SECRET_ACCESS_KEY": "local",
            "PEY_BASE_URL": f"http://127.0.0.1:{SIM}",
            "CODI_TEST_PHONE": PHONE,
            "PEY_WEBHOOK_SECRET": secret,
            "PEY_SIM_WEBHOOK_SECRET": secret,
            "ISSUER": BASE,
            "PYTHONUNBUFFERED": "1",
        }
    )
    log = ROOT / ".e2e-mandate-web.log"
    sim, web = start(env, log)
    try:
        scenarios(env)
        if a.screens:
            screens(a.screens)
    finally:
        web.terminate()
        sim.terminate()
    print("\n| Scenario | Result | Evidence |\n|---|---|---|")
    for r in rows:
        print(f"| {r[0]} | {r[1]} | {r[2]} |")
    print(f"\nserver + simulator log: {log}")
    sys.exit(0 if all(r[1] == "PASS" for r in rows) else 1)


if __name__ == "__main__":
    main()
