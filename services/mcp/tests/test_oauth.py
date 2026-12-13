"""OAuth sign-in on /mcp/auth (ADR 011) end to end over real HTTP, on in-memory grants and DynamoDB Local.

A real uvicorn app (as Lambda Web Adapter runs it), the SDK's own client `OAuthClientProvider` and a scripted
browser. No network beyond 127.0.0.1, no Pey. DynamoDB Local: `DYNAMODB_ENDPOINT` (default :8000); unreachable
skips locally and FAILS when `CI` is set (same rule as test_stores.py).
"""

import base64
import hashlib
import itertools
import json
import os
import secrets
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
import uvicorn
from local_tables import create_all, local_client
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

from ar2p_mcp.deps import Deps
from ar2p_mcp.dynamo import DynamoGrants, DynamoMandates
from ar2p_mcp.oauth import AUTH_PATH, LOGIN_PER_IP, REGISTER_PER_IP, MandateOAuth
from ar2p_mcp.server import create_app
from ar2p_mcp.service import Service
from tests.mcp_world import Clock, make_mandate

CIMD_URL = "https://client.example/mcp-client.json"
REDIRECT = "http://127.0.0.1:1/callback"  # never served: the browser below stops at the redirect
ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT", "http://localhost:8000")


def _dynamo() -> dict[str, Any]:
    client = local_client(ENDPOINT)
    try:
        client.list_tables()
    except Exception:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"DynamoDB Local not reachable at {ENDPOINT}")
    names = create_all(client, f"feat-mcp-oauth-{uuid.uuid4().hex[:6]}-")
    return {
        "grants": DynamoGrants(client, names["OAUTH_TABLE"]),
        "mandates": DynamoMandates(client, names["MANDATES_TABLE"]),
    }


