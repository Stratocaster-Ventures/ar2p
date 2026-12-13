"""The money path: pay_with_codi, resend_codi_request, get_checkout_status (mcp-server.md §6, protocol §1.6).

Invariants:
- The payer phone is decrypted from the stored mandate; the amount is the merchant's checkout total. No tool
  input reaches either.
- One live payment request per checkout. `CheckoutRecord` is claimed (state PAYING, version-conditional)
  before the spend is reserved and before `complete` is called; a retry finds the claim and
  replays, never re-sends.
- A new request (resend) only from EXPIRED, after re-evaluating the mandate, with a new spend id and a new UCP
  Idempotency-Key. Retries of one attempt reuse its key.
- The spend is confirmed only when the merchant says `completed` with an order; released on expiry, failure or
  cancel. A refusal never calls `complete`.
"""

import hmac
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ar2p.mandate import (
    Mandate,
    PurchaseRequest,
    Reason,
    SpendStateError,
    evaluate,
    phone_binding,
    sign_purchase_authorization,
)
from ar2p.phone import normalize_phone
from ar2p.ucp import CODI_PUSH, EXPIRED_CODE, Checkout, UcpError, UcpOutcomeUnknown
from ar2p_mcp.deps import ToolFail, logger, mandate_hash
from ar2p_mcp.models import ActionOut, Money, OrderOut, PayResult, StatusResult, clean, http_url
from ar2p_mcp.service import Service
from ar2p_mcp.stores import CheckoutRecord, MandateRecord, MerchantRecord, PayState

LEASE = timedelta(
    seconds=60
)  # > the Lambda timeout: a PAYING claim older than this never reached the merchant
PAYS_PER_DAY = 10
STALE_MAX = 5  # merchant GETs per call at most; the rest wait for the next call (tool budget < 10 s)
RESERVE_GRACE = timedelta(seconds=120)
RETRYABLE_CODES = frozenset({EXPIRED_CODE, "payment_failed"})
LIVE = frozenset({PayState.PAYING, PayState.AWAITING})

REFUSAL_TEXT = {
    Reason.MANDATE_NOT_ACTIVE: "The spending mandate is not active.",
    Reason.MANDATE_EXPIRED: "The spending mandate has expired.",
    Reason.CURRENCY_MISMATCH: "The checkout is not in the mandate's currency.",
    Reason.MERCHANT_NOT_ALLOWED: "This store is not in the user's allowed stores.",
    Reason.HANDLER_NOT_ALLOWED: "The mandate does not allow CoDi push payments.",
    Reason.OVER_PER_PURCHASE: "The total is above the per-purchase limit.",
    Reason.OVER_PER_DAY: "The total would exceed today's limit.",
    Reason.OVER_PER_WEEK: "The total would exceed this week's limit.",
    Reason.OVER_PER_MONTH: "The total would exceed this month's limit.",
    Reason.RATE_LIMITED: "Too many payment requests in a short time. Wait a few minutes.",
}


def _instrument(handler_id: str, phone: str) -> dict[str, Any]:
    last = f"XX{phone[-2:]}"
    return {
        "id": f"pi_{uuid.uuid4().hex}",
        "handler_id": handler_id,
        "type": "codi_phone",
        "credential": {"type": "codi_phone", "phone_number": phone},
        "display": {"phone_last4": last, "label": f"CoDi •••• {last}"},
    }


def _action_out(cfg: dict[str, Any]) -> ActionOut:
    return ActionOut(
        amount=Money.of(int(cfg["amount"]), str(cfg.get("currency", "MXN"))),
        beneficiary_name=clean(str(cfg.get("beneficiary_name", "")), 60) or "",
        phone_last4=cfg.get("phone_last4"),
        expires_at=str(cfg["expires_at"]),
        instructions_es=clean(str(cfg.get("instructions_es", "")), 300) or "",
    )


def _seconds_left(action: dict[str, Any] | None, now: datetime) -> int | None:
    if action is None:
        return None
    try:
        return max(0, int((datetime.fromisoformat(str(action["expires_at"])) - now).total_seconds()))
    except (KeyError, TypeError, ValueError):
        return None


