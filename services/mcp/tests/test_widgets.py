"""MCP Apps: the pay widget is bound, served as an app, and self-contained (mcp-server.md §5)."""

import re

from mcp import Client

from ar2p_mcp.widgets import PAY_UI
from tests.mcp_world import World

BOUND = {"pay_with_codi", "resend_codi_request", "get_checkout_status"}


async def test_payment_tools_point_at_the_pay_widget_and_others_do_not(world: World) -> None:
    async with Client(world.server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    for name, tool in tools.items():
        ui = ((tool.meta or {}).get("ui") or {}).get("resourceUri")
        assert ui == (PAY_UI if name in BOUND else None), name


async def test_the_widget_is_served_as_an_mcp_app(world: World) -> None:
    async with Client(world.server) as c:
        listed = {str(r.uri): r for r in (await c.list_resources()).resources}
        assert listed[PAY_UI].mime_type == "text/html;profile=mcp-app"
        (body,) = (await c.read_resource(PAY_UI)).contents
    html = body.text  # type: ignore[union-attr]
    assert len(html.encode()) < 30_000
    # Self-contained: the host's default CSP blocks every external load and connection.
    assert not re.search(r"""(src|href)=["']https?://""", html) and "fetch(" not in html
    protocol = ("ui/initialize", "ui/notifications/initialized", "ui/notifications/tool-result", "tools/call")
    assert all(m in html for m in protocol)
    assert "get_checkout_status" in html and "Revisa tu celular" in html and "Pagado" in html
    # The shared vocabulary (Shopify app, thank-you block) and motion that stops under reduced motion.
    vocab = ("Esperando aprobación", "Expiró", "No se pudo cobrar", "Pagar con CoDi (pey)")
    vocab += ("prefers-reduced-motion",)
    assert all(v in html for v in vocab)
