"""Mandate web flows: create + verify, reveal the code once, edit (narrow or bank-approved widen), revoke,
approve or decline a store request, and settle a paid $0.01 push (webhook or poll). No HTTP here.

Every effect is conditional (mandate `version`, approval `version`, store request status), so a double
submit, a redelivered webhook and a racing poll each apply once. See README.md for the state machines.
"""

import hashlib
import hmac
import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from ar2p.mandate import code_prefix, generate_code, verify_code
from ar2p.pey import PeyError, PeyGuardError, PeyOutcomeUnknown
from ar2p.pey.models import PushCreated, Transaction
from ar2p.phone import mask_phone, normalize_phone
from ar2p_mandate_web.repo import Approval, Approvals, AStatus, Kind, Mandates, Status, WebMandate
from ar2p_mandate_web.rules import (
    STATUS_DOC,
    TZ,
    FormError,
    Terms,
    document,
    parse_terms,
    sign,
    widens,
    with_terms,
)
from ar2p_mcp.deps import mandate_hash
from ar2p_mcp.service import BAD_CODE_LIMIT, BAD_CODE_WINDOW
from ar2p_mcp.stores import (
    Limiter,
    MerchantRecord,
    MerchantStore,
    PhoneCipher,
    StoreRequest,
    StoreRequestStatus,
)

logger = logging.getLogger("ar2p.web")

AMOUNT = Decimal("0.01")
PUSH_TTL = timedelta(seconds=600)  # Pey `expiration` (>= 360 s)
CONCEPT = {
    Kind.VERIFY: "Verificacion AR2P",
    Kind.STORE: "Agregar tienda AR2P",
    Kind.CHANGE: "Cambio reglas AR2P",
}
MAX_PUSHES = 3  # per mandate verification, per store request (ADR 004)
PUSHES_PER_PHONE_DAY = 6
PUSHES_PER_IP_HOUR = 10
CREATES_PER_IP_HOUR = 5
_S = StoreRequestStatus


class Pey(Protocol):
    def create_push(
        self,
        *,
        amount: Decimal,
        phone: str,
        concept: str,
        num_ref: str,
        expiration: int,
        metadata: dict[str, str],
    ) -> PushCreated: ...

    def get_transaction(self, transaction_id: str) -> Transaction: ...


class StoreRequests(Protocol):
    def get(self, request_id: str) -> StoreRequest | None: ...
    def transition(
        self, cur: StoreRequest, status: StoreRequestStatus, push_count: int
    ) -> StoreRequest | None: ...


