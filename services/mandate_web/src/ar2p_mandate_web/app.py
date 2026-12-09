"""The mandate web pages (Starlette, server-rendered). Served on Lambda through the Web Adapter (`run.sh`).

Routes: README.md. Every POST checks CSRF except the Pey webhook (Standard Webhooks signature).
"""

import logging
import os
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ar2p.pey.client import LIVE_BASE_URL
from ar2p.webhooks import (
    DedupeStore,
    Outcome,
    PnPaymentReceived,
    WebhookError,
    process_once,
    verify_and_parse,
)
from ar2p_mandate_web.flows import MAX_PUSHES, Flows, WebFail, new_token, owner_hash
from ar2p_mandate_web.repo import Approval, AStatus, Status, WebMandate
from ar2p_mandate_web.rules import MAX_DAYS, PERIODS, TZ, FormError, Terms, pesos
from ar2p_mandate_web.web import (
    HERE,
    OWNER,
    OWNER_AGE,
    SecurityHeaders,
    client_ip,
    csrf_ok,
    page,
    set_cookie,
)
from ar2p_mcp.stores import StoreRequestStatus

logger = logging.getLogger("ar2p.web")
FORM_FIELDS = ("phone", "per_purchase", *PERIODS, "expires_on")
MAX_FORM = 8 * 1024


@dataclass
class WebDeps:
    flows: Flows
    dedupe: DedupeStore
    webhook_secret: str | None


def _form_values(form: FormData) -> tuple[dict[str, str], list[str]]:
    values = {k: str(form.get(k, ""))[:40] for k in FORM_FIELDS}
    stores = [str(s)[:120] for s in form.getlist("stores")][:50]
    return values, stores


def _dates(f: Flows) -> dict[str, str]:
    today = f.clock().astimezone(ZoneInfo(TZ)).date()
    return {
        "min_date": (today + timedelta(days=1)).isoformat(),
        "max_date": (today + timedelta(days=MAX_DAYS)).isoformat(),
        "default_date": (today + timedelta(days=30)).isoformat(),
    }


def _summary(m: WebMandate) -> dict[str, Any]:
    return _view(m.rules)


def _view(doc: dict[str, Any]) -> dict[str, Any]:
    t = Terms.of(doc)
    return {
        "limits": {p: pesos(getattr(t, p)) for p in ("per_purchase", *PERIODS)},
        "stores": doc["merchants"]["allow"],
        "expires_on": t.expires_at.astimezone(ZoneInfo(TZ)).date().isoformat(),
    }


