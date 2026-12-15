"""The landing page at `/` (merchant-first, bounty-first): the install CTA, the MCP URL from config, the demo labels only against a Pey double, and markup the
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
    note = "Demo: pagos simulados, sin dinero real"
    assert world.client.get("/m/pey-mode").json() == {"pey": "double"}
    assert note in world.client.get("/").text
    off = TestClient(
        build_app(memory("https://platform.example.com", NoPey())), base_url="https://testserver"
    )
    assert off.get("/m/pey-mode").json() == {"pey": "off"}
    text = off.get("/").text
    assert note not in text
    assert "AR2P no es un producto oficial de Pey ni de CoDi" in text and 'href="/m/privacidad"' in text


def test_landing_has_nothing_the_csp_would_block(world: World) -> None:
    text = world.client.get("/").text
    assert "<style" not in text and " style=" not in text
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", text))
    assert not re.search(r"\son[a-z]+=", text)  # no inline event handlers
    # no CDN or remote fonts: assets are self-hosted, except the full demo video on our own ar2p.dev (in the CSP);
    # outbound <a href> links are fine
    remote = re.findall(r"(?:src|poster)=\"((?:https?:)?//[^\"]+)\"", text)
    assert remote and all(u.startswith("https://ar2p.dev/media/") for u in remote), remote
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


def test_hero_clip_is_the_real_1021_recording_and_respects_reduced_motion(world: World) -> None:
    r = world.client.get("/")
    csp = r.headers["content-security-policy"]
    assert "media-src 'self' https://ar2p.dev" in csp and "img-src 'self' data: https://ar2p.dev" in csp
    text = r.text
    assert "Grabación real · pedido #1021 · $0.01 · 14 dic 2026" in text
    hero = text[text.index('<section class="hero"') : text.index('id="demo"')]
    assert re.search(r"<video autoplay muted loop playsinline preload=\"metadata\"", hero)
    assert 'type="video/webm"' in hero and 'type="video/mp4"' in hero
    assert 'class="still" src="/static/img/hero-1021-paid.jpg"' in hero  # CSS shows it under reduced motion
    for path, kind in (
        ("/static/video/hero-1021.webm", "video/webm"),
        ("/static/video/hero-1021.mp4", "video/mp4"),
    ):
        part = world.client.get(path, headers={"Range": "bytes=0-99"})
        assert part.status_code == 206 and part.headers["content-type"] == kind, path  # Safari needs ranges
        assert len(world.client.get(path).content) < 200_000, path  # the hero stays light


def test_full_demo_video_loads_on_demand_with_captions(world: World) -> None:
    text = world.client.get("/").text
    demo = text[text.index('id="demo"') : text.index('id="reales"')]
    assert 'preload="none"' in demo and 'crossorigin="anonymous"' in demo and "autoplay" not in demo
    assert 'src="https://ar2p.dev/media/ar2p-demo-v6-720.mp4"' in demo
    assert 'srclang="es" label="Español" src="https://ar2p.dev/media/ar2p-demo-v6.es.vtt" default' in demo
    assert 'srclang="en" label="English" src="https://ar2p.dev/media/ar2p-demo-v6.en.vtt"' in demo


def test_real_runs_link_the_public_log(world: World) -> None:
    text = world.client.get("/").text
    runs = text[text.index('id="reales"') : text.index('id="agentes"')]
    for order in ("#1021", "#1022", "#1013"):
        assert order in runs
    assert runs.count('href="https://github.com/JoseCToscano/ar2p/blob/main/docs/live-runs.md"') == 3
    assert "$159" in runs and "sin enviar cobro" in runs


def test_m_pages_carry_the_qr_field_without_inline_code(world: World) -> None:
    for path in ("/m/new", "/m/privacidad"):
        text = world.client.get(path).text
        assert '<canvas class="qrfield" aria-hidden="true"></canvas>' in text, path
        assert '<script src="/static/qrfield.js" defer></script>' in text, path
        assert "<style" not in text and " style=" not in text, path
    assert world.client.get("/static/qrfield.js").status_code == 200


def test_hero_leads_with_the_plain_codi_checkout_then_agents(world: World) -> None:
    text = world.client.get("/").text
    assert "<title>Cobra con CoDi en tu tienda Shopify · AR2P Checkout</title>" in text
    assert (
        "Cualquier tienda Shopify en México cobra con CoDi, <span>y el pedido se marca pagado solo.</span>"
        in text
    )
    assert (
        "lista para agentes de IA" not in text and "$649.00</div>" not in text
    )  # the old hero and its fake phone
    # the agent example is the real #1013 payment, not a simulator run (simulated integrations don't count for judges)
    assert "simulador" not in text and "pedido #1013" in text and "agent-pay-1013-real.webp" in text
    # the card-fee figure keeps its sources next to it, and never claims the rail is free
    assert "1.69&nbsp;%</b> (débito) y <b>2.15&nbsp;%</b> (crédito)" in text and "banxico.org.mx" in text
    assert 'href="https://pey.mx/legal/terminos-api"' in text
    assert "gratis" not in text.lower() and "sin costo" not in text.lower()
    store = 'href="https://ar2p-demo-mx.myshopify.com">Pruébalo: paga un centavo'
    assert text.count(store) == 2  # hero + close
    assert "La tienda demo pide contraseña" in text
    # order on the page: hero clip, full demo, real runs, then the agent modes
    ids = ['id="hero-title"', 'id="demo"', 'id="reales"', 'id="agentes"']
    assert [text.index(i) for i in ids] == sorted(text.index(i) for i in ids)
    any_agent = "Sin instalar nada, el agente crea el checkout y pide el cobro CoDi a tu tienda."
    rules = "Con el servidor MCP de AR2P: reglas de gasto y pago dentro del chat."
    assert text.index(any_agent) < text.index(rules)
    assert "Cualquier agente puede pedir. Solo tu banco puede aprobar." in text
    assert "Nivel" not in text and "dos niveles" not in text
    # every in-page link points at a section that exists
    for anchor in set(re.findall(r'href="#([a-z]+)"', text)):
        assert f'id="{anchor}"' in text, anchor
    assert "—" not in text  # house style: no em dashes in copy