class Payments:
    def __init__(self, svc: Service) -> None:
        self.s = svc
        self.d = svc.d
        svc.reconcile = self.reconcile_stale

    # --- pay / resend ------------------------------------------------------------------------------------

    def pay(self, checkout_id: str, mandate_code: str | None, *, resend: bool) -> PayResult:
        rec = self.s.record(checkout_id)
        mrec = self.s.require_mandate(mandate_code)
        if rec.mandate_id is not None and rec.mandate_id != mrec.mandate_id:
            raise ToolFail("CHECKOUT_IN_USE", "This checkout is being paid under another mandate.")
        store = self.s.store(rec.store_id)
        if resend and rec.state in LIVE:
            rec, _ = self.refresh(rec, store)  # the request may have expired since the last poll
        if rec.state in LIVE:
            return self._replay(rec)
        if rec.state is PayState.PAID:
            raise ToolFail(
                "ALREADY_PAID", "This checkout is already paid. Call get_checkout_status for the order."
            )
        if rec.state is PayState.CANCELED:
            raise ToolFail("CHECKOUT_CANCELED", "The store canceled this checkout. Create a new one.")
        if resend and rec.state is not PayState.EXPIRED:
            raise ToolFail("NOT_EXPIRED", "resend_codi_request only works after the request expired.")
        if not resend and rec.state is PayState.EXPIRED:
            raise ToolFail(
                "REQUEST_EXPIRED",
                "The CoDi request expired. Ask the user, then call resend_codi_request to send a new one.",
            )
        return self._request(rec, store, mrec)

    def _request(self, rec: CheckoutRecord, store: MerchantRecord, mrec: MandateRecord) -> PayResult:
        now = self.d.clock()
        m = mrec.mandate()
        co = self._get(store, rec.checkout_id)
        self.s._check_codi(store, co)
        handler = co.codi_handler()
        if handler is None:  # _check_codi already refused this; kept explicit so -O can't drop it
            raise ToolFail("STORE_NO_CODI", "This checkout does not offer CoDi from the registered store.")
        binding = handler.config.get("checkout_binding") or {}
        if co.id != rec.checkout_id or (binding and binding.get("id") != rec.checkout_id):
            raise ToolFail("MERCHANT_ERROR", "The store returned a different checkout.")
        codes = set(co.error_codes())
        retryable = co.status == "incomplete" and bool(codes) and codes <= RETRYABLE_CODES
        if co.status in {"complete_in_progress", "completed"}:
            # A concurrent call for this checkout got there first: report its request, don't make another.
            cur = self.s.record(rec.checkout_id)
            if cur.state in LIVE:
                return self._replay(cur)
        if co.status != "ready_for_complete" and not retryable:
            notes = [n for x in co.messages if (n := clean(x.content, 200))]
            raise ToolFail("CHECKOUT_NOT_READY", "The store needs more information first.", notes=notes)
        total = co.total()
        if total != rec.quoted_total:
            # The user approved a different total: show the new one before any request goes out.
            self.d.checkouts.save(rec.model_copy(update={"quoted_total": total, "updated_at": now}))
            raise ToolFail(
                "PRICE_CHANGED",
                "The store's total changed. Show the user the new total and ask again before paying.",
                new_total=Money.of(total, co.currency).model_dump(),
            )
        max_amount = handler.config.get("max_amount")
        if isinstance(max_amount, int) and total > max_amount:
            raise ToolFail("OVER_MERCHANT_MAX", "The total is above what this store accepts by CoDi.")

        req = PurchaseRequest(merchant=handler.id, handler=CODI_PUSH, amount=total, currency=co.currency)
        self.reconcile_stale(m.id, now, skip=rec.checkout_id)
        decision = evaluate(m, self.d.spends.entries(m.id), req, now)
        if not decision.allow:
            return self._refused(rec.checkout_id, decision.reason, m, store, now)
        day = now.astimezone(ZoneInfo(m.timezone)).date().isoformat()
        if not self.d.limiter.hit(f"pay#{m.id}#{day}", PAYS_PER_DAY, timedelta(days=2), now):
            return self._refused(rec.checkout_id, Reason.RATE_LIMITED, m, store, now)

        attempt = rec.attempt + 1
        spend_id = f"{rec.checkout_id}#{attempt}"
        claim = self.d.checkouts.save(
            rec.model_copy(
                update={
                    "state": PayState.PAYING,
                    "mandate_id": m.id,
                    "attempt": attempt,
                    "spend_id": spend_id,
                    "idem_key": str(uuid.uuid4()),
                    "amount": total,
                    "action": None,
                    "updated_at": now,
                }
            )
        )
        if claim is None:  # a concurrent call claimed it first
            return self._replay(self.s.record(rec.checkout_id))
        expires = (
            now
            + timedelta(seconds=int(handler.config.get("request_expiration_seconds", 600)))
            + RESERVE_GRACE
        )
        try:
            reserved = self.d.spends.reserve(m, spend_id, handler.id, total, now, expires)
        except Exception:
            logger.exception(
                "reserve failed", extra={"event": "pay.reserve_error", "checkout": rec.checkout_id}
            )
            try:  # the write may have landed before the error; don't leave it holding the cap
                self.d.spends.release(m.id, spend_id)
            except Exception:
                logger.warning("release after reserve error failed", extra={"event": "spend.release_refused"})
            self.d.checkouts.save(claim.model_copy(update={"state": rec.state}))
            raise ToolFail(
                "TRY_AGAIN", "Could not reserve the amount; nothing was sent. Try again."
            ) from None
        if not reserved.allow:
            self.d.checkouts.save(claim.model_copy(update={"state": rec.state}))
            return self._refused(rec.checkout_id, reserved.reason, m, store, now)
        return self._complete(claim, store, handler.id, m, mrec, co, now)

    def _complete(
        self,
        claim: CheckoutRecord,
        store: MerchantRecord,
        handler_id: str,
        m: Mandate,
        mrec: MandateRecord,
        co: Checkout,
        now: datetime,
    ) -> PayResult:
        try:
            if claim.amount is None or claim.idem_key is None:
                raise ValueError("claimed checkout has no amount or idempotency key")
            phone = normalize_phone(self.d.phones.decrypt(m.id, mrec.phone_enc))  # the only phone source
            if not hmac.compare_digest(phone_binding(m.id, phone), m.payer.phone_binding):
                raise ValueError("stored phone does not match the mandate's phone_binding")
            token = sign_purchase_authorization(
                signer=self.d.signer,
                issuer=self.d.issuer,
                mandate=m,
                handler_id=handler_id,
                checkout_id=claim.checkout_id,
                amount=claim.amount,
                currency=co.currency,
                now=now,
            )
        except Exception:
            logger.exception(
                "prepare failed", extra={"event": "pay.prepare_error", "checkout": claim.checkout_id}
            )
            self._end(claim, PayState.FAILED)
            raise ToolFail("INTERNAL", "Could not prepare the payment request; nothing was sent.") from None
        body = {
            "payment": {"instruments": [_instrument(handler_id, phone)]},
            "dev.ar2p.spending_mandate": {"authorization": token},
        }
        try:
            res = self.d.ucp(store).complete_checkout(claim.checkout_id, body, idempotency_key=claim.idem_key)
        except UcpOutcomeUnknown:
            # Keep the claim and the reservation: the push may be out. Only get_checkout_status reconciles.
            logger.warning(
                "complete outcome unknown", extra={"event": "pay.unknown", "checkout": claim.checkout_id}
            )
            raise ToolFail(
                "OUTCOME_UNKNOWN",
                "The store did not confirm. A CoDi request MAY have been sent. Do not call pay_with_codi "
                "again; call get_checkout_status.",
            ) from None
        except UcpError as e:
            self._end(claim, PayState.FAILED)
            return PayResult(
                checkout_id=claim.checkout_id, status="failed", reason="MERCHANT_REFUSED", message=str(e)
            )
        logger.info(
            "complete answered",
            extra={"event": "pay.completed_call", "checkout": claim.checkout_id, "state": res.status},
        )
        if res.status == "complete_in_progress" and (act := res.await_action()) is not None:
            try:
                out = _action_out(act.config)
            except (KeyError, TypeError, ValueError):
                out = None
            if out is not None:
                saved = self.d.checkouts.save(
                    claim.model_copy(update={"state": PayState.AWAITING, "action": act.config})
                )
                if saved is None:
                    return self._replay(self.s.record(claim.checkout_id))
                return PayResult(checkout_id=claim.checkout_id, status="awaiting_bank_approval", action=out)
        if res.status in {"complete_in_progress", "completed"}:
            # In flight but without a readable Action, or paid already: status polling takes it from here.
            return PayResult(
                checkout_id=claim.checkout_id,
                status="awaiting_bank_approval",
                message="Request sent. Call get_checkout_status for the result.",
            )
        self._end(claim, PayState.FAILED)
        notes = "; ".join(n for x in res.messages if (n := clean(x.content, 200)))
        return PayResult(
            checkout_id=claim.checkout_id,
            status="failed",
            reason="MERCHANT_REFUSED",
            message=notes or f"The store answered {res.status}.",
        )

    def _refused(
        self, checkout_id: str, reason: Reason, m: Mandate, store: MerchantRecord, now: datetime
    ) -> PayResult:
        add_url = None
        if reason is Reason.MERCHANT_NOT_ALLOWED:
            try:
                add_url = self.s.store_request_url(self.s.store_request(m, store, now))
            except ToolFail:
                add_url = None  # rate-limited: the refusal still explains itself
        logger.info(
            "pay refused",
            extra={
                "event": "pay.refused",
                "reason": reason.value,
                "store": store.id,
                "mandate": mandate_hash(m.id),
            },
        )
        return PayResult(
            checkout_id=checkout_id,
            status="refused",
            reason=reason.value,
            message=REFUSAL_TEXT.get(reason, reason.value),
            rules_url=self.s.edit_url(m.id),
            add_store_url=add_url,
        )

    def _replay(self, rec: CheckoutRecord) -> PayResult:
        if rec.state is PayState.AWAITING and rec.action:
            return PayResult(
                checkout_id=rec.checkout_id,
                status="awaiting_bank_approval",
                action=_action_out(rec.action),
                message="A CoDi request was already sent for this checkout. Do not send another; "
                "poll get_checkout_status.",
            )
        raise ToolFail(
            "IN_PROGRESS",
            "A payment request for this checkout is in progress. Call get_checkout_status; "
            "do not call pay_with_codi again.",
        )

    # --- status / reconciliation -------------------------------------------------------------------------

    def _get(self, store: MerchantRecord, checkout_id: str) -> Checkout:
        try:
            return self.d.ucp(store).get_checkout(checkout_id)
        except UcpError as e:
            raise ToolFail(
                "MERCHANT_UNAVAILABLE", f"The store did not answer ({e}). Try again shortly."
            ) from None

    def _end(self, rec: CheckoutRecord, state: PayState) -> CheckoutRecord | None:
        """Release the reservation (idempotent) and move to a terminal-for-this-attempt state."""
        if rec.mandate_id and rec.spend_id:
            try:
                self.d.spends.release(rec.mandate_id, rec.spend_id)
            except SpendStateError:
                logger.warning(
                    "release refused", extra={"event": "spend.release_refused", "checkout": rec.checkout_id}
                )
            except LookupError:
                pass  # never reserved (refusal between claim and reserve)
        return self.d.checkouts.save(rec.model_copy(update={"state": state, "updated_at": self.d.clock()}))

    def refresh(self, rec: CheckoutRecord, store: MerchantRecord) -> tuple[CheckoutRecord, Checkout]:
        """Fold the merchant's view into our record; the merchant is authoritative for paid/expired."""
        co = self._get(store, rec.checkout_id)
        now = self.d.clock()
        state, action = rec.state, rec.action
        codes = set(co.error_codes())
        if co.status == "completed" and co.order is not None and rec.state is not PayState.PAID:
            if rec.mandate_id and rec.spend_id:
                try:
                    self.d.spends.confirm(rec.mandate_id, rec.spend_id)
                except SpendStateError:  # paid after we released it (Q-LATE-PAID): log, still report paid
                    logger.warning(
                        "late paid", extra={"event": "spend.late_paid", "checkout": rec.checkout_id}
                    )
            state = PayState.PAID
        elif co.status == "canceled" and rec.state is not PayState.CANCELED:
            state = PayState.CANCELED
        elif co.status == "complete_in_progress" and rec.state in LIVE:
            act = co.await_action()
            state, action = PayState.AWAITING, act.config if act is not None else rec.action
        elif rec.state in LIVE and co.status in {"incomplete", "ready_for_complete", "requires_escalation"}:
            lease_over = now - rec.updated_at > LEASE
            if rec.state is PayState.PAYING and not lease_over:
                pass  # our complete may still be in flight; these codes can be the previous attempt's
            elif EXPIRED_CODE in codes:
                state = PayState.EXPIRED
            else:
                state = PayState.FAILED
        if (state, action) == (rec.state, rec.action):
            return rec, co
        ended = state in {PayState.EXPIRED, PayState.FAILED, PayState.CANCELED} and rec.state in LIVE
        if ended and rec.mandate_id and rec.spend_id:
            try:
                self.d.spends.release(rec.mandate_id, rec.spend_id)
            except (SpendStateError, LookupError):
                logger.warning(
                    "release refused", extra={"event": "spend.release_refused", "checkout": rec.checkout_id}
                )
        saved = self.d.checkouts.save(
            rec.model_copy(update={"state": state, "action": action, "updated_at": now})
        )
        logger.info(
            "checkout state",
            extra={"event": "checkout.state", "checkout": rec.checkout_id, "state": state.value},
        )
        return (saved or self.s.record(rec.checkout_id)), co

    def reconcile_stale(self, mandate_id: str, now: datetime, skip: str | None = None) -> None:
        """Ask the merchant about this mandate's requests that should have expired, so an abandoned request
        doesn't hold its reservation (and the user's caps) forever. Best effort, bounded."""
        for rec in self.d.checkouts.live_for_mandate(mandate_id)[:STALE_MAX]:
            stale = (_seconds_left(rec.action, now) == 0) or (
                rec.state is PayState.PAYING and now - rec.updated_at > LEASE
            )
            if rec.checkout_id == skip or not stale:
                continue
            try:
                self.refresh(rec, self.s.store(rec.store_id))
            except ToolFail:
                logger.warning(
                    "stale reconcile failed",
                    extra={"event": "checkout.reconcile_failed", "checkout": rec.checkout_id},
                )

    def status(self, checkout_id: str) -> StatusResult:
        rec = self.s.record(checkout_id)
        store = self.s.store(rec.store_id)
        rec, co = self.refresh(rec, store)
        now = self.d.clock()
        st = rec.state
        if st is PayState.PAID:
            order = co.order
            return StatusResult(
                checkout_id=checkout_id,
                status="paid",
                order=None
                if order is None
                else OrderOut(
                    name=clean(order.label, 40) or order.id,
                    id=order.id,
                    url=http_url(order.permalink_url),  # the pay widget links it: https only
                ),
                message="Paid. The store confirmed the order.",
            )
        if st is PayState.AWAITING:
            return StatusResult(
                checkout_id=checkout_id,
                status="awaiting_bank_approval",
                seconds_left=_seconds_left(rec.action, now),
                message="NOT paid yet: waiting for the user to approve in their bank app.",
            )
        if st is PayState.PAYING:
            return StatusResult(
                checkout_id=checkout_id,
                status="awaiting_bank_approval",
                message="NOT paid yet: the store has not confirmed the request. Check again shortly.",
            )
        if st is PayState.EXPIRED:
            return StatusResult(
                checkout_id=checkout_id,
                status="expired",
                message="NOT paid: the request expired. Ask the user before resend_codi_request.",
            )
        if st is PayState.FAILED:
            return StatusResult(
                checkout_id=checkout_id, status="failed", message="NOT paid: the request failed."
            )
        if st is PayState.CANCELED:
            return StatusResult(checkout_id=checkout_id, status="canceled", message="NOT paid: canceled.")
        # Not an error (Dec 12 rehearsal: hosts painted it red): the cart exists, nobody asked to pay yet.
        return StatusResult(
            checkout_id=checkout_id,
            status="not_started",
            message="NOT paid: no payment was requested for this checkout yet.",
        )
