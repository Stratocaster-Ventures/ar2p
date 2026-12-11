"""Synchronous Pey API client (docs/reference/pey-api.md §11).

Sync httpx on purpose: every caller is a Lambda handler or a script doing one or two calls per invocation, so
async would add an event loop and nothing else.
"""

import json
import logging
import random
import re
import time
from collections.abc import Callable
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from ar2p.money import pey_amount, to_centavos
from ar2p.pey.concept import sanitize_concept
from ar2p.pey.errors import (
    PeyError,
    PeyGuardError,
    PeyOutcomeUnknown,
    PeyRetryable,
    error_from_response,
)
from ar2p.pey.models import PushCreated, QrCreated, Transaction, TransactionPage
from ar2p.phone import mask_phone, normalize_phone

logger = logging.getLogger("ar2p.pey")

LIVE_BASE_URL = "https://api.pey.mx"
MAX_ATTEMPTS = 3
MIN_EXPIRATION = 360
LOOKUP_MAX_PAGES = 5
LOOKUP_CLOCK_SKEW = 120  # seconds of tolerance between our clock and Pey's `dateCreated`
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
# Only Pey's own rejection envelopes (types from the spec) prove a create wasn't processed; a 503 from a proxy
# or load balancer proves nothing.
_REJECTED: dict[int, frozenset[str]] = {
    429: frozenset({"CALL_LIMIT_REACHED"}),
    503: frozenset({"SERVICE_UNAVAILABLE", "FLAGS_UNAVAILABLE"}),
}
CREATE_DEADLINE = 20.0  # seconds; under the 29 s API Gateway / Lambda budget
_NUM_REF = re.compile(r"[0-9]{1,7}")


