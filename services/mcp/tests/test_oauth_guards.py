"""What a /mcp/auth token can and can't do in the tools, and the CIMD fetch's SSRF guard (ADR 011).

The tools run in memory (`World`); the token is put where `AuthContextMiddleware` puts it on /mcp/auth.
"""

import gzip
import json
import logging
import socket
import time
from collections.abc import Iterator
from typing import Any

import pytest
import respx
from fake_ucp_merchant import HANDLER_ID
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.shared.auth import OAuthClientInformationFull

from ar2p_mcp import oauth
from ar2p_mcp.oauth import MandateOAuth, caller_ip, client_ip, fetch_cimd
from ar2p_mcp.service import Service
from tests.mcp_world import World, make_mandate


@pytest.fixture
def signed_in() -> Iterator[Any]:
    """Sign the next tool calls in as `mandate_id`, as /mcp/auth does after a valid bearer token."""

    def as_mandate(mandate_id: str) -> None:
        tok = AccessToken(token="h", client_id="c", scopes=["mandate"], subject=mandate_id)
        auth_context_var.set(AuthenticatedUser(tok))

    yield as_mandate
    auth_context_var.set(None)  # each async test runs in its own context; this covers a sync caller


def sc(r: Any) -> dict[str, Any]:
    assert r.structured_content is not None, r.content
    return dict(r.structured_content)


async def test_token_pays_without_a_code_from_its_own_mandate(world: World, signed_in: Any) -> None:
    signed_in(world.mandate_id)
    cid = await world.cart("var_taza")
    r = await world.call("pay_with_codi", {"checkout_id": cid})
    assert not r.is_error, r.content
    assert sc(r)["status"] == "awaiting_bank_approval"
    assert world.pusher.pushes[0]["phone"] == "0000000000"  # the mandate's phone


async def test_an_injected_code_cannot_switch_to_a_wider_mandate(world: World, signed_in: Any) -> None:
    # The token's mandate allows $1.00 per purchase; the injected code's mandate allows much more.
    narrow_code, narrow = make_mandate(world.deps, per_purchase=100)
    assert narrow_code
    signed_in(narrow)
    cid = await world.cart("var_sudadera_m")
    r = await world.call("pay_with_codi", {"checkout_id": cid, "mandate_code": world.code})
    assert r.is_error and sc(r)["reason"] == "OVER_PER_PURCHASE"
    assert world.pusher.pushes == []
    rules = sc(await world.call("get_spending_rules", {"mandate_code": world.code}))
    assert rules["limits"]["per_purchase"] == "$1.00 MXN"  # still the token's mandate


async def test_a_token_cannot_add_a_store_without_the_bank(world: World, signed_in: Any) -> None:
    world.add_store("codi_push_otra", "Otra Tienda")
    signed_in(world.mandate_id)
    r = sc(await world.call("request_store_access", {"store_id": "codi_push_otra"}))
    assert r["status"] in {"pending", "push_sent"} and r["url"]  # a link the person approves in their bank
    rules = sc(await world.call("get_spending_rules", {}))
    assert [s["id"] for s in rules["stores"]] == [HANDLER_ID]  # not added by the token
    link = sc(await world.call("request_rules_change", {}))
    assert link["url"].endswith(f"/m/{world.mandate_id}/edit")  # edits happen on our site, with the code


async def test_a_revoked_mandate_refuses_money_even_with_a_token(world: World, signed_in: Any) -> None:
    rec = world.deps.mandates.get(world.mandate_id)
    assert rec is not None
    world.deps.mandates.put(rec.model_copy(update={"status": "REVOKED"}))
    signed_in(world.mandate_id)
    cid = await world.cart("var_taza")
    r = await world.call("pay_with_codi", {"checkout_id": cid})
    assert r.is_error and sc(r)["reason"] == "MANDATE_NOT_ACTIVE"


async def test_without_token_or_code_money_tools_ask_for_the_code(world: World) -> None:
    cid = await world.cart("var_taza")
    r = await world.call("pay_with_codi", {"checkout_id": cid})
    assert r.is_error and sc(r)["reason"] == "MANDATE_NOT_FOUND" and sc(r)["create_url"]
    assert world.pusher.pushes == []


# --- CIMD: SSRF guard and document checks ---


@pytest.mark.parametrize(
    "url",
    [
        "http://client.example/meta.json",  # not https
        "https://client.example/",  # no path
        "https://client.example:8443/meta.json",  # not 443
        "https://user@client.example/meta.json",  # userinfo
        "https://127.0.0.1/meta.json",  # IP literal
        "https://[::1]/meta.json",
        "https://localhost/meta.json",  # resolves to loopback
    ],
)
def test_cimd_fetch_refuses_unsafe_urls(url: str) -> None:
    with pytest.raises(ValueError):
        fetch_cimd(url)


@pytest.mark.parametrize(
    "addr",
    [
        *("10.0.0.5", "169.254.169.254", "192.168.1.1", "100.64.0.1", "fd00::1", "::1"),
        # IPv6 that embeds an IPv4 (NAT64, IPv4-compatible, IPv4-mapped): Python calls some of these global
        *("64:ff9b::a00:5", "64:ff9b::808:808", "::10.0.0.5", "::ffff:10.0.0.5", "::ffff:8.8.8.8"),
    ],
)
def test_cimd_fetch_refuses_hosts_resolving_to_private_ips(
    monkeypatch: pytest.MonkeyPatch, addr: str
) -> None:
    fam = socket.AF_INET6 if ":" in addr else socket.AF_INET

    def fake(*_: Any, **__: Any) -> list[Any]:
        # a public answer alongside a private one must still be refused (rebinding / split answers)
        return [(socket.AF_INET, 1, 6, "", ("93.184.215.14", 443)), (fam, 1, 6, "", (addr, 443))]

    monkeypatch.setattr(oauth.socket, "getaddrinfo", fake)
    with pytest.raises(ValueError, match="private"):
        fetch_cimd("https://client.example/meta.json")


