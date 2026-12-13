"""The landing page at `/` (merchant-first): the install CTA, the MCP URL from config, the demo labels only against a Pey double, and markup the
strict CSP can render (no inline style or script)."""

import re

import pytest
from starlette.testclient import TestClient
from web_world import World, world

from ar2p_mandate_web.app import build_app
from ar2p_mandate_web.deps import NoPey, memory


def test_landing_links_to_create_and_shows_the_mcp_url(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_URL", raising=False)
    monkeypatch.setenv("PLATFORM_HOST", "platform.example.com")
    r = world.client.get("/", follow_redirects=False)
    assert r.status_code == 200
    assert 'href="/m/new"' in r.text and "Crea tus reglas" in r.text
    assert "https://platform.example.com/mcp" in r.text  # selectable text, the no-JS fallback for Copiar
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert world.client.get("/m/new").status_code == 200
    assert world.client.get("/static/landing.css").status_code == 200
    assert world.client.get("/static/landing.js").status_code == 200
    assert world.client.get("/static/fonts/Geist.woff2").status_code == 200


def test_mcp_url_env_overrides_the_derived_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLATFORM_HOST", "platform.example.com")
    monkeypatch.setenv("MCP_URL", "https://ar2p.example.org/mcp")
    text = world.client.get("/").text
    assert "https://ar2p.example.org/mcp" in text and "platform.example.com" not in text


def test_demo_labels_only_when_pey_is_a_double(world: World) -> None:
    note, paid = "Demo: pagos simulados, sin dinero real", "Simulado · sin dinero real"
    assert world.client.get("/m/pey-mode").json() == {"pey": "double"}
    text = world.client.get("/").text
    assert note in text and f"Pagado · {paid}" in text
    off = TestClient(
        build_app(memory("https://platform.example.com", NoPey())), base_url="https://testserver"
    )
    assert off.get("/m/pey-mode").json() == {"pey": "off"}
    text = off.get("/").text
    # off a double, a paid order on the page is labelled as an example, never as a real payment
    assert note not in text and paid not in text and "Pagado · Ejemplo" in text
    assert "AR2P no es un producto oficial de Pey ni de CoDi" in text and 'href="/m/privacidad"' in text


def test_landing_has_nothing_the_csp_would_block(world: World) -> None:
    text = world.client.get("/").text
    assert "<style" not in text and " style=" not in text
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", text))
    assert not re.search(r"\son[a-z]+=", text)  # no inline event handlers
    # no CDN or remote fonts: every asset (src, <link href>) is self-hosted; outbound <a href> links are fine
    assert not re.search(r"src=\"(https?:)?//", text)
    assert not re.search(r"<link[^>]*href=\"(https?:)?//", text)


def test_merchant_cta_first_and_shopper_link_second(world: World) -> None:
    text = world.client.get("/").text
    mailto = (
        'href="mailto:jose@stratocaster.ventures?subject=Enlace%20de%20instalaci%C3%B3n%20AR2P%20Checkout"'
    )
    assert mailto in text and "Pide tu enlace de instalación" in text
    assert text.index(mailto) < text.index('href="/m/new"')  # shoppers' rules page is the secondary link
    assert "Pagar con CoDi (pey)" in text


def test_landing_assets_are_served(world: World) -> None:
    text = world.client.get("/").text
    assets = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', text))
    assert any(a.startswith("/static/img/") for a in assets)
    for a in assets:
        assert world.client.get(a).status_code == 200, a


def test_demo_loop_is_self_hosted_small_and_labelled_simulated(world: World) -> None:
    r = world.client.get("/")
    assert "media-src 'self'" in r.headers["content-security-policy"]
    text = r.text
    assert 'src="/static/video/ar2p-sizzle-720.mp4"' in text and "Pagos simulados en este video" in text
    assert "autoplay" not in text  # landing.js plays it on screen, never under reduced motion
    video = world.client.get("/static/video/ar2p-sizzle-720.mp4", headers={"Range": "bytes=0-99"})
    assert video.status_code == 206 and video.headers["content-type"] == "video/mp4"  # Safari needs ranges
    whole = world.client.get("/static/video/ar2p-sizzle-720.mp4")
    # API Gateway base64-encodes binary Lambda responses (+33%) and Lambda caps a response at 6 MB
    assert len(whole.content) < 4_000_000
    assert world.client.get("/static/img/sizzle-poster.webp").status_code == 200


def test_m_pages_carry_the_qr_field_without_inline_code(world: World) -> None:
    for path in ("/m/new", "/m/privacidad"):
        text = world.client.get(path).text
        assert '<canvas class="qrfield" aria-hidden="true"></canvas>' in text, path
        assert '<script src="/static/qrfield.js" defer></script>' in text, path
        assert "<style" not in text and " style=" not in text, path
    assert world.client.get("/static/qrfield.js").status_code == 200


def test_hero_says_any_ucp_agent_and_leads_with_the_checkout(world: World) -> None:
    text = world.client.get("/").text
    assert "<title>Tu tienda Shopify, lista para agentes de IA · AR2P Checkout</title>" in text
    assert "Cualquier agente de IA compatible con UCP ya puede comprarte" in text
    checkout = "Funciona solo, sin agentes."
    any_agent = "Sin instalar nada, el agente pide el cobro CoDi a tu tienda."
    rules = "Con AR2P en su asistente: reglas de gasto y pago dentro del chat."
    # the standalone checkout comes first; in-chat payment is claimed only for the AR2P rules mode
    assert text.index(checkout) < text.index(any_agent) < text.index(rules)
    assert "Nivel" not in text
    assert "Los agentes ya compran. Que le compren a tu tienda." in text
    assert text.count('href="#abierto">Conecta el servidor MCP') == 2  # hero + close secondary CTA
    assert "—" not in text  # house style: no em dashes in copy
