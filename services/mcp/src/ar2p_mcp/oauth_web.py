"""HTTP side of the OAuth sign-in (ADR 011): the `/oauth/login` page, the `/mcp/auth` bearer wrapper, and the
authorization-server routes (the SDK's, plus our metadata documents and two request guards).

The provider and its state are in `oauth.py`.
"""

import html
import secrets
from collections.abc import Awaitable, Callable
from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.provider import AuthorizationParams, ProviderTokenVerifier
from mcp.server.auth.routes import build_metadata, build_resource_metadata_url, create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyHttpUrl
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ar2p_mcp.deps import ToolFail, logger
from ar2p_mcp.oauth import (
    AUTH_PATH,
    LOGIN_PER_IP,
    REGISTER_PER_IP,
    SCOPE,
    TX_TTL,
    MandateOAuth,
    caller_ip,
    client_ip,
)

# --- the login page ---

# The /m pages' look (graphite and green): same base markup and the mandate web's stylesheet, same origin.
PAGE = """<!doctype html>
<html lang="es-MX">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex">
  <title>Conectar tu asistente · AR2P</title>
  <link rel="stylesheet" href="/static/app.css">
</head>
<body>
  <div class="frame">
    <header class="top">
      <a class="mark" href="/" aria-label="AR2P, inicio"
        ><span class="mark-sq" aria-hidden="true"></span>AR2P</a>
      <span class="top-note">Reglas de gasto para tu agente</span>
    </header>
    <main id="main" class="main">{body}</main>
  </div>
  <footer class="foot">
    <p>AR2P nunca mueve tu dinero sin tu aprobación en la app de tu banco.</p>
    <p><a href="/m/privacidad">Aviso de privacidad</a></p>
  </footer>
</body>
</html>"""

FORM = """
<section class="hero">
  <span class="badge">Regresarás a {host}</span>
  <h1>Conectar {client} con tus reglas de gasto</h1>
  <p class="lede"><strong>{client}</strong> pide usar tus reglas de gasto de AR2P. Al aprobar, regresarás a
  <strong>{host}</strong> y no tendrás que escribir tu código en el chat.</p>
</section>
<div class="card notice">
  <p><strong>Solo podrá pedir cobros CoDi dentro de tus límites y en tus tiendas permitidas.</strong></p>
  <p class="hint">Cada pago lo apruebas tú en la app de tu banco. No podrá cambiar tus reglas ni ver tu
  código. Si no reconoces <strong>{host}</strong>, cierra esta página.</p>
</div>
<form class="stack" method="post" action="/oauth/login" novalidate>
  <input type="hidden" name="csrf" value="{csrf}">
  <input type="hidden" name="tx" value="{tx}">
  <fieldset class="card">
    <legend>Tu código</legend>
    <div class="field{err_class}">
      <label for="code">Código de reglas</label>
      <input id="code" name="mandate_code" class="mono" autocomplete="off" autocapitalize="characters"
       spellcheck="false" required maxlength="20" placeholder="MDT-XXXX-XXXX"{err_attrs}>
      {error}
    </div>
  </fieldset>
  <button class="btn btn-lg" type="submit" name="action" value="approve">Conectar</button>
  <button class="btn btn-ghost" type="submit" name="action" value="cancel">Cancelar</button>
</form>
<p><a class="link" href="{create}">¿No tienes código? Crea tus reglas de gasto</a></p>
"""

EXPIRED = """
<section class="hero">
  <h1>Este enlace expiró</h1>
  <p class="lede">Cierra esta pestaña y vuelve a conectar AR2P desde tu asistente.</p>
  <p><a class="link" href="/">Ir a la página de AR2P</a></p>
</section>
"""

SECURITY = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",  # clickjacking: the consent page must never be framed
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",  # the URL carries the pending request id
}