@pytest.mark.parametrize(
    "doc",
    [
        {"client_id": "https://other.example/meta.json", "redirect_uris": ["https://c.example/cb"]},
        {"client_id": "https://client.example/meta.json", "redirect_uris": ["http://c.example/cb"]},
        {"client_id": "https://client.example/meta.json", "redirect_uris": []},
    ],
)
async def test_cimd_documents_that_dont_match_are_unknown_clients(world: World, doc: dict[str, Any]) -> None:
    p = MandateOAuth(Service(world.deps), "https://issuer.test", cimd=lambda _: doc)
    assert await p.get_client("https://client.example/meta.json") is None


PUBLIC = "93.184.215.14"
META = "https://client.example/meta.json"


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        oauth.socket, "getaddrinfo", lambda *_a, **_k: [(socket.AF_INET, 1, 6, "", (PUBLIC, 443))]
    )


@respx.mock
def test_cimd_fetch_pins_the_checked_ip_and_asks_for_identity(public_dns: None) -> None:
    doc = {"client_id": META, "redirect_uris": ["https://c.example/cb"]}
    route = respx.get(f"https://{PUBLIC}/meta.json").respond(200, json=doc)
    assert fetch_cimd(META) == doc
    sent = route.calls.last.request
    assert sent.headers["host"] == "client.example" and sent.headers["accept-encoding"] == "identity"


@respx.mock
def test_cimd_fetch_refuses_compressed_and_oversized_bodies(public_dns: None) -> None:
    bomb = gzip.compress(b"{" + b" " * 1_000_000 + b"}")  # ~1 KB on the wire, 1 MB unpacked
    route = respx.get(f"https://{PUBLIC}/meta.json")
    route.respond(200, content=bomb, headers={"content-encoding": "gzip"})
    with pytest.raises(ValueError, match="compressed"):
        fetch_cimd(META)
    route.respond(200, content=b"{" + b" " * 6000 + b"}")
    with pytest.raises(ValueError, match="too large"):
        fetch_cimd(META)


async def test_cimd_fetch_has_a_wall_clock_deadline(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth, "CIMD_DEADLINE", 0.2)

    def hung(_: str) -> dict[str, Any]:
        time.sleep(2)  # a DNS lookup or server that never answers
        return {}

    p = MandateOAuth(Service(world.deps), "https://issuer.test", cimd=hung)
    t0 = time.monotonic()
    assert await p.get_client(META) is None
    assert time.monotonic() - t0 < 1


async def test_cimd_failures_are_cached_and_fetches_limited_per_ip(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def bad(url: str) -> dict[str, Any]:
        calls.append(url)
        raise ValueError("nope")

    p = MandateOAuth(Service(world.deps), "https://issuer.test", cimd=bad)
    caller_ip.set("203.0.113.7")
    assert await p.get_client(META) is None and await p.get_client(META) is None
    assert calls == [META]  # the refusal is remembered (in OAuthGrants, so on every instance)
    monkeypatch.setattr(oauth, "CIMD_PER_IP", 3)
    for n in range(5):
        await p.get_client(f"https://client.example/m{n}.json")
    assert len(calls) == 3  # the per-IP budget (1 used above + 2) caps fetches of new URLs
    caller_ip.set("203.0.113.8")
    await p.get_client("https://client.example/other.json")
    assert len(calls) == 4  # another caller has its own budget


async def test_cimd_refusal_log_names_the_host_and_error_type_only(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    def bad(url: str) -> dict[str, Any]:
        raise ValueError(f"cannot read {url}")

    p = MandateOAuth(Service(world.deps), "https://issuer.test", cimd=bad)
    with caplog.at_level(logging.WARNING, logger="ar2p.mcp"):
        await p.get_client(META)
    rec = next(r for r in caplog.records if getattr(r, "event", "") == "oauth.cimd_refused")
    assert vars(rec)["client"] == "client.example" and vars(rec)["error"] == "ValueError"
    assert "meta.json" not in json.dumps({k: str(v) for k, v in vars(rec).items()})


def test_client_ip_comes_from_api_gateway_never_from_x_forwarded_for() -> None:
    ctx = {"x-amzn-request-context": json.dumps({"http": {"sourceIp": "198.51.100.9"}})}
    assert client_ip(ctx | {"x-forwarded-for": "10.9.9.9"}, "peer") == "198.51.100.9"
    assert client_ip({"x-forwarded-for": "10.9.9.9"}, "peer") == "peer"  # caller-written: ignored
    assert client_ip({"x-amzn-request-context": "{not json"}, "peer") == "peer"
    bad = {"x-amzn-request-context": json.dumps({"http": {"sourceIp": "x; y"}})}
    assert client_ip(bad, "peer") == "peer"
    v1 = {"x-amzn-request-context": json.dumps({"identity": {"sourceIp": "192.0.2.1"}})}
    assert client_ip(v1, "peer") == "192.0.2.1"


async def test_registered_clients_expire_after_90_unused_days(world: World) -> None:
    t = [1_800_000_000.0]
    p = MandateOAuth(Service(world.deps), "https://issuer.test", now=lambda: t[0])
    info = OAuthClientInformationFull.model_validate(
        {"client_id": "c1", "redirect_uris": ["https://c.example/cb"]}
    )
    await p.register_client(info)
    t[0] += 80 * 86400
    assert await p.get_client("c1") is not None  # used: the 90 days start again
    t[0] += 80 * 86400
    assert await p.get_client("c1") is not None
    t[0] += 91 * 86400
    assert await p.get_client("c1") is None
