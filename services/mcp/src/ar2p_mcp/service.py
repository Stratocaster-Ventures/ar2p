"""Tool logic without money: mandate lookup, stores, catalog, checkout, spending rules, store requests.

Money paths are in `payments.py`. Every method returns a result model or raises `ToolFail`.
"""

import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from mcp.server.auth.middleware.auth_context import get_access_token

from ar2p.mandate import Mandate, code_prefix, verify_code
from ar2p.mandate.engine import Period, period_usage
from ar2p.ucp import Checkout, UcpError, UcpOutcomeUnknown
from ar2p_mcp.deps import Deps, ToolFail, logger
from ar2p_mcp.models import (
    AllowedStoreOut,
    CartItem,
    CheckoutResult,
    LimitsOut,
    LineOut,
    LinkResult,
    ListStoresResult,
    Money,
    PendingRequestOut,
    PeriodsOut,
    ProductOut,
    RemainingOut,
    RulesResult,
    SearchResult,
    ShippingAddress,
    StoreAccessResult,
    StoreOut,
    TotalOut,
    clean,
    fmt_mxn,
    http_url,
)
from ar2p_mcp.stores import (
    CheckoutRecord,
    MandateRecord,
    MerchantRecord,
    PayState,
    StoreRequest,
    StoreRequestStatus,
)

BAD_CODE_LIMIT = 5
BAD_CODE_WINDOW = timedelta(minutes=15)  # shortcut: fixed 15-min window ≈ "5 per 10 min then 15-min lock"
STORE_REQUESTS_PER_DAY = 3
STORE_REQUEST_TTL = timedelta(hours=24)
EDITABLE = frozenset({PayState.NEW, PayState.FAILED, PayState.EXPIRED})