@pytest.fixture(scope="module", params=["memory", "dynamo"])
def env(request: pytest.FixtureRequest) -> Iterator[dict[str, Any]]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    over = _dynamo() if request.param == "dynamo" else {}
    deps = Deps.memory("127.0.0.1", clock=Clock(), **over)
    code, mid = make_mandate(deps)
    cimd = {"client_id": CIMD_URL, "client_name": "Cliente CIMD", "redirect_uris": [REDIRECT]}
    oauth = MandateOAuth(Service(deps), base, cimd=lambda u: dict(cimd) if u == CIMD_URL else {})
    server = uvicorn.Server(uvicorn.Config(create_app("127.0.0.1", deps, oauth=oauth), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield {"base": base, "code": code, "mid": mid, "oauth": oauth, "deps": deps}
    server.should_exit = True
    thread.join(5)


_ips = itertools.count(1)


def ip(addr: str | None = None) -> dict[str, str]:
    """A fresh caller IP per flow, where Lambda Web Adapter puts API Gateway's sourceIp: limits never mix."""
    src = addr or f"2001:db8::{next(_ips):x}"
    return {"x-amzn-request-context": json.dumps({"http": {"sourceIp": src}})}


class Memory:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client = client_info


def login(
    b: httpx.Client, base: str, authorize_location: str, mandate_code: str, h: dict[str, str]
) -> httpx.Response:
    """Open our login page (authorize sent us there) and submit the code like a person would."""
    page = b.get(authorize_location)
    assert page.status_code == 200, page.text
    tx = parse_qs(urlsplit(str(page.url)).query)["tx"][0]
    csrf = next(c.value for c in b.cookies.jar if c.name == "ar2p_oauth")
    return b.post(
        base + "/oauth/login", data={"tx": tx, "csrf": csrf, "mandate_code": mandate_code}, headers=h
    )


def browser(base: str, mandate_code: str) -> tuple[Any, Any]:
    got: dict[str, AuthorizationCodeResult] = {}

    async def redirect(url: str) -> None:
        with httpx.Client() as b:
            r = b.get(url)
            assert urlsplit(r.headers["location"]).path == "/oauth/login", r.headers["location"]
            r = login(b, base, r.headers["location"], mandate_code, ip())
            assert r.status_code == 303, r.text
            q = parse_qs(urlsplit(r.headers["location"]).query)
            got["r"] = AuthorizationCodeResult(code=q["code"][0], state=q["state"][0], iss=q["iss"][0])

    async def callback() -> AuthorizationCodeResult:
        return got["r"]

    return redirect, callback


async def connect(
    env: dict[str, Any], store: Memory, cimd: bool = False, code: str | None = None
) -> dict[str, Any]:
    meta = OAuthClientMetadata(
        client_name="Script", redirect_uris=[REDIRECT], token_endpoint_auth_method="none"
    )  # type: ignore[list-item]
    redirect, callback = browser(env["base"], code or env["code"])
    auth = OAuthClientProvider(
        env["base"] + AUTH_PATH,
        meta,
        store,
        redirect,
        callback,
        client_metadata_url=CIMD_URL if cimd else None,
    )
    async with Client(
        streamable_http_client(env["base"] + AUTH_PATH, http_client=httpx2.AsyncClient(auth=auth))
    ) as c:
        assert len((await c.list_tools()).tools) == 10
        r = await c.call_tool("get_spending_rules", {})
        assert not r.is_error, r.content
        return dict(r.structured_content or {})


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def manual_code(env: dict[str, Any], code: str | None = None) -> dict[str, str]:
    """DCR + authorize + login by hand; returns what the client needs at /token."""
    base, h = env["base"], ip()
    with httpx.Client() as b:
        reg = b.post(
            base + "/register", json={"redirect_uris": [REDIRECT], "client_name": "Prueba"}, headers=h
        )
        assert reg.status_code == 201, reg.text
        verifier, challenge = pkce()
        q = {
            "response_type": "code",
            "client_id": reg.json()["client_id"],
            "redirect_uri": REDIRECT,
            "state": "st",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": base + AUTH_PATH,
        }
        r = login(b, base, b.get(base + "/authorize", params=q).headers["location"], code or env["code"], h)
        assert r.status_code == 303, r.text
        back = parse_qs(urlsplit(r.headers["location"]).query)
        assert back["state"] == ["st"] and back["iss"] == [base]
        return {"client_id": q["client_id"], "code": back["code"][0], "verifier": verifier}


def exchange(env: dict[str, Any], m: dict[str, str], **over: str) -> httpx.Response:
    data = {
        "grant_type": "authorization_code",
        "code": m["code"],
        "redirect_uri": REDIRECT,
        "client_id": m["client_id"],
        "code_verifier": m["verifier"],
        "resource": env["base"] + AUTH_PATH,
    } | over
    return httpx.post(env["base"] + "/token", data=data)


def refresh(env: dict[str, Any], client_id: str, token: str) -> httpx.Response:
    data = {"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id}
    return httpx.post(env["base"] + "/token", data=data)


def bearer(env: dict[str, Any], token: str) -> int:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    return httpx.post(env["base"] + AUTH_PATH, json=body, headers=headers).status_code


# --- happy paths ---


def test_discovery_documents_are_exact(env: dict[str, Any]) -> None:
    base = env["base"]
    r = httpx.post(base + AUTH_PATH, json={})
    assert r.status_code == 401
    assert (
        f'resource_metadata="{base}/.well-known/oauth-protected-resource/mcp/auth"'
        in r.headers["www-authenticate"]
    )
    prm = httpx.get(base + "/.well-known/oauth-protected-resource/mcp/auth").json()
    assert prm["resource"] == base + AUTH_PATH and prm["authorization_servers"] == [base]
    asm = httpx.get(base + "/.well-known/oauth-authorization-server").json()
    assert asm["issuer"] == base  # exact: no trailing "/" (RFC 8414 §3.3, RFC 9207)
    assert asm["authorization_endpoint"] == base + "/authorize" and asm["token_endpoint"] == base + "/token"
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["client_id_metadata_document_supported"] is True
    assert asm["authorization_response_iss_parameter_supported"] is True
    assert asm["token_endpoint_auth_methods_supported"] == ["none"]  # public clients only


async def test_dcr_flow_end_to_end(env: dict[str, Any]) -> None:
    store = Memory()
    rules = await connect(env, store)
    assert rules["status"] == "active" and "create_url" not in rules  # no mandate_code anywhere
    assert store.client and not store.client.client_id.startswith("https://")


async def test_cimd_flow_end_to_end(env: dict[str, Any]) -> None:
    store = Memory()
    assert (await connect(env, store, cimd=True))["status"] == "active"
    assert store.client and store.client.client_id == CIMD_URL


async def test_authless_mcp_unchanged_and_ignores_tokens(env: dict[str, Any]) -> None:
    store = Memory()
    await connect(env, store)
    assert store.tokens
    h = {"Authorization": f"Bearer {store.tokens.access_token}"}
    async with Client(
        streamable_http_client(env["base"] + "/mcp", http_client=httpx2.AsyncClient(headers=h))
    ) as c:
        r = await c.call_tool("get_spending_rules", {})
        assert r.structured_content and set(r.structured_content) == {
            "create_url"
        }  # the token is not honored
        r = await c.call_tool("get_spending_rules", {"mandate_code": env["code"]})
        assert r.structured_content and r.structured_content["status"] == "active"
        r = await c.call_tool("pay_with_codi", {"checkout_id": "co_x"})
        assert r.is_error  # the money tools still need a code on /mcp


# --- tokens: single use, rotation, revocation ---


def test_code_is_single_use_and_issues_one_token_set(env: dict[str, Any]) -> None:
    m = manual_code(env)
    first = exchange(env, m)
    assert first.status_code == 200, first.text
    again = exchange(env, m)  # a retried or replayed exchange
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    assert bearer(env, first.json()["access_token"]) == 200  # the first set stays valid: one effect


def test_pkce_mismatch_is_refused(env: dict[str, Any]) -> None:
    m = manual_code(env)
    r = exchange(env, m, code_verifier=pkce()[0])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_foreign_resource_is_refused_at_authorize_and_token(env: dict[str, Any]) -> None:
    base = env["base"]
    reg = httpx.post(base + "/register", json={"redirect_uris": [REDIRECT]}, headers=ip()).json()
    q = {
        "response_type": "code",
        "client_id": reg["client_id"],
        "redirect_uri": REDIRECT,
        "state": "s",
        "code_challenge": pkce()[1],
        "code_challenge_method": "S256",
        "resource": "https://evil.example/mcp",
    }
    bad = httpx.get(base + "/authorize", params=q)
    assert "error=invalid_target" in bad.headers["location"] and "/oauth/login" not in bad.headers["location"]
    m = manual_code(env)
    r = exchange(env, m, resource="https://evil.example/mcp")
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    assert exchange(env, m).status_code == 200  # the code wasn't spent by the refused request


def test_refresh_rotates_and_reuse_revokes_the_family(env: dict[str, Any]) -> None:
    m = manual_code(env)
    t1 = exchange(env, m).json()
    t2 = refresh(env, m["client_id"], t1["refresh_token"])
    assert t2.status_code == 200, t2.text
    t2 = t2.json()
    assert t2["refresh_token"] != t1["refresh_token"] and bearer(env, t2["access_token"]) == 200
    reuse = refresh(env, m["client_id"], t1["refresh_token"])  # the old one leaked and got replayed
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"
    assert bearer(env, t2["access_token"]) == 401  # the whole family is dead, the legitimate holder's too
    assert refresh(env, m["client_id"], t2["refresh_token"]).status_code == 400


def test_revoke_endpoint_kills_the_grant(env: dict[str, Any]) -> None:
    m = manual_code(env)
    t = exchange(env, m).json()
    r = httpx.post(env["base"] + "/revoke", data={"token": t["refresh_token"], "client_id": m["client_id"]})
    assert r.status_code == 200
    assert bearer(env, t["access_token"]) == 401


def test_revoking_the_mandate_revokes_its_tokens(env: dict[str, Any]) -> None:
    deps: Deps = env["deps"]
    code, mid = make_mandate(deps)
    m = manual_code(env, code)
    t = exchange(env, m).json()
    assert bearer(env, t["access_token"]) == 200
    rec = deps.mandates.get(mid)
    assert rec is not None
    deps.mandates.put(rec.model_copy(update={"status": "REVOKED"}))  # what /m/{id}/edit "Revocar" writes
    assert bearer(env, t["access_token"]) == 401
    assert refresh(env, m["client_id"], t["refresh_token"]).status_code == 400


# --- the login page and registration: refusals ---


def _pending(env: dict[str, Any], b: httpx.Client) -> tuple[str, str]:
    base = env["base"]
    reg = b.post(base + "/register", json={"redirect_uris": [REDIRECT]}, headers=ip()).json()
    q = {
        "response_type": "code",
        "client_id": reg["client_id"],
        "redirect_uri": REDIRECT,
        "state": "s",
        "code_challenge": pkce()[1],
        "code_challenge_method": "S256",
    }
    page = b.get(b.get(base + "/authorize", params=q).headers["location"])
    assert "127.0.0.1" in page.text and "Conectar" in page.text  # the redirect host is on the consent page
    assert (
        page.headers["x-frame-options"] == "DENY"
        and "frame-ancestors 'none'" in page.headers["content-security-policy"]
    )
    # the 303 after the POST goes to the client: form-action must allow that origin, or browsers block it
    assert "form-action 'self' http://127.0.0.1:1;" in page.headers["content-security-policy"]
    tx = parse_qs(urlsplit(str(page.url)).query)["tx"][0]
    return tx, next(c.value for c in b.cookies.jar if c.name == "ar2p_oauth")


def test_wrong_code_then_lockout_per_prefix(env: dict[str, Any]) -> None:
    code, _ = make_mandate(env["deps"])
    prefix = code[: code.index("-", 4)]
    wrong = prefix + "-ZZZZ"
    base = env["base"]
    with httpx.Client() as b:
        tx, csrf = _pending(env, b)
        for _ in range(5):  # different IPs: this is the per-prefix lockout, not the per-IP limit
            r = b.post(
                base + "/oauth/login", data={"tx": tx, "csrf": csrf, "mandate_code": wrong}, headers=ip()
            )
            assert r.status_code == 400 and "no funciona" in r.text
        r = b.post(base + "/oauth/login", data={"tx": tx, "csrf": csrf, "mandate_code": code}, headers=ip())
        assert r.status_code == 400 and "Demasiados intentos" in r.text  # even the right code waits now


def test_login_is_rate_limited_per_ip(env: dict[str, Any]) -> None:
    base, src = env["base"], f"2001:db8:1::{next(_ips):x}"
    with httpx.Client() as b:
        tx, csrf = _pending(env, b)
        for n in range(LOGIN_PER_IP):
            # A caller-written X-Forwarded-For never changes the key: only API Gateway's sourceIp counts.
            h = ip(src) | {"x-forwarded-for": f"198.51.100.{n}, 192.0.2.{n}"}
            r = b.post(
                base + "/oauth/login", data={"tx": tx, "csrf": csrf, "mandate_code": "nope"}, headers=h
            )
            assert "no funciona" in r.text
        r = b.post(
            base + "/oauth/login", data={"tx": tx, "csrf": csrf, "mandate_code": env["code"]}, headers=h
        )
        assert r.status_code == 400 and "Demasiados intentos" in r.text


def test_cross_site_post_is_refused(env: dict[str, Any]) -> None:
    base = env["base"]
    with httpx.Client() as b:
        tx, csrf = _pending(env, b)
        form = {"tx": tx, "csrf": csrf, "mandate_code": env["code"]}
        # A forged form from another site: the SameSite=Strict cookie doesn't come along.
        assert httpx.post(base + "/oauth/login", data=form, headers=ip()).status_code == 403
        # Even with the cookie, a foreign Origin is refused.
        r = b.post(base + "/oauth/login", data=form, headers=ip() | {"origin": "https://evil.example"})
        assert r.status_code == 403
        assert env["oauth"].pending(tx) is not None  # nothing was approved


def test_bad_redirect_uris_are_refused(env: dict[str, Any]) -> None:
    base = env["base"]
    for uris in (["http://evil.example/cb"], ["https://ok.example/cb#frag"], ["javascript:alert(1)"], []):
        assert httpx.post(base + "/register", json={"redirect_uris": uris}, headers=ip()).status_code == 400
    reg = httpx.post(
        base + "/register", json={"redirect_uris": ["https://app.example/cb"]}, headers=ip()
    ).json()
    q = {
        "response_type": "code",
        "client_id": reg["client_id"],
        "state": "s",
        "code_challenge": pkce()[1],
        "code_challenge_method": "S256",
    }
    for lookalike in (
        "https://app.example/cb/",
        "https://app.example.evil.test/cb",
        "https://app.example/cb?x=1",
    ):
        r = httpx.get(base + "/authorize", params=q | {"redirect_uri": lookalike})
        assert r.status_code == 400 and "location" not in r.headers  # never redirect to an unregistered URI


def test_registration_is_rate_limited_per_ip(env: dict[str, Any]) -> None:
    h = ip()
    for _ in range(REGISTER_PER_IP):
        assert (
            httpx.post(env["base"] + "/register", json={"redirect_uris": [REDIRECT]}, headers=h).status_code
            == 201
        )
    assert (
        httpx.post(env["base"] + "/register", json={"redirect_uris": [REDIRECT]}, headers=h).status_code
        == 429
    )


def test_cancel_returns_access_denied_with_state_and_iss(env: dict[str, Any]) -> None:
    base = env["base"]
    with httpx.Client() as b:
        tx, csrf = _pending(env, b)
        r = b.post(base + "/oauth/login", data={"tx": tx, "csrf": csrf, "action": "cancel"}, headers=ip())
        assert r.status_code == 303
        back = parse_qs(urlsplit(r.headers["location"]).query)
        assert back == {"error": ["access_denied"], "state": ["s"], "iss": [base]}
        assert env["oauth"].pending(tx) is None  # the request is over: no code can come from it
        again = b.get(base + "/oauth/login", params={"tx": tx})
        assert again.status_code == 400 and 'href="/"' in again.text  # the expired page offers a way out
