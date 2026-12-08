"""MCP Apps widgets (`io.modelcontextprotocol/ui`): `ui://` HTML the host renders next to a tool result.

Hosts without Apps ignore them and show the tool's text, which stays complete on its own (SEP-2133).
"""

from importlib.resources import files

from mcp.server.apps import Apps

PAY_UI = "ui://ar2p/pay.html"
PAY_META = {"ui": {"resourceUri": PAY_UI}}  # on pay_with_codi, resend_codi_request, get_checkout_status


def apps() -> Apps:
    ext = Apps()
    html = files("ar2p_mcp").joinpath("widgets/pay.html").read_text(encoding="utf-8")
    ext.add_html_resource(
        PAY_UI,
        html,
        name="pay",
        title="Pago CoDi",
        description="Revisa tu celular → Pagado ✓ Pedido #…: the bank approval, live.",
        prefers_border=False,
    )
    return ext