def login_routes(oauth: MandateOAuth) -> list[Route]:
    https = oauth.issuer.startswith("https:")
    csrf_cookie = "__Host-ar2p_oauth" if https else "ar2p_oauth"  # __Host- needs Secure, so not on local http

    def html_page(body: str, status: int) -> HTMLResponse:
        return HTMLResponse(PAGE.format(body=body), status_code=status, headers=SECURITY)

    def form(
        tx: str, csrf: str, client: OAuthClientInformationFull, params: AuthorizationParams, error: str = ""
    ) -> HTMLResponse:
        e = html.escape(error)
        body = FORM.format(
            client=html.escape(client.client_name or "Una app"),
            host=html.escape(urlsplit(str(params.redirect_uri)).hostname or "?"),
            tx=html.escape(tx),
            csrf=html.escape(csrf),
            err_class=" has-error" if error else "",
            err_attrs=' aria-invalid="true" aria-describedby="code-err"' if error else "",
            error=f'<p class="err" id="code-err" role="alert">{e}</p>' if error else "",
            create=html.escape(oauth.svc.create_url()),
        )
        resp = html_page(body, 400 if error else 200)
        # Browsers apply form-action to the redirect after the POST too: allow the client's origin,
        # or the 303 back to the host is blocked. redirect_ok already limits it to https or loopback http.
        p = urlsplit(str(params.redirect_uri))
        origin = f"{p.scheme}://{p.netloc}"
        if not any(c in origin for c in " ;,'\"\n"):
            csp = resp.headers["content-security-policy"]
            resp.headers["content-security-policy"] = csp.replace(
                "form-action 'self'", f"form-action 'self' {origin}"
            )
        resp.set_cookie(csrf_cookie, csrf, max_age=TX_TTL, httponly=True, secure=https, samesite="strict")
        return resp

    async def get(request: Request) -> Response:
        tx = request.query_params.get("tx", "")
        found = oauth.pending(tx)
        if found is None:
            return html_page(EXPIRED, 400)
        csrf = request.cookies.get(csrf_cookie) or secrets.token_urlsafe(32)
        return form(tx, csrf, *found)

    async def post(request: Request) -> Response:
        f = await request.form()
        tx, code = str(f.get("tx", "")), str(f.get("mandate_code", "")).strip().upper()
        cookie, sent = request.cookies.get(csrf_cookie, ""), str(f.get("csrf", ""))
        origin = request.headers.get("origin")
        same_origin = not origin or origin == "null" or origin == oauth.issuer
        # Double submit (SameSite=Strict cookie == form field) + Origin: a cross-site POST has neither.
        if not (cookie and same_origin and secrets.compare_digest(cookie.encode(), sent.encode())):
            logger.warning("login csrf", extra={"event": "oauth.login_refused", "reason": "CSRF"})
            return html_page(EXPIRED, 403)
        found = oauth.pending(tx)
        if found is None:
            return html_page(EXPIRED, 400)
        if f.get("action") == "cancel":  # back to the host with access_denied (RFC 6749 §4.1.2.1)
            back = oauth.deny(tx)
            if back is None:
                return html_page(EXPIRED, 400)
            logger.info("login canceled", extra={"event": "oauth.login_refused", "reason": "CANCELED"})
            resp = RedirectResponse(back, status_code=303, headers=SECURITY)
            resp.delete_cookie(csrf_cookie, secure=https, httponly=True, samesite="strict")
            return resp
        d = oauth.svc.d
        now = d.clock()
        ip = client_ip(request.headers, request.client.host if request.client else "unknown")
        window = int(now.timestamp()) // 900
        if not d.limiter.hit(f"oauthlogin#{ip}#{window}", LOGIN_PER_IP, timedelta(minutes=15), now):
            logger.warning(
                "login rate limited", extra={"event": "oauth.login_refused", "reason": "RATE_LIMITED"}
            )
            return form(tx, cookie, *found, error="Demasiados intentos. Espera 15 minutos.")
        try:
            # Same Argon2id check and per-prefix lockout as the tools (5 wrong codes / 15 min).
            rec = oauth.svc.verify_mandate(code)
            oauth.svc.usable(rec, now)
        except ToolFail as fail:
            logger.info("login refused", extra={"event": "oauth.login_refused", "reason": fail.reason})
            msg = {
                "CODE_LOCKED": "Demasiados intentos. Espera 15 minutos.",
                "MANDATE_NOT_ACTIVE": "Estas reglas están revocadas o no están activas.",
                "MANDATE_EXPIRED": "Estas reglas ya vencieron. Crea unas nuevas.",
            }.get(fail.reason, "Ese código no funciona. Revísalo e inténtalo de nuevo.")
            return form(tx, cookie, *found, error=msg)
        target = oauth.approve(tx, rec.mandate_id)
        if target is None:  # the same form posted twice: the first one already got the code
            return html_page(EXPIRED, 400)
        logger.info("login approved", extra={"event": "oauth.login_approved", "client": found[0].client_id})
        resp = RedirectResponse(target, status_code=303, headers=SECURITY)
        resp.delete_cookie(csrf_cookie, secure=https, httponly=True, samesite="strict")
        return resp

    return [Route("/oauth/login", get, methods=["GET"]), Route("/oauth/login", post, methods=["POST"])]


# --- wiring ---


def _scope_ip(scope: Scope) -> str:
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
    return client_ip(headers, (scope.get("client") or ("unknown",))[0])


class AuthEndpoint:
    """`/mcp/auth` → the same `/mcp` handler, behind a bearer token for this resource. `/mcp` never sees one.

    One server, one tool set: tools read the token with `get_access_token()` (Service.mandate_for)."""

    def __init__(self, app: ASGIApp, oauth: MandateOAuth) -> None:
        self.app = app
        self.backend = BearerAuthBackend(
            ProviderTokenVerifier(oauth), resource_server_url=AnyHttpUrl(oauth.resource)
        )
        prm = build_resource_metadata_url(AnyHttpUrl(oauth.resource))
        self.guarded = RequireAuthMiddleware(AuthContextMiddleware(app), [SCOPE], prm)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        caller_ip.set(_scope_ip(scope))  # for the per-IP limits inside the SDK's handlers (CIMD, register)
        scope = dict(scope)
        scope.pop("user", None)  # nothing upstream may smuggle an identity onto /mcp
        scope.pop("auth", None)
        if scope["path"] != AUTH_PATH:
            await self.app(scope, receive, send)
            return
        res = await self.backend.authenticate(HTTPConnection(scope))
        if res is not None:
            scope["auth"], scope["user"] = res
        scope["path"], scope["raw_path"] = "/mcp", b"/mcp"
        await self.guarded(scope, receive, send)


