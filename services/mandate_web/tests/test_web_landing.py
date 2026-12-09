"""The landing page at `/`: the CTA, the MCP URL from config, and the demo note only against a Pey double."""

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


def test_mcp_url_env_overrides_the_derived_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLATFORM_HOST", "platform.example.com")
    monkeypatch.setenv("MCP_URL", "https://ar2p.example.org/mcp")
    text = world.client.get("/").text
    assert "https://ar2p.example.org/mcp" in text and "platform.example.com" not in text


def test_demo_note_only_when_pey_is_a_double(world: World) -> None:
    note = "Demo: pagos simulados, sin dinero real"
    assert world.client.get("/m/pey-mode").json() == {"pey": "double"}
    assert note in world.client.get("/").text
    off = TestClient(
        build_app(memory("https://platform.example.com", NoPey())), base_url="https://testserver"
    )
    assert off.get("/m/pey-mode").json() == {"pey": "off"}
    assert note not in off.get("/").text