class PeyClient:
    """Pey API client with the real-money guards built in.

    - Refuses to construct against `https://api.pey.mx` unless `live=True`.
    - Outside `stage="prod"`: refuses amounts above `max_live_amount` and any phone not in `allowed_phones`
      (an unset allowlist refuses every phone). In prod, `allowed_phones`, when given, still applies.
    - GETs retry 429/5xx/network errors with jitter, at most 3 attempts.
    - Creates (`/codi/pn`, `/codi/qr`) are never blindly retried: see `_create`.
    - `resend_after_lookup_miss`: see `_create`; keep False until OPEN_QUESTIONS Q-PEY-PENDING is answered.
    """

    def __init__(
        self,
        api_key: SecretStr,
        *,
        base_url: str = LIVE_BASE_URL,
        timeout: float = 8.0,
        create_deadline: float = CREATE_DEADLINE,
        max_live_amount: Decimal = Decimal("0.01"),
        allowed_phones: set[str] | None = None,
        stage: str = "dev",
        live: bool = False,
        resend_after_lookup_miss: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        if not isinstance(api_key, SecretStr):
            raise TypeError("api_key must be a pydantic SecretStr")
        if not api_key.get_secret_value().strip():
            raise ValueError("api_key is empty")
        if create_deadline <= 0:
            raise ValueError("create_deadline must be positive")
        if httpx.URL(base_url).host.rstrip(".") == httpx.URL(LIVE_BASE_URL).host and not live:
            raise PeyGuardError("refusing to target the live Pey API (real money) without live=True")
        self.base_url = base_url
        self.stage = stage
        self._max_live_centavos = to_centavos(max_live_amount)
        self._allowed_phones = (
            None if allowed_phones is None else frozenset(normalize_phone(p) for p in allowed_phones)
        )
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()  # noqa: S311 backoff jitter, not crypto
        self._timeout = timeout
        self._create_deadline = create_deadline
        self._resend_after_lookup_miss = resend_after_lookup_miss
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
        )

    def __repr__(self) -> str:
        return f"PeyClient(base_url={self.base_url!r}, stage={self.stage!r})"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    # ---- public API -------------------------------------------------------------------------------------

    def create_push(
        self,
        *,
        amount: Decimal,
        phone: str,
        concept: str,
        num_ref: str,
        expiration: int = MIN_EXPIRATION,
        metadata: dict[str, str],
    ) -> PushCreated:
        """`POST /codi/pn`: send a CoDi push to the payer's phone. `metadata["chargeId"]` is required."""
        centavos = to_centavos(amount)
        phone = normalize_phone(phone)
        self._guard_amount(centavos)
        self._guard_phone(phone)
        charge_id = _check_metadata(metadata)
        if expiration < MIN_EXPIRATION:
            raise ValueError(f"expiration must be >= {MIN_EXPIRATION} seconds")
        body = _json_body(
            centavos,
            phoneNumber=phone,
            concept=sanitize_concept(concept) or None,
            expiration=expiration,
            numRef=_check_num_ref(num_ref),
            metadata=metadata,
        )
        logger.info(
            "creating CoDi push",
            extra={"event": "pey.push.create", "chargeId": charge_id, "phone": mask_phone(phone)},
        )

        def recover(txn: Transaction) -> PushCreated:
            return PushCreated(transactionId=txn.id)

        return self._create("/codi/pn", body, PushCreated, charge_id, centavos, "API_CODI_PN", recover)

    def create_qr(
        self,
        *,
        amount: Decimal,
        concept: str,
        num_ref: str,
        expiration: int,
        metadata: dict[str, str],
        generate_image: bool = False,
    ) -> QrCreated:
        """`POST /codi/qr`. Always expires (>= 360 s) because a QR can be paid repeatedly until it does."""
        centavos = to_centavos(amount)
        self._guard_amount(centavos)
        charge_id = _check_metadata(metadata)
        if expiration < MIN_EXPIRATION:
            raise ValueError(f"expiration must be >= {MIN_EXPIRATION} seconds")
        body = _json_body(
            centavos,
            concept=sanitize_concept(concept) or None,
            expiration=expiration,
            numRef=_check_num_ref(num_ref),
            generateImage=generate_image,
            metadata=metadata,
        )

        def recover(txn: Transaction) -> QrCreated:
            # A QR only becomes a transaction once paid; finding one means a payment already exists.
            raise PeyOutcomeUnknown(
                None, "QR_PAYMENT_EXISTS", f"a QR payment for this charge exists ({txn.id}); reconcile it"
            )

        return self._create("/codi/qr", body, QrCreated, charge_id, centavos, "API_CODI_QR", recover)

    def get_transaction(self, transaction_id: str) -> Transaction:
        """`GET /transaction/{id}`. PENDING after `expiration` is how expiry shows up (there's no EXPIRED)."""
        return self._get(f"/transaction/{_path_segment(transaction_id)}", Transaction)

    def list_transactions(self, next_token: str | None = None) -> TransactionPage:
        """`GET /transaction/api-key`: 80 per page, newest first."""
        return self._get("/transaction/api-key", TransactionPage, next_token)

    def list_qr_transactions(self, qr_id: str, next_token: str | None = None) -> TransactionPage:
        """`GET /transaction/codi/qr/{id}`: the payments of one QR, 20 per page."""
        return self._get(f"/transaction/codi/qr/{_path_segment(qr_id)}", TransactionPage, next_token)

    def find_by_charge_id(
        self,
        charge_id: str,
        *,
        payable_type: str,
        centavos: int,
        created_after: float,
        deadline: float | None = None,
    ) -> Transaction | None:
        """Look for a transaction we created, newest first, until pages predate `created_after`.

        Past `deadline` (a `clock()` value) it raises `PeyOutcomeUnknown` instead of paging on.
        """
        token: str | None = None
        for _ in range(LOOKUP_MAX_PAGES):
            page = self._get("/transaction/api-key", TransactionPage, token, deadline)
            for txn in page.items:
                if (
                    txn.charge_id == charge_id
                    and txn.payableType == payable_type
                    and txn.amount is not None
                    and txn.amount * 100 == centavos
                    and (txn.dateCreated is None or txn.dateCreated >= created_after)
                ):
                    return txn
            oldest = min((t.dateCreated for t in page.items if t.dateCreated is not None), default=None)
            token = page.nextToken
            if token is None or (oldest is not None and oldest < created_after):
                return None
        return None

    # ---- guards -----------------------------------------------------------------------------------------

    def _guard_amount(self, centavos: int) -> None:
        if self.stage != "prod" and centavos > self._max_live_centavos:
            raise PeyGuardError("amount is above max_live_amount; raise it explicitly (stage is not prod)")

    def _guard_phone(self, phone: str) -> None:
        if self._allowed_phones is None and self.stage == "prod":
            return
        if phone not in (self._allowed_phones or frozenset()):
            raise PeyGuardError(f"phone {mask_phone(phone)} is not in allowed_phones")

    # ---- transport --------------------------------------------------------------------------------------

    def _create[M: BaseModel](
        self,
        path: str,
        body: str,
        model: type[M],
        charge_id: str,
        centavos: int,
        payable_type: str,
        recover: Callable[[Transaction], M],
    ) -> M:
        """POST a create without ever blindly resending it (the spec has no idempotency key).

        - 429 `CALL_LIMIT_REACHED`, 503 `SERVICE_UNAVAILABLE`/`FLAGS_UNAVAILABLE`: Pey rejected the
          request, so it's resent with backoff. Any other 429/5xx (a proxy's HTML 503) is outcome unknown.
        - Timeout, connection error or another 5xx: the push may have gone out. Look for our `chargeId` in
          `GET /transaction/api-key` first. Found: return it. Not found: raise `PeyOutcomeUnknown`, or resend
          when `resend_after_lookup_miss=True`. That's off by default until Q-PEY-PENDING confirms a PENDING
          push is listed there right away; otherwise a miss can just mean "not listed yet".
        - The whole call (POSTs, lookups, backoff) is bounded by `create_deadline`; past it,
          `PeyOutcomeUnknown`.
        """
        now = self._clock()
        started = now - LOOKUP_CLOCK_SKEW
        deadline = now + self._create_deadline
        last: PeyError | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            timeout = self._request_timeout(deadline)
            try:
                resp = self._http.post(
                    path, content=body, headers={"Content-Type": "application/json"}, timeout=timeout
                )
            except httpx.TransportError as exc:
                last = PeyRetryable(None, "TRANSPORT_ERROR", type(exc).__name__)
            else:
                if resp.is_success:
                    try:
                        return _parse(resp, model)
                    except PeyError as exc:  # Pey accepted it; an unreadable answer must not invite a retry
                        raise PeyOutcomeUnknown(exc.status, exc.type, exc.message) from None
                err = error_from_response(resp)
                if not isinstance(err, PeyRetryable):
                    raise err
                last = err
                if err.type in _REJECTED.get(resp.status_code, frozenset()):
                    if attempt < MAX_ATTEMPTS:
                        self._backoff(path, attempt, resp.status_code, charge_id, deadline)
                    continue
            # Outcome unknown: Pey may have processed it.
            logger.warning(
                "create outcome unknown; looking up before any retry",
                extra={"event": "pey.create.outcome_unknown", "chargeId": charge_id, "path": path},
            )
            try:
                found = self.find_by_charge_id(
                    charge_id,
                    payable_type=payable_type,
                    centavos=centavos,
                    created_after=started,
                    deadline=deadline,
                )
            except PeyOutcomeUnknown:
                raise
            except PeyError as exc:
                raise PeyOutcomeUnknown(
                    None, "LOOKUP_FAILED", "create outcome unknown and the lookup failed; reconcile first"
                ) from exc
            if found is not None:
                logger.info(
                    "create recovered by lookup",
                    extra={"event": "pey.create.recovered", "chargeId": charge_id, "transactionId": found.id},
                )
                return recover(found)
            if not self._resend_after_lookup_miss:
                raise PeyOutcomeUnknown(
                    None,
                    "NOT_FOUND_AFTER_TIMEOUT",
                    "create outcome unknown and not found yet; reconcile first",
                ) from None
            if attempt < MAX_ATTEMPTS:
                self._backoff(path, attempt, last.status, charge_id, deadline)
        if last is None:  # unreachable while MAX_ATTEMPTS >= 1; outcome-unknown is the safe default
            raise PeyOutcomeUnknown(None, "NO_ATTEMPT", "create made no attempt; reconcile by chargeId")
        raise last

    def _get[M: BaseModel](
        self, path: str, model: type[M], next_token: str | None = None, deadline: float | None = None
    ) -> M:
        params = {"nextToken": next_token} if next_token is not None else None
        last: PeyError | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            timeout = self._request_timeout(deadline)
            try:
                resp = self._http.get(path, params=params, timeout=timeout)
            except httpx.TransportError as exc:
                last = PeyRetryable(None, "TRANSPORT_ERROR", type(exc).__name__)
            else:
                if resp.is_success:
                    return _parse(resp, model)
                if resp.status_code not in _RETRY_STATUS:
                    raise error_from_response(resp)
                last = error_from_response(resp)
            if attempt < MAX_ATTEMPTS:
                self._backoff(path, attempt, last.status, None, deadline)
        if last is None:  # unreachable while MAX_ATTEMPTS >= 1
            raise PeyRetryable(None, "NO_ATTEMPT", "GET made no attempt")
        raise last

    def _request_timeout(self, deadline: float | None) -> float:
        """Per-request timeout, shrunk so no request outlives `deadline`. Past it: `PeyOutcomeUnknown`."""
        if deadline is None:
            return self._timeout
        left = deadline - self._clock()
        if left <= 0:
            raise PeyOutcomeUnknown(
                None,
                "DEADLINE_EXCEEDED",
                "create deadline passed with the outcome unknown; reconcile by chargeId",
            )
        return min(self._timeout, left)

    def _backoff(
        self, path: str, attempt: int, status: int | None, charge_id: str | None, deadline: float | None
    ) -> None:
        delay = self._rng.uniform(0, min(4.0, 0.5 * 2**attempt))  # full jitter
        logger.warning(
            "retrying Pey call",
            extra={
                "event": "pey.retry",
                "path": path,
                "status": status,
                "attempt": attempt,
                "chargeId": charge_id,
            },
        )
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - self._clock()))
        self._sleep(delay)