def build_app(deps: WebDeps) -> Starlette:
    f = deps.flows

    def fail(request: Request, e: WebFail) -> Response:
        return page(
            request, "message.html", e.status, tone="error", title="No se pudo completar", body=e.message
        )

    async def form_or_403(request: Request) -> FormData | None:
        if int(request.headers.get("content-length") or 0) > MAX_FORM:
            return None
        form = await request.form(max_files=0, max_fields=80)
        return form if csrf_ok(request, str(form.get("csrf", ""))) else None

    def csrf_fail(request: Request) -> Response:
        body = "Tu sesión expiró. Vuelve a abrir la página e inténtalo de nuevo."
        return page(request, "message.html", 403, tone="error", title="Recarga la página", body=body)

    def wait_url(a: Approval) -> str:
        return f"/m/{a.mandate_id}/a/{a.approval_id}"

    # --- create ---------------------------------------------------------------------------------------------

    def new_page(
        request: Request, values: dict[str, str], stores: list[str], errors: dict[str, str], status: int
    ) -> Response:
        resp = page(
            request,
            "new.html",
            status,
            values=values,
            picked=set(stores),
            errors=errors,
            options=[(s.id, s.name) for s in f.known_stores().values()],
            nonce=new_token(),
            **_dates(f),
        )
        if not request.cookies.get(OWNER):
            set_cookie(resp, OWNER, new_token(), OWNER_AGE, lax=True)  # survives links from the chat app
        return resp

    async def new_get(request: Request) -> Response:
        return new_page(request, {"expires_on": _dates(f)["default_date"]}, [], {}, 200)

    async def new_post(request: Request) -> Response:
        form = await form_or_403(request)
        owner = request.cookies.get(OWNER)
        if form is None or not owner:
            return csrf_fail(request)
        values, stores = _form_values(form)
        if form.get("consent") != "yes":
            return new_page(
                request, values, stores, {"consent": "Acepta el cobro de verificación para seguir."}, 422
            )
        try:
            a = f.create(
                values,
                stores,
                nonce=str(form.get("nonce", ""))[:64] or new_token(),
                owner=owner,
                ip=client_ip(request),
            )
        except FormError as e:
            return new_page(request, values, stores, {e.field: e.message}, 422)
        except WebFail as e:
            return fail(request, e)
        return RedirectResponse(wait_url(a), 303)

    # --- approval waiting page and poll ---------------------------------------------------------------------

    async def wait_get(request: Request) -> Response:
        try:
            a = f.refresh(f.approval(request.path_params["mid"], request.path_params["aid"]))
            m = f.mandate(a.mandate_id)
        except WebFail as e:
            return fail(request, e)
        owner = request.cookies.get(OWNER, "")
        ctx: dict[str, Any] = {"a": a, "m": m, "phone": m.phone_masked, "max_pushes": MAX_PUSHES}
        if a.proposed:  # say exactly what this $0.01 approves, next to what it replaces
            ctx["proposed"], ctx["current"] = _view(a.proposed), _summary(m)
        ctx["is_owner"] = bool(owner) and owner_hash(owner) == m.owner_hash
        if a.request_id and (req := f.requests.get(a.request_id)) is not None:
            ctx["store_name"] = req.store_name
        return page(request, "wait.html", **ctx)

    async def wait_status(request: Request) -> Response:
        try:
            a = f.refresh(f.approval(request.path_params["mid"], request.path_params["aid"]))
        except WebFail as e:
            return JSONResponse({"status": "NOT_FOUND"}, e.status)
        return JSONResponse(
            {
                "status": a.status.value,
                "done": a.status is not AStatus.SENT and a.status is not AStatus.CLAIMED,
            }
        )

    async def resend_post(request: Request) -> Response:
        form = await form_or_403(request)
        if form is None:
            return csrf_fail(request)
        try:
            a = f.resend_verification(
                request.path_params["mid"], owner=request.cookies.get(OWNER, ""), ip=client_ip(request)
            )
        except WebFail as e:
            return fail(request, e)
        return RedirectResponse(wait_url(a), 303)

    # --- mandate page, code reveal --------------------------------------------------------------------------

    async def mandate_get(request: Request) -> Response:
        try:
            m = f.mandate(request.path_params["mid"])
        except WebFail as e:
            return fail(request, e)
        if m.status is Status.PENDING_VERIFICATION and (a := f.latest_verification(m.mandate_id)):
            return RedirectResponse(wait_url(a), 303)
        owner = request.cookies.get(OWNER, "")
        is_owner = bool(owner) and owner_hash(owner) == m.owner_hash
        return page(request, "mandate.html", m=m, s=_summary(m), expired=f.is_expired(m), is_owner=is_owner)

    async def code_post(request: Request) -> Response:
        form = await form_or_403(request)
        if form is None:
            return csrf_fail(request)
        mid = request.path_params["mid"]
        try:
            code = f.reveal_code(mid, owner=request.cookies.get(OWNER, ""))
        except WebFail as e:
            return fail(request, e)
        return page(request, "code.html", code=code, mid=mid)

    # --- edit and revoke ------------------------------------------------------------------------------------

    def edit_page(
        request: Request,
        m: WebMandate,
        values: dict[str, str],
        stores: list[str],
        errors: dict[str, str],
        status: int = 200,
    ) -> Response:
        known = f.known_stores()
        allowed = {a["id"]: a["name"] for a in m.rules["merchants"]["allow"]}
        options = [(s.id, s.name) for s in known.values()] + [
            (i, n) for i, n in allowed.items() if i not in known
        ]
        return page(
            request,
            "edit.html",
            status,
            m=m,
            values=values,
            picked=set(stores),
            errors=errors,
            options=options,
            nonce=new_token(),
            **_dates(f),
        )

    async def edit_get(request: Request) -> Response:
        try:
            m = f.mandate(request.path_params["mid"])
        except WebFail as e:
            return fail(request, e)
        if m.status is not Status.ACTIVE or f.is_expired(m):
            return page(
                request,
                "message.html",
                409,
                tone="error",
                title="Reglas inactivas",
                body="Estas reglas ya no están activas. Crea unas nuevas.",
                link=("/m/new", "Crear reglas"),
            )
        s = _summary(m)
        return edit_page(
            request, m, {**s["limits"], "expires_on": s["expires_on"]}, [a["id"] for a in s["stores"]], {}
        )

    async def edit_post(request: Request) -> Response:
        form = await form_or_403(request)
        if form is None:
            return csrf_fail(request)
        mid = request.path_params["mid"]
        values, stores = _form_values(form)
        code = str(form.get("code", ""))[:40]
        try:
            m = f.mandate(mid)
            if form.get("action") == "revoke":
                f.revoke(mid, code)
                return page(
                    request,
                    "message.html",
                    tone="ok",
                    title="Reglas revocadas",
                    body="Tu agente ya no puede pedir pagos con este código.",
                )
            a = f.edit(
                mid,
                code,
                values,
                stores,
                nonce=str(form.get("nonce", ""))[:64] or new_token(),
                ip=client_ip(request),
                owner=request.cookies.get(OWNER, ""),
            )
        except FormError as e:
            return edit_page(request, m, values, stores, {e.field: e.message}, 422)
        except WebFail as e:
            return fail(request, e)
        if a is None:
            return page(
                request,
                "message.html",
                tone="ok",
                title="Cambios guardados",
                body="Tus nuevos límites ya aplican.",
                link=(f"/m/{mid}", "Ver mis reglas"),
            )
        return RedirectResponse(wait_url(a), 303)

    # --- store approval -------------------------------------------------------------------------------------

    async def store_get(request: Request) -> Response:
        mid, rid = request.path_params["mid"], request.query_params.get("req", "")[:64]
        try:
            m, req = f.store_request(mid, rid)
        except WebFail as e:
            return fail(request, e)
        store = f.merchants.get(req.store_id)
        current = f.approvals.get(f.store_approval_id(req, req.push_count)) if req.push_count else None
        return page(
            request,
            "store_add.html",
            m=m,
            req=req,
            store=store,
            current=current,
            S=StoreRequestStatus,
            max_pushes=MAX_PUSHES,
            expired=f.is_expired(m),
            tz=ZoneInfo(TZ),
        )

    async def store_post(request: Request) -> Response:
        form = await form_or_403(request)
        if form is None:
            return csrf_fail(request)
        mid, rid = request.path_params["mid"], str(form.get("req", ""))[:64]
        try:
            if form.get("action") == "decline":
                f.decline_store(mid, rid)
                return page(
                    request,
                    "message.html",
                    tone="ok",
                    title="Solicitud rechazada",
                    body="No agregamos la tienda. Tus reglas no cambiaron.",
                )
            a = f.approve_store(mid, rid, ip=client_ip(request))
        except WebFail as e:
            return fail(request, e)
        return RedirectResponse(wait_url(a), 303)

    # --- Pey webhook (platform key) -------------------------------------------------------------------------

    async def webhook(request: Request) -> Response:
        if not deps.webhook_secret:
            return PlainTextResponse("webhook not configured", 503)
        body = await request.body()
        try:
            hook = verify_and_parse(deps.webhook_secret, body, request.headers)
        except WebhookError:
            logger.warning("bad webhook", extra={"event": "webhook.rejected"})
            return PlainTextResponse("invalid", 400)
        ev = hook.event
        if not isinstance(ev, PnPaymentReceived):
            return PlainTextResponse("ignored")
        a = f.approvals.get(ev.metadata.externalMetadata.get("chargeId", ""))
        if a is None:
            logger.warning(
                "unknown charge", extra={"event": "webhook.unknown_charge", "transactionId": ev.transactionId}
            )
            return PlainTextResponse("ignored")

        def effect() -> None:
            f.settle(a, ev.transactionId, ev.amount, via="webhook")

        outcome = process_once(deps.dedupe, hook.webhook_id, effect)
        return PlainTextResponse(outcome.value, 409 if outcome is Outcome.IN_FLIGHT else 200)

    def mode() -> str:
        """Which Pey this stage talks to: `off`, `double` or `live`."""
        base = getattr(f.pey, "base_url", None)
        live = base is not None and httpx.URL(base).host == httpx.URL(LIVE_BASE_URL).host
        return "off" if base is None else ("live" if live else "double")

    async def root(request: Request) -> Response:
        # MCP_URL overrides the URL the McpUrl output derives from PLATFORM_HOST (e.g. a custom domain).
        env = os.environ
        host = env.get("PLATFORM_HOST")
        derived = f"https://{host}/mcp" if host else str(request.url.replace(path="/mcp", query=""))
        mcp_url = env.get("MCP_URL") or derived
        return page(request, "home.html", mcp_url=mcp_url, demo=mode() == "double")

    async def health(request: Request) -> Response:
        return PlainTextResponse("ok")

    async def privacy(request: Request) -> Response:
        # Who answers ARCO requests (LFPDPPP art. 16-I: identity and domicile) is deploy config, not code.
        env = os.environ
        return page(
            request,
            "privacy.html",
            responsible=env.get("PRIVACY_RESPONSIBLE"),
            address=env.get("PRIVACY_ADDRESS"),
            contact=env.get("PRIVACY_CONTACT"),
        )

    async def pey_mode(request: Request) -> Response:
        """Which Pey this stage talks to: `off`, `double` or `live`. Scripts that create mandates check it
        first, so they never send a push to a live stage by mistake. No key, URL or phone is exposed."""
        return JSONResponse({"pey": mode()})

    routes = [
        Route("/", root, methods=["GET"]),
        Route("/healthz", health),
        Route("/m/pey-mode", pey_mode, methods=["GET"]),  # before /m/{mid}
        Route("/m/privacidad", privacy, methods=["GET"]),  # before /m/{mid}
        Route("/m/new", new_get, methods=["GET"]),
        Route("/m/new", new_post, methods=["POST"]),
        Route("/m/{mid}", mandate_get, methods=["GET"]),
        Route("/m/{mid}/code", code_post, methods=["POST"]),
        Route("/m/{mid}/resend", resend_post, methods=["POST"]),
        Route("/m/{mid}/edit", edit_get, methods=["GET"]),
        Route("/m/{mid}/edit", edit_post, methods=["POST"]),
        Route("/m/{mid}/stores/add", store_get, methods=["GET"]),
        Route("/m/{mid}/stores/add", store_post, methods=["POST"]),
        Route("/m/{mid}/a/{aid}", wait_get, methods=["GET"]),
        Route("/m/{mid}/a/{aid}/status", wait_status, methods=["GET"]),
        Route("/webhooks/pey/platform", webhook, methods=["POST"]),
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ]
    return Starlette(routes=routes, middleware=[Middleware(SecurityHeaders)])


def _lambda_app() -> Starlette:
    from ar2p_mandate_web.deps import from_env
    from ar2p_mandate_web.web import configure_logging

    configure_logging()
    return build_app(from_env())


def __getattr__(name: str) -> Any:  # `app` is built lazily so importing this module never needs AWS
    if name == "app":
        return _lambda_app()
    raise AttributeError(name)
