"""The landing page at `/`: the CTA, the MCP URL from config, the demo labels only against a Pey double, and markup the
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
    assert world.client.get("/static/fonts/SpaceGrotesk.woff2").status_code == 200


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
    assert not re.search(r"(src|href)=\"(https?:)?//", text)  # no CDN or remote fonts