def _parse[M: BaseModel](resp: httpx.Response, model: type[M]) -> M:
    try:
        parsed = model.model_validate_json(resp.content)
    except ValidationError:
        # Don't attach the body: it may hold payer data.
        raise PeyError(
            resp.status_code, "INVALID_RESPONSE", f"response did not match {model.__name__}"
        ) from None
    raw: Any = json.loads(resp.content)
    unknown = sorted(set(raw) - set(model.model_fields)) if isinstance(raw, dict) else []
    if unknown:
        logger.info("ignored unknown Pey fields", extra={"event": "pey.unknown_fields", "fields": unknown})
    return parsed


def _json_body(centavos: int, **fields: Any) -> str:
    """JSON with `amount` spliced in as a literal 2-decimal number, so no float is ever involved."""
    rest = json.dumps({k: v for k, v in fields.items() if v is not None}, separators=(",", ":"))
    return f'{{"amount":{pey_amount(centavos)}' + ("}" if rest == "{}" else f",{rest[1:]}")


def _check_metadata(metadata: dict[str, str]) -> str:
    """Spec limits (≤ 50 pairs, keys ≤ 40, values ≤ 500), plus a `chargeId` for lookup and matching."""
    if len(metadata) > 50:
        raise ValueError("metadata allows at most 50 pairs")
    for key, value in metadata.items():
        if not isinstance(key, str) or not isinstance(value, str) or len(key) > 40 or len(value) > 500:
            raise ValueError("metadata keys must be str <= 40 chars and values str <= 500 chars")
    charge_id = metadata.get("chargeId")
    if not charge_id:
        raise ValueError("metadata must include a non-empty chargeId")
    return charge_id


def _check_num_ref(num_ref: str) -> str:
    if not isinstance(num_ref, str) or not _NUM_REF.fullmatch(num_ref):
        raise ValueError("num_ref must be 1 to 7 digits")
    return num_ref


def _path_segment(value: str) -> str:
    if not value or "/" in value or value in {".", ".."}:
        raise ValueError("invalid path id")
    return value
