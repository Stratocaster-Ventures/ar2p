"""HTTP plumbing: security headers, CSRF (double submit + Origin), cookies, client IP, templates, logging."""

import hmac
import json
import logging
import secrets
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from ar2p_mandate_web.rules import TZ
from ar2p_mcp.deps import LIBRARY_LOGGERS, JsonFormatter

HERE = Path(__file__).resolve().parent
CSRF = "__Host-ar2p_csrf"
OWNER = "__Host-ar2p_owner"  # proves "this browser created the mandate": only it can reveal the code
OWNER_AGE = 30 * 24 * 3600

CSP = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self' data: https://ar2p.dev",  # + the demo video's poster
        "media-src 'self' https://ar2p.dev",  # hero clip (self); full demo video + captions (ar2p.dev)
        "connect-src 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
    ]
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # The store-approval URL carries the request token: never leak it to another origin.
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), clipboard-write=(self)",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def mxn(pesos: str | int | Decimal) -> str:
    """Pesos as shown to people: 1000 → "$1,000.00 MXN"."""
    return f"${Decimal(str(pesos)):,.2f} MXN"


def fecha(value: date | str) -> str:
    """A day as "7 ene 2027"; a datetime as "7 ene 2027, 18:00" in Mexico City time (naive means UTC)."""
    v = (datetime if "T" in value else date).fromisoformat(value) if isinstance(value, str) else value
    if isinstance(v, datetime):
        v = (v if v.tzinfo else v.replace(tzinfo=UTC)).astimezone(ZoneInfo(TZ))
    day = f"{v.day} {MESES[v.month - 1]} {v.year}"
    return f"{day}, {v:%H:%M}" if isinstance(v, datetime) else day


templates = Environment(
    loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]), auto_reload=False
)
templates.filters |= {"mxn": mxn, "fecha": fecha}


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        resp = await call_next(request)
        resp.headers.update(HEADERS)
        if not request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"  # pages show codes, masked phones and request state
        return resp


def client_ip(request: Request) -> str:
    """API Gateway appends the caller's IP last to X-Forwarded-For; earlier entries are caller-supplied."""
    xff = request.headers.get("x-forwarded-for", "")
    last = xff.split(",")[-1].strip()
    return last or (request.client.host if request.client else "unknown")


def csrf_token(request: Request) -> tuple[str, bool]:
    """The browser's CSRF token and whether it is new (then the response must set the cookie)."""
    tok = request.cookies.get(CSRF)
    return (tok, False) if tok and len(tok) >= 32 else (secrets.token_urlsafe(32), True)


def csrf_ok(request: Request, form_token: str) -> bool:
    origin = request.headers.get("origin")
    if origin and origin != "null" and urlsplit(origin).netloc != request.headers.get("host"):
        return False
    cookie = request.cookies.get(CSRF, "")
    return bool(cookie) and hmac.compare_digest(cookie.encode(), form_token.encode())


def set_cookie(resp: Response, name: str, value: str, max_age: int | None = None, lax: bool = False) -> None:
    site: Literal["lax", "strict"] = "lax" if lax else "strict"
    resp.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite=site)


def page(request: Request, name: str, status: int = 200, **ctx: Any) -> HTMLResponse:
    tok, new = csrf_token(request)
    html = templates.get_template(name).render(csrf=tok, **ctx)
    resp = HTMLResponse(html, status_code=status)
    if new:
        set_cookie(resp, CSRF, tok)
    return resp


class WebJson(JsonFormatter):
    _KEYS = (  # type: ignore[assignment]
        "event",
        "mandate",
        "chargeId",
        "transactionId",
        "kind",
        "via",
        "reason",
        "phone",
        "status",
        "path",
        "peyType",  # push.failed: Pey's error type, HTTP status and request id (what Pey support asks for)
        "peyStatus",
        "requestId",
        "attempt",  # the library's push and webhook events (deps.LIBRARY_LOGGERS)
        "fields",
        "webhookId",
    )


def configure_logging() -> None:
    for name in ("ar2p.web", *LIBRARY_LOGGERS):
        log = logging.getLogger(name)
        if not any(isinstance(h.formatter, WebJson) for h in log.handlers):
            h = logging.StreamHandler(sys.stdout)
            h.setFormatter(WebJson())
            log.addHandler(h)
        log.setLevel(logging.INFO)
    logging.getLogger("ar2p.web").propagate = False


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"))