class WebFail(Exception):
    """An outcome the page shows in Spanish, with an HTTP status."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


NOT_FOUND = ("NOT_FOUND", "No encontramos esta página. Revisa el enlace.", 404)


def _h(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode()).hexdigest()


def owner_hash(token: str) -> str:
    return _h("owner", token)


class Flows:
    def __init__(
        self,
        *,
        mandates: Mandates,
        approvals: Approvals,
        merchants: MerchantStore,
        store_requests: StoreRequests,
        limiter: Limiter,
        phones: PhoneCipher,
        signer: Any,
        pey: Pey,
        issuer: str,
        clock: Callable[[], datetime],
    ) -> None:
        self.mandates, self.approvals, self.merchants = mandates, approvals, merchants
        self.requests, self.limiter, self.phones = store_requests, limiter, phones
        self.signer, self.pey, self.issuer, self.clock = signer, pey, issuer, clock

    # --- lookups --------------------------------------------------------------------------------------------

    def known_stores(self) -> dict[str, MerchantRecord]:
        return {s.id: s for s in self.merchants.list() if s.verified}

    def mandate(self, mandate_id: str) -> WebMandate:
        m = self.mandates.get(mandate_id) if mandate_id.startswith("mdt_") else None
        if m is None:
            raise WebFail(*NOT_FOUND)
        return m

    def is_expired(self, m: WebMandate) -> bool:
        return self.clock() >= datetime.fromisoformat(m.rules["expires_at"])

    def approval(self, mandate_id: str, approval_id: str) -> Approval:
        a = self.approvals.get(approval_id) if approval_id.startswith("apr_") else None
        if a is None or a.mandate_id != mandate_id:
            raise WebFail(*NOT_FOUND)
        return a

    def latest_verification(self, mandate_id: str) -> Approval | None:
        found = None
        for n in range(1, MAX_PUSHES + 1):
            if (a := self.approvals.get(self._verify_id(mandate_id, n))) is None:
                break
            found = a
        return found

    @staticmethod
    def _verify_id(mandate_id: str, n: int) -> str:
        return "apr_" + _h("verify", mandate_id, str(n))[:32]

    # --- create + verify ------------------------------------------------------------------------------------

    def create(self, form: dict[str, str], stores: list[str], *, nonce: str, owner: str, ip: str) -> Approval:
        """New mandate (PENDING_VERIFICATION) + the $0.01 verification push. Same `nonce` → same mandate and
        push (double submit). Raises FormError or WebFail."""
        now = self.clock()
        try:
            phone = normalize_phone(form.get("phone", ""))
        except (TypeError, ValueError):
            raise FormError("phone", "Escribe tu número celular de 10 dígitos.") from None
        known = self.known_stores()
        terms = parse_terms(form, stores, known, now)
        mid = "mdt_" + _h("mandate", nonce)[:26]
        if (cur := self.mandates.get(mid)) is not None:
            if not hmac.compare_digest(cur.owner_hash, owner_hash(owner)):
                raise WebFail(*NOT_FOUND)
            if (a := self.latest_verification(mid)) is not None:
                return a
            phone = self._phone(cur)  # the stored phone, never a resubmitted form's
        else:
            if not self.limiter.hit(
                f"create#ip#{ip}#{now:%Y%m%d%H}", CREATES_PER_IP_HOUR, timedelta(hours=2), now
            ):
                raise WebFail(
                    "RATE_LIMITED", "Demasiados intentos. Espera una hora e inténtalo de nuevo.", 429
                )
            doc = document(
                mandate_id=mid,
                issuer=self.issuer,
                phone10=phone,
                terms=terms,
                known=known,
                created_at=now,
                status=Status.PENDING_VERIFICATION,
            )
            m = WebMandate(
                mandate_id=mid,
                status=Status.PENDING_VERIFICATION,
                rules=doc,
                phone_enc=self.phones.encrypt(mid, phone),
                phone_masked=mask_phone(phone),
                owner_hash=owner_hash(owner),
                created_at=now,
            )
            self.mandates.create(m)  # lost a race: the winner wrote the same id, carry on with its push
            logger.info("mandate created", extra={"event": "mandate.created", "mandate": mandate_hash(mid)})
        return self._push(Approval(**self._new(Kind.VERIFY, mid, self._verify_id(mid, 1), now)), phone, ip)

    def resend_verification(self, mandate_id: str, *, owner: str, ip: str) -> Approval:
        m = self.mandate(mandate_id)
        if not hmac.compare_digest(m.owner_hash, owner_hash(owner)):
            raise WebFail(*NOT_FOUND)
        last = self.latest_verification(mandate_id)
        if m.status is not Status.PENDING_VERIFICATION or last is None:
            raise WebFail("NOT_PENDING", "Este número ya está verificado.")
        last = self.refresh(last)
        if last.status in {AStatus.CLAIMED, AStatus.SENT, AStatus.PAID}:
            return last
        n = next(n for n in range(1, MAX_PUSHES + 1) if self._verify_id(mandate_id, n) == last.approval_id)
        if n >= MAX_PUSHES:
            raise WebFail(
                "TOO_MANY_PUSHES", "Ya enviamos 3 solicitudes. Crea tus reglas de nuevo más tarde.", 429
            )
        new = Approval(**self._new(Kind.VERIFY, mandate_id, self._verify_id(mandate_id, n + 1), self.clock()))
        return self._push(new, self._phone(m), ip)

    def reveal_code(self, mandate_id: str, *, owner: str) -> str:
        """Generate and return the mandate code, once, to the browser that created the mandate."""
        m = self.mandate(mandate_id)
        if not hmac.compare_digest(m.owner_hash, owner_hash(owner)):
            raise WebFail("NOT_OWNER", "Solo el navegador donde creaste tus reglas puede ver el código.", 403)
        if m.status is not Status.ACTIVE:
            raise WebFail("NOT_ACTIVE", "Tus reglas aún no están activas.")
        if m.code_hash is not None:
            raise WebFail("CODE_SHOWN", "El código ya se mostró una vez y no se puede volver a mostrar.", 410)
        new = generate_code()
        if (
            self.mandates.save(m.model_copy(update={"code_prefix": new.prefix, "code_hash": new.hash}))
            is None
        ):
            raise WebFail("CODE_SHOWN", "El código ya se mostró una vez y no se puede volver a mostrar.", 410)
        logger.info(
            "code revealed", extra={"event": "mandate.code_revealed", "mandate": mandate_hash(mandate_id)}
        )
        return new.code.get_secret_value()

    # --- edit + revoke --------------------------------------------------------------------------------------

    def check_code(self, m: WebMandate, code: str, *, lock: bool = True) -> None:
        """The mandate code. Wrong codes count against this mandate AND the pasted prefix (the MCP server's
        counter), so varying the prefix doesn't dodge the lock. Argon2 always runs (no prefix timing hint)."""
        now = self.clock()
        window = int(now.timestamp()) // int(BAD_CODE_WINDOW.total_seconds())
        keys = [f"badcode#{code_prefix(code) or '-'}#{window}", f"badcode#{m.mandate_id}#{window}"]
        if lock and any(self.limiter.count(k, now) >= BAD_CODE_LIMIT for k in keys):
            raise WebFail("CODE_LOCKED", "Demasiados códigos incorrectos. Espera 15 minutos.", 429)
        ok = verify_code(code, m.code_hash)  # compares the whole code (prefix included) in constant time
        if not ok:
            for k in keys:
                self.limiter.hit(k, 10_000, BAD_CODE_WINDOW, now)
            raise FormError("code", "El código no coincide con estas reglas.")

    def edit(
        self,
        mandate_id: str,
        code: str,
        form: dict[str, str],
        stores: list[str],
        *,
        nonce: str,
        ip: str,
        owner: str = "",
    ) -> Approval | None:
        """Narrowing applies now (code alone). Widening needs the creating browser (owner cookie) and gets a
        CHANGE approval, applied only when the $0.01 push to the bound phone is paid (ADR 007)."""
        m = self.mandate(mandate_id)
        self._editable(m)
        self.check_code(m, code)
        known = self.known_stores() | {s: self._allowed_store(m, s) for s in Terms.of(m.rules).stores}
        new = parse_terms(form, stores, known, self.clock())
        doc = with_terms(m.rules, new, known)
        widened = widens(Terms.of(m.rules), new)
        log = {"mandate": mandate_hash(mandate_id), "reason": ",".join(widened) or None}
        if not widened:
            if self._write(m, doc, Status.ACTIVE) is None:
                raise WebFail("CONFLICT", "Tus reglas cambiaron mientras editabas. Vuelve a intentarlo.")
            logger.info("mandate narrowed", extra={"event": "mandate.narrowed", **log})
            return None
        if not (owner and hmac.compare_digest(m.owner_hash, owner_hash(owner))):
            # The agent has the code but not the user's browser: it can't even start a widening push.
            raise WebFail(
                "NOT_OWNER",
                "Para ampliar tus reglas, ábrelas en el navegador donde las creaste. "
                "Bajar límites o revocar sí funciona desde aquí.",
                403,
            )
        now = self.clock()
        aid = "apr_" + _h("change", mandate_id, nonce)[:32]
        a = Approval(**self._new(Kind.CHANGE, mandate_id, aid, now), proposed=doc, base_version=m.version)
        logger.info("widen needs bank approval", extra={"event": "mandate.widen_requested", **log})
        return self._push(a, self._phone(m), ip)

    def revoke(self, mandate_id: str, code: str) -> None:
        m = self.mandate(mandate_id)
        if m.status is Status.REVOKED:
            return
        # No lock: someone spamming wrong codes must not stop the owner revoking (revoking only narrows).
        self.check_code(m, code, lock=False)
        for _ in range(3):
            if self._write(m, m.rules, Status.REVOKED) is not None:
                logger.info(
                    "revoked", extra={"event": "mandate.revoked", "mandate": mandate_hash(mandate_id)}
                )
                return
            m = self.mandate(mandate_id)
        raise WebFail("CONFLICT", "No pudimos revocar. Vuelve a intentarlo.")

    def _editable(self, m: WebMandate) -> None:
        if m.status is not Status.ACTIVE or self.is_expired(m):
            raise WebFail("NOT_ACTIVE", "Estas reglas ya no están activas; crea unas nuevas.")
        if m.code_hash is None:
            raise WebFail("NO_CODE", "Primero muestra tu código en la página de verificación.")

    @staticmethod
    def _allowed_store(m: WebMandate, store_id: str) -> MerchantRecord:
        a = next(a for a in m.rules["merchants"]["allow"] if a["id"] == store_id)
        return MerchantRecord(id=a["id"], name=a["name"], ucp_endpoint="", profile_url=a.get("profile", ""))

    # --- store requests (ADR 004) ---------------------------------------------------------------------------

    def store_request(self, mandate_id: str, request_id: str) -> tuple[WebMandate, StoreRequest]:
        m = self.mandate(mandate_id)
        req = self.requests.get(request_id) if request_id else None
        if req is None or req.mandate_id != mandate_id:
            raise WebFail(*NOT_FOUND)
        if req.status in {_S.PENDING, _S.PUSH_SENT} and self.clock() >= req.expires_at:
            self._move(req, _S.EXPIRED)
            req = self.requests.get(request_id) or req
        return m, req

    def store_approval_id(self, req: StoreRequest, n: int) -> str:
        return "apr_" + _h("store", req.request_id, str(n))[:32]

    def approve_store(self, mandate_id: str, request_id: str, *, ip: str) -> Approval:
        m, req = self.store_request(mandate_id, request_id)
        if req.status is _S.PUSH_SENT:  # double tap: the push already went out
            cur = self.approvals.get(self.store_approval_id(req, req.push_count))
            if cur is not None and self.refresh(cur).status is not AStatus.EXPIRED:
                return cur
            req = self.requests.get(request_id) or req
        if req.status is not _S.PENDING:
            raise WebFail("REQUEST_CLOSED", "Esta solicitud ya terminó.")
        if m.status is not Status.ACTIVE or self.is_expired(m):
            raise WebFail("NOT_ACTIVE", "Tus reglas ya no están activas.")
        if req.store_id in {a["id"] for a in m.rules["merchants"]["allow"]}:
            raise WebFail("ALREADY_ALLOWED", "Esta tienda ya está en tus tiendas permitidas.")
        if req.push_count >= MAX_PUSHES:
            raise WebFail("TOO_MANY_PUSHES", "Ya enviamos 3 solicitudes para esta tienda.", 429)
        n = req.push_count + 1
        if self.requests.transition(req, _S.PUSH_SENT, n) is None:  # someone else tapped first
            return self.approve_store(mandate_id, request_id, ip=ip)
        now = self.clock()
        a = Approval(
            **self._new(Kind.STORE, mandate_id, self.store_approval_id(req, n), now),
            request_id=req.request_id,
        )
        try:
            return self._push(a, self._phone(m), ip)
        except WebFail:
            back = self.requests.get(request_id)
            if back is not None and back.status is _S.PUSH_SENT:
                self.requests.transition(back, _S.PENDING, back.push_count)  # the push never went out
            raise

    def decline_store(self, mandate_id: str, request_id: str) -> None:
        _, req = self.store_request(mandate_id, request_id)
        if req.status not in {_S.PENDING, _S.PUSH_SENT}:
            raise WebFail("REQUEST_CLOSED", "Esta solicitud ya terminó.")
        self._move(req, _S.DECLINED)
        logger.info(
            "store declined", extra={"event": "store_request.declined", "mandate": mandate_hash(mandate_id)}
        )

    def _move(self, req: StoreRequest, to: StoreRequestStatus) -> StoreRequest | None:
        """Request → `to` from its open state (retries a concurrent change). DECLINED is final."""
        for _ in range(3):
            if req.status in {_S.APPROVED, _S.DECLINED} or req.status is to:
                return req
            if (new := self.requests.transition(req, to, req.push_count)) is not None:
                return new
            req = self.requests.get(req.request_id) or req
        return None

    # --- pushes ---------------------------------------------------------------------------------------------

    @staticmethod
    def _new(kind: Kind, mandate_id: str, aid: str, now: datetime) -> dict[str, Any]:
        return {
            "approval_id": aid,
            "kind": kind,
            "mandate_id": mandate_id,
            "created_at": now,
            "expires_at": now + PUSH_TTL,
        }

    def _phone(self, m: WebMandate) -> str:
        return normalize_phone(self.phones.decrypt(m.mandate_id, m.phone_enc))  # the only phone source

    def _push(self, a: Approval, phone: str, ip: str) -> Approval:
        """Claim `a` (one push per approval id), apply the rate limits, send the $0.01 push."""
        if not self.approvals.create(a):
            return self.approvals.get(a.approval_id) or a
        now = self.clock()
        day = now.astimezone(ZoneInfo(TZ)).strftime("%Y%m%d")  # Mexico City day
        ph = _h("phone", phone)[:16]  # no raw phone in limiter keys
        if not (
            self.limiter.hit(f"push#phone#{ph}#{day}", PUSHES_PER_PHONE_DAY, timedelta(days=2), now)
            and self.limiter.hit(f"push#ip#{ip}#{now:%Y%m%d%H}", PUSHES_PER_IP_HOUR, timedelta(hours=2), now)
        ):
            self._save(a, status=AStatus.FAILED, note="rate_limited")
            raise WebFail("RATE_LIMITED", "Demasiadas solicitudes de cobro. Inténtalo más tarde.", 429)
        log = {"chargeId": a.approval_id, "kind": a.kind.value, "mandate": mandate_hash(a.mandate_id)}
        try:
            push = self.pey.create_push(
                amount=AMOUNT,
                phone=phone,
                concept=CONCEPT[a.kind],
                num_ref=self.approvals.next_num_ref(),
                expiration=int(PUSH_TTL.total_seconds()),
                metadata={"chargeId": a.approval_id, "kind": a.kind.value},
            )
        except PeyOutcomeUnknown:
            # It may have gone out: never resend. The webhook (chargeId) or expiry settles it.
            logger.warning("push outcome unknown", extra={"event": "push.outcome_unknown", **log})
            return a
        except (PeyGuardError, PeyError) as exc:
            # Pey's type, status and requestId say why (INVALID_STATE: CoDi account not active yet) and are
            # what Pey support asks for. Its message isn't logged: it may echo request fields.
            pey = (
                {"peyType": exc.type, "peyStatus": exc.status, "requestId": exc.request_id}
                if isinstance(exc, PeyError)
                else {}
            )
            logger.warning(
                "push refused", extra={"event": "push.failed", "reason": type(exc).__name__, **pey, **log}
            )
            self._save(a, status=AStatus.FAILED, note=type(exc).__name__)
            if isinstance(exc, PeyGuardError):  # our own live guard: the number may be fine, Pey never saw it
                raise WebFail(
                    "PUSH_FAILED",
                    "Este entorno de prueba solo envía cobros de $0.01 a un número de prueba autorizado. "
                    "No se cobró nada.",
                    502,
                ) from exc
            raise WebFail(
                "PUSH_FAILED", "No pudimos enviar la solicitud CoDi a ese número. Revísalo.", 502
            ) from exc
        logger.info("push sent", extra={"event": "push.sent", "phone": mask_phone(phone), **log})
        return self._save(a, status=AStatus.SENT, txn_id=push.transactionId)

    def _save(self, a: Approval, **update: Any) -> Approval:
        """Write `update` unless the approval moved past it (a webhook can beat the create response)."""
        for _ in range(5):
            cur = self.approvals.get(a.approval_id) or a
            if cur.status is AStatus.PAID:
                return cur
            if update.get("status") is AStatus.SENT and cur.status is not AStatus.CLAIMED:
                return cur
            if (new := self.approvals.save(cur.model_copy(update=update))) is not None:
                return new
        raise WebFail("CONFLICT", "Vuelve a intentarlo.", 503)

    # --- settle: poll or webhook ----------------------------------------------------------------------------

    def refresh(self, a: Approval) -> Approval:
        """Poll path: ask Pey about an unsettled push; settle it when paid, expire it when unpaid and late."""
        if a.status in {AStatus.PAID, AStatus.FAILED}:
            return a
        now = self.clock()
        if a.txn_id is not None:
            try:
                txn = self.pey.get_transaction(a.txn_id)
            except PeyError:
                logger.warning("poll failed", extra={"event": "push.poll_failed", "chargeId": a.approval_id})
                return a
            if txn.status == "PAID":
                return self.settle(a, txn.id, txn.amount, via="poll")
        if now >= a.expires_at and a.status is not AStatus.EXPIRED:
            a = self._save(a, status=AStatus.EXPIRED)
            if a.kind is Kind.STORE and a.status is AStatus.EXPIRED and a.request_id:
                req = self.requests.get(a.request_id)
                if req is not None and req.status is _S.PUSH_SENT:
                    self.requests.transition(req, _S.PENDING, req.push_count)  # may tap Aprobar again
        return a

    def settle(self, a: Approval, txn_id: str, amount: Decimal | None, *, via: str) -> Approval:
        """A paid push: check it's ours and $0.01, apply its effect once, mark the approval PAID."""
        log = {"chargeId": a.approval_id, "transactionId": txn_id, "kind": a.kind.value, "via": via}
        if amount != AMOUNT or (a.txn_id is not None and a.txn_id != txn_id):
            logger.error("payment mismatch", extra={"event": "push.needs_attention", **log})
            return a
        if a.status is AStatus.PAID:
            return a
        note = {Kind.VERIFY: self._activate, Kind.STORE: self._add_store, Kind.CHANGE: self._apply_change}[
            a.kind
        ](a)
        logger.info("push paid", extra={"event": "push.paid", "reason": note, **log})
        return self._save(a, status=AStatus.PAID, txn_id=txn_id, note=note)

    def _write(self, m: WebMandate, doc: dict[str, Any], status: Status, **extra: Any) -> WebMandate | None:
        """Re-sign `doc` with `status` and save it as the next version (None: someone else wrote first)."""
        doc = doc | {"status": STATUS_DOC[status]}
        return self.mandates.save(
            m.model_copy(update={"rules": doc, "status": status, "jws": sign(doc, self.signer), **extra})
        )

    def _activate(self, a: Approval) -> str | None:
        for _ in range(3):
            m = self.mandate(a.mandate_id)
            if m.status is not Status.PENDING_VERIFICATION:
                return None if m.status is Status.ACTIVE else "mandate_" + m.status.value.lower()
            doc = m.rules | {"payer": m.rules["payer"] | {"verified_at": self.clock().isoformat()}}
            if self._write(m, doc, Status.ACTIVE, last_approval=a.approval_id) is not None:
                return None
        raise WebFail("CONFLICT", "Vuelve a intentarlo.", 503)

    def _add_store(self, a: Approval) -> str | None:
        req = self.requests.get(a.request_id or "")
        if req is None or req.status is _S.DECLINED:
            return "request_declined"  # paid after Rechazar: not added (ADR 004); the $0.01 isn't refunded
        store = self.merchants.get(req.store_id)
        if store is None:
            return "store_unknown"
        for _ in range(3):
            m = self.mandate(a.mandate_id)
            if m.status is not Status.ACTIVE:
                return "mandate_" + m.status.value.lower()
            allow = m.rules["merchants"]["allow"]
            if store.id in {x["id"] for x in allow}:
                break
            entry = {"id": store.id, "name": store.name, "profile": store.profile_url}
            doc = m.rules | {"merchants": {"mode": "allowlist", "allow": [*allow, entry]}}
            if self._write(m, doc, Status.ACTIVE, last_approval=a.approval_id) is not None:
                break
        else:
            raise WebFail("CONFLICT", "Vuelve a intentarlo.", 503)
        self._move(req, _S.APPROVED)
        return None

    def _apply_change(self, a: Approval) -> str | None:
        m = self.mandate(a.mandate_id)
        if m.last_approval == a.approval_id:
            return None  # already applied (a retry of this settle)
        if m.status is not Status.ACTIVE:
            return "mandate_" + m.status.value.lower()
        if m.version != a.base_version or a.proposed is None:
            return "stale_edit"  # the rules changed after this edit was made: the user edits again
        if self._write(m, a.proposed, Status.ACTIVE, last_approval=a.approval_id) is None:
            return "stale_edit"
        return None


def new_token() -> str:
    return secrets.token_urlsafe(24)