class Service:
    def __init__(self, deps: Deps) -> None:
        self.d = deps
        # Set by Payments: releases reservations of expired requests before amounts are shown.
        self.reconcile: Callable[[str, datetime], None] = lambda _m, _n: None

    # --- links ---------------------------------------------------------------------------------------------

    def create_url(self) -> str:
        return f"{self.d.mandate_web_url}/m/new"

    def edit_url(self, mandate_id: str) -> str:
        return f"{self.d.mandate_web_url}/m/{mandate_id}/edit"

    def store_request_url(self, req: StoreRequest) -> str:
        return f"{self.d.mandate_web_url}/m/{req.mandate_id}/stores/add?req={req.request_id}"

    # --- mandate -------------------------------------------------------------------------------------------

    def verify_mandate(self, code: str) -> MandateRecord:
        """The mandate behind `code`, or MANDATE_NOT_FOUND / CODE_LOCKED. Never logs the code."""
        prefix = code_prefix(code)
        if prefix is None:
            raise ToolFail(
                "MANDATE_NOT_FOUND", "That is not a valid mandate code.", create_url=self.create_url()
            )
        now = self.d.clock()
        key = f"badcode#{prefix}#{int(now.timestamp()) // int(BAD_CODE_WINDOW.total_seconds())}"
        if self.d.limiter.count(key, now) >= BAD_CODE_LIMIT:
            raise ToolFail("CODE_LOCKED", "Too many wrong codes. Try again in 15 minutes.")
        match: MandateRecord | None = None
        candidates = self.d.mandates.by_prefix(prefix)
        if not candidates:  # Argon2 still runs, so timing doesn't reveal which prefixes exist
            verify_code(code, None)
        for rec in candidates:
            if verify_code(code, rec.code_hash) and match is None:
                match = rec
        if match is None:
            self.d.limiter.hit(key, 10_000, BAD_CODE_WINDOW, now)
            raise ToolFail("MANDATE_NOT_FOUND", "No mandate matches that code.", create_url=self.create_url())
        return match

    def mandate_for(self, code: str | None) -> MandateRecord | None:
        """The caller's mandate. On /mcp/auth it is the OAuth token's subject, and any `mandate_code` argument
        is ignored, so an injected code can't switch mandates. On /mcp (no token) the code is verified."""
        tok = get_access_token()
        if tok is not None and tok.subject:
            rec = self.d.mandates.get(tok.subject)
            if rec is None:
                raise ToolFail(
                    "MANDATE_NOT_FOUND",
                    "The connected mandate no longer exists.",
                    create_url=self.create_url(),
                )
            return rec
        return self.verify_mandate(code) if code else None

    def require_mandate(self, code: str | None) -> MandateRecord:
        rec = self.mandate_for(code)
        if rec is None:
            raise ToolFail(
                "MANDATE_NOT_FOUND",
                "No mandate_code given. Ask the user for their mandate code once, or give them create_url.",
                create_url=self.create_url(),
            )
        return rec

    def usable(self, rec: MandateRecord, now: datetime) -> Mandate:
        """The mandate if it can authorize anything right now, else the §3.6 reason (checks 2 and 3)."""
        m = rec.mandate()
        if m.status != "active":
            raise ToolFail("MANDATE_NOT_ACTIVE", "The mandate is not active.", rules_url=self.edit_url(m.id))
        if not now < m.expires_at:
            raise ToolFail("MANDATE_EXPIRED", "The mandate has expired.", rules_url=self.edit_url(m.id))
        return m

    # --- stores and catalog --------------------------------------------------------------------------------

    def store(self, store_id: str) -> MerchantRecord:
        s = self.d.merchants.get(store_id)
        if s is None or not s.verified:
            raise ToolFail("STORE_UNKNOWN", "Unknown store. Use a store id from list_stores.")
        return s

    def list_stores(self, mandate_code: str | None) -> ListStoresResult:
        allow: set[str] | None = None
        if (rec := self.mandate_for(mandate_code)) is not None:
            allow = {a.id for a in rec.mandate().merchants.allow}
        return ListStoresResult(
            stores=[
                StoreOut(
                    id=s.id,
                    name=s.name,
                    url=s.url,
                    handler_id=s.id,
                    allowed=None if allow is None else s.id in allow,
                )
                for s in self.d.merchants.list()
                if s.verified
            ]
        )

    def search_products(self, store_id: str, query: str, limit: int) -> SearchResult:
        store = self.store(store_id)
        try:
            res = self.d.ucp(store).search_catalog(query, limit)
        except UcpError as e:
            raise ToolFail("MERCHANT_UNAVAILABLE", f"The store's catalog did not answer ({e}).") from None
        out: list[ProductOut] = []
        for p in res.products:
            for v in p.variants:
                if v.price.currency != "MXN":
                    continue
                desc = v.description or p.description
                media = v.media or p.media
                img = next((m.url for m in media if m.type == "image"), None)
                out.append(
                    ProductOut(
                        id=p.id,
                        title=clean(p.title, 120) or "",
                        description=clean(desc.plain or desc.markdown or desc.html, 300) if desc else None,
                        variant_id=v.id,
                        variant_title=clean(v.title, 80) or "",
                        price=Money.of(v.price.amount, v.price.currency),
                        image_url=http_url(img),
                        available=v.availability.available if v.availability else None,
                    )
                )
                if len(out) >= limit:
                    return SearchResult(store_id=store_id, products=out)
        return SearchResult(store_id=store_id, products=out)

    # --- checkout ------------------------------------------------------------------------------------------

    def _result(self, store: MerchantRecord, co: Checkout) -> CheckoutResult:
        lines = [
            LineOut(
                variant_id=li.item.id,
                title=clean(li.item.title, 120) or li.item.id,
                quantity=li.quantity,
                unit_price=Money.of(li.item.price, co.currency),
                total=next((Money.of(t.amount, co.currency) for t in li.totals if t.type == "total"), None),
            )
            for li in co.line_items
        ]
        totals = [
            TotalOut(
                type=t.type,
                display_text=clean(t.display_text, 60),
                amount=t.amount,
                display=fmt_mxn(t.amount),
            )
            for t in co.totals
        ]
        notes = [n for m in co.messages if (n := clean(m.content, 200))]
        return CheckoutResult(
            checkout_id=co.id,
            store_id=store.id,
            store_name=store.name,
            status=co.status,
            line_items=lines,
            totals=totals,
            total=Money.of(co.total(), co.currency),
            currency=co.currency,
            expires_at=co.expires_at,
            notes=notes,
        )

    def _check_codi(self, store: MerchantRecord, co: Checkout) -> None:
        h = co.codi_handler()
        if h is None or h.id != store.id:
            raise ToolFail("STORE_NO_CODI", "This checkout does not offer CoDi from the registered store.")
        if co.currency != "MXN":
            raise ToolFail("CURRENCY_MISMATCH", "CoDi only pays in MXN.")

    @staticmethod
    def _body(items: list[CartItem], address: ShippingAddress | None, email: str | None) -> dict[str, object]:
        body: dict[str, object] = {
            "line_items": [{"item": {"id": i.variant_id}, "quantity": i.quantity} for i in items]
        }
        if address is not None:
            body["fulfillment"] = {"methods": [{"type": "shipping", "destinations": [address.to_ucp()]}]}
        if email:
            body["buyer"] = {"email": email}
        return body

    def create_checkout(
        self, store_id: str, items: list[CartItem], address: ShippingAddress | None, email: str | None
    ) -> CheckoutResult:
        store = self.store(store_id)
        try:
            co = self.d.ucp(store).create_checkout(
                self._body(items, address, email), idempotency_key=str(uuid.uuid4())
            )
        except UcpError as e:
            raise ToolFail(
                "MERCHANT_ERROR", f"The store refused the cart ({e}).", codes=list(e.codes)
            ) from None
        self._check_codi(store, co)
        now = self.d.clock()
        rec = CheckoutRecord(
            checkout_id=co.id,
            store_id=store.id,
            currency=co.currency,
            quoted_total=co.total(),
            created_at=now,
            updated_at=now,
        )
        if not self.d.checkouts.create(rec):
            raise ToolFail("MERCHANT_ERROR", "The store reused a checkout id; create the cart again.")
        return self._result(store, co)

    def update_checkout(
        self, checkout_id: str, items: list[CartItem] | None, address: ShippingAddress | None
    ) -> CheckoutResult:
        rec = self.record(checkout_id)
        if rec.state not in EDITABLE:
            raise ToolFail("CHECKOUT_LOCKED", "A payment request is pending or done; the cart can't change.")
        store = self.store(rec.store_id)
        ucp = self.d.ucp(store)
        try:
            if items is None:
                cur = ucp.get_checkout(checkout_id)
                lines = [
                    {"id": li.id, "item": {"id": li.item.id}, "quantity": li.quantity}
                    for li in cur.line_items
                ]
            else:
                lines = [{"item": {"id": i.variant_id}, "quantity": i.quantity} for i in items]
            body = self._body([], address, None) | {"line_items": lines}
            co = ucp.update_checkout(checkout_id, body, idempotency_key=str(uuid.uuid4()))
        except (UcpError, UcpOutcomeUnknown) as e:
            raise ToolFail("MERCHANT_ERROR", f"The store refused the change ({e}).") from None
        self._check_codi(store, co)
        new = self.d.checkouts.save(
            rec.model_copy(update={"quoted_total": co.total(), "updated_at": self.d.clock()})
        )
        if new is None:
            raise ToolFail("CONFLICT", "The checkout changed meanwhile; call get_checkout_status and retry.")
        return self._result(store, co)

    def record(self, checkout_id: str) -> CheckoutRecord:
        rec = self.d.checkouts.get(checkout_id)
        if rec is None:
            raise ToolFail("CHECKOUT_UNKNOWN", "Unknown checkout_id. Create it with create_checkout first.")
        return rec

    # --- rules ---------------------------------------------------------------------------------------------

    def get_spending_rules(self, mandate_code: str | None) -> RulesResult:
        rec = self.mandate_for(mandate_code)
        if rec is None:
            return RulesResult(create_url=self.create_url())
        m = rec.mandate()
        now = self.d.clock()
        self.reconcile(m.id, now)
        used = period_usage(self.d.spends.entries(m.id), now, m.timezone)
        lim = m.limits

        def left(p: Period) -> str | None:
            cap = lim.cap(p)
            return None if cap is None else fmt_mxn(max(cap - used[p], 0))

        def cap(v: int | None) -> str | None:
            return None if v is None else fmt_mxn(v)

        names = {s.id: s.name for s in self.d.merchants.list()}
        pending = [r for r in self.d.store_requests.for_mandate(m.id) if r.active(now)]
        return RulesResult(
            status=m.status,
            limits=LimitsOut(
                per_purchase=fmt_mxn(lim.per_purchase),
                per_day=cap(lim.per_day),
                per_week=cap(lim.per_week),
                per_month=cap(lim.per_month),
            ),
            spent=PeriodsOut(
                day=fmt_mxn(used[Period.DAY]),
                week=fmt_mxn(used[Period.WEEK]),
                month=fmt_mxn(used[Period.MONTH]),
            ),
            remaining=RemainingOut(day=left(Period.DAY), week=left(Period.WEEK), month=left(Period.MONTH)),
            stores=[AllowedStoreOut(id=a.id, name=names.get(a.id, a.id)) for a in m.merchants.allow],
            pending_store_requests=[
                PendingRequestOut(
                    request_id=r.request_id,
                    store_id=r.store_id,
                    store_name=r.store_name,
                    status=r.status.value.lower(),
                    url=self.store_request_url(r),
                    expires_at=r.expires_at.isoformat(),
                )
                for r in pending
            ],
            expires_at=m.expires_at.isoformat(),
            edit_url=self.edit_url(m.id),
        )

    def request_rules_change(self, mandate_code: str | None) -> LinkResult:
        rec = self.mandate_for(mandate_code)
        if rec is None:
            return LinkResult(
                url=self.create_url(),
                message="Open this link to create your spending rules. I can't create or change them.",
            )
        m = rec.mandate()
        return LinkResult(
            url=self.edit_url(m.id),
            message="Open this link to change your spending rules. I can't change them for you.",
        )

    def request_store_access(self, store_id: str, mandate_code: str | None) -> StoreAccessResult:
        rec = self.require_mandate(mandate_code)
        now = self.d.clock()
        m = self.usable(rec, now)
        store = self.store(store_id)
        if store.id in {a.id for a in m.merchants.allow}:
            return StoreAccessResult(
                status="already_allowed", message_es=f"{store.name} ya está permitida en tus reglas de gasto."
            )
        req = self.store_request(m, store, now)
        return StoreAccessResult(
            status="push_sent" if req.status is StoreRequestStatus.PUSH_SENT else "pending",
            request_id=req.request_id,
            url=self.store_request_url(req),
            message_es=(
                f"Para agregar {store.name} a tus tiendas permitidas, abre el enlace y toca Aprobar. "
                "Te llegará una solicitud CoDi de $0.01 que debes autorizar en tu app bancaria. "
                "Este cobro no se reembolsa."
            ),
            expires_at=req.expires_at.isoformat(),
        )

    def store_request(self, m: Mandate, store: MerchantRecord, now: datetime) -> StoreRequest:
        """The active request for (mandate, store), or a new one (≤ 3 new per mandate per Mexico City day)."""
        if (cur := self.d.store_requests.active(m.id, store.id, now)) is not None:
            return cur
        from zoneinfo import ZoneInfo

        day = now.astimezone(ZoneInfo(m.timezone)).date().isoformat()
        if not self.d.limiter.hit(f"storereq#{m.id}#{day}", STORE_REQUESTS_PER_DAY, timedelta(days=2), now):
            raise ToolFail("RATE_LIMITED", "Too many store requests today. Try again tomorrow.")
        req = StoreRequest(
            request_id=secrets.token_urlsafe(24),  # 192 bits: the link is the only handle
            mandate_id=m.id,
            store_id=store.id,
            store_name=store.name,
            created_at=now,
            expires_at=now + STORE_REQUEST_TTL,
        )
        won = self.d.store_requests.create(req, now)
        logger.info("store request", extra={"event": "store_request.created", "store": store.id})
        return won