# A check refuses (Response), passes (None) or passes a replacement form body (bytes).
Check = Callable[[Scope, dict[str, list[str]]], Awaitable[Response | bytes | None]]


def _guard(app: ASGIApp, check: Check) -> ASGIApp:
    """Run `check` on a form POST before the SDK handler sees it; the buffered body is replayed to it."""

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await app(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            msg = await receive()
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
            if sum(map(len, chunks)) > 65536:  # the SDK caps bodies too; never buffer an unbounded one
                await JSONResponse({"error": "invalid_request"}, 413)(scope, receive, send)
                return
        body = b"".join(chunks)
        ctype = dict(scope.get("headers", [])).get(b"content-type", b"")
        form = parse_qs(body.decode("latin-1")) if ctype.startswith(b"application/x-www-form") else {}
        verdict = await check(scope, form)
        if isinstance(verdict, bytes):
            body = verdict
        elif verdict is not None:
            await verdict(scope, receive, send)
            return
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await app(scope, replay, send)

    return _Asgi(guarded)


class _Asgi:
    """An object, not a function: Starlette's Route treats a plain function as a request handler, not ASGI."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


def as_routes(oauth: MandateOAuth) -> list[Route]:
    """SDK AS routes + PRM + login; RFC 8414 metadata extended for CIMD, RFC 9207 iss and public clients."""
    issuer = AnyHttpUrl(oauth.issuer)
    reg = ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE])
    rev = RevocationOptions(enabled=True)
    meta = build_metadata(issuer, None, reg, rev)
    meta.client_id_metadata_document_supported = True
    meta.authorization_response_iss_parameter_supported = True
    meta.token_endpoint_auth_methods_supported = ["none"]  # public clients only: we keep no client secrets
    # RFC 8414/9207 compare issuers as exact strings; AnyHttpUrl would add a trailing "/" to a path-less
    # issuer (spike S20: the SDK client rejects the code with "iss mismatch").
    body = meta.model_dump(mode="json", exclude_none=True) | {"issuer": oauth.issuer}
    for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
        body[k] = oauth.issuer + urlsplit(body[k]).path
    prm = {
        "resource": oauth.resource,
        "authorization_servers": [oauth.issuer],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "AR2P (CoDi)",
    }
    cors = {"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"}

    async def as_meta(_: Request) -> Response:
        return JSONResponse(body, headers=cors)

    async def pr_meta(_: Request) -> Response:
        return JSONResponse(prm, headers=cors)

    async def token_check(_: Scope, form: dict[str, list[str]]) -> Response | None:
        # RFC 8707 §2: a token for any other resource is refused, not silently re-scoped to us.
        res = (form.get("resource") or [""])[0]
        if res and res.rstrip("/") != oauth.resource:
            return JSONResponse(
                {"error": "invalid_target", "error_description": "resource must be this MCP server"},
                400,
                headers={"Cache-Control": "no-store"},
            )
        return None

    async def register_check(scope: Scope, _: dict[str, list[str]]) -> Response | None:
        d = oauth.svc.d
        now = d.clock()
        ip = _scope_ip(scope)
        key = f"oauthreg#{ip}#{int(now.timestamp()) // 3600}"
        if d.limiter.hit(key, REGISTER_PER_IP, timedelta(hours=1), now):
            return None
        logger.warning(
            "register rate limited", extra={"event": "oauth.register_refused", "reason": "RATE_LIMITED"}
        )
        return JSONResponse({"error": "slow_down"}, 429, headers={"Retry-After": "3600"})

    async def revoke_check(_: Scope, form: dict[str, list[str]]) -> bytes | None:
        # mcp 2.3's RevocationRequest requires a client_secret field, which a public client never sends.
        # shortcut: patch the form until the SDK makes it optional; drop this guard then.
        if form and "client_secret" not in form:
            return urlencode({k: v[0] for k, v in form.items()} | {"client_secret": ""}).encode()
        return None

    guards: dict[str, Check] = {"/token": token_check, "/register": register_check, "/revoke": revoke_check}
    routes: list[Route] = []
    for r in create_auth_routes(oauth, issuer, None, reg, rev):
        if r.path == "/.well-known/oauth-authorization-server":
            continue
        if r.path in guards:
            r = Route(r.path, _guard(r.app, guards[r.path]), methods=list(r.methods or ()))
        routes.append(r)
    return [
        Route("/.well-known/oauth-authorization-server", as_meta, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource" + AUTH_PATH, pr_meta, methods=["GET"]),
        *routes,
        *login_routes(oauth),
    ]
