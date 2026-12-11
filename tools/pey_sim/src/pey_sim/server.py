"""Pey simulator: a TEST DOUBLE of the Pey CoDi API. It never moves money and never calls Pey.

Shapes follow spec/pey-openapi.json and docs/reference/pey-api.md §1-4, §7. Behaviour knobs are picked by the
last 4 digits of `phoneNumber` (push) or `numRef` (QR, which has no phone); see README.md.
stdlib http.server keeps the workspace free of a web framework for five routes. State and the "pays after N s"
timer are pluggable: here in memory and `threading.Timer`; on Lambda (`aws.py`, ADR 010) DynamoDB and SQS.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

import httpx
from standardwebhooks.webhooks import Webhook

logger = logging.getLogger("pey_sim")

API_KEY_ID = "01SIMULATORAP1KEY0000000000"  # fake apiKeyId the simulator stamps on every event
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_NUMREF = re.compile(r"^[0-9]{1,7}$")
_PHONE = re.compile(r"^[0-9]{10}$")
PAGE_SIZE = 80


def ulid() -> str:
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(_CROCKFORD[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def mask_phone(phone: str) -> str:
    # shortcut: local copy until ar2p.phone.mask_phone merges, then import that instead.
    return phone[:2] + "*" * (len(phone) - 4) + phone[-2:] if len(phone) > 4 else "****"


def _log(message: str, event: str, **context: Any) -> None:
    logger.info(json.dumps({"message": message, "event": event, **context}))


@dataclass
class Config:
    webhook_url: str | None = None
    webhook_secret: str = field(default_factory=lambda: "whsec_" + secrets.token_urlsafe(24), repr=False)
    pay_after: float = 3.0  # seconds until a payable request is paid
    slow_seconds: float = 15.0  # how long knob 0006 stalls its first response (longer than a client timeout)
    # Hosted double only (ADR 010): the bearer token callers must send. None (local): any bearer passes.
    access_token: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> Config:
        cfg = cls(webhook_url=os.environ.get("PEY_SIM_WEBHOOK_URL") or None)
        if secret := os.environ.get("PEY_SIM_WEBHOOK_SECRET"):
            cfg.webhook_secret = secret
        cfg.pay_after = float(os.environ.get("PEY_SIM_PAY_AFTER_SECONDS", cfg.pay_after))
        cfg.slow_seconds = float(os.environ.get("PEY_SIM_SLOW_SECONDS", cfg.slow_seconds))
        return cfg


class ApiError(Exception):
    def __init__(self, status: int, type_: str, message: str) -> None:
        super().__init__(message)
        self.status, self.type, self.message = status, type_, message


def _metadata(body: dict[str, Any]) -> dict[str, str]:
    meta = body.get("metadata", {})
    if not isinstance(meta, dict) or len(meta) > 50:
        raise ApiError(400, "INVALID_PARAMETER", "metadata must be an object with at most 50 keys")
    out: dict[str, str] = {}
    for key, value in meta.items():
        if len(key) > 40 or isinstance(value, dict | list) or len(str(value)) > 500:
            raise ApiError(400, "INVALID_PARAMETER", "metadata keys <= 40 chars, scalar values <= 500 chars")
        # Pey returns every value as a string ("123", "false", "null").
        out[key] = "null" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
    return out


def _amount(body: dict[str, Any], *, allow_zero: bool) -> Decimal:
    raw = body.get("amount")
    if raw is None:
        raise ApiError(400, "INCOMPLETE_PARAMETERS", "amount is required")
    if isinstance(raw, bool) or not isinstance(raw, int | Decimal):
        raise ApiError(400, "INVALID_AMOUNT", "amount must be a number")
    amount = Decimal(raw)
    if amount < 0 or (amount == 0 and not allow_zero) or amount > 1_000_000:
        raise ApiError(400, "INVALID_AMOUNT", "amount out of range")
    return amount


def _num_ref(body: dict[str, Any]) -> str:
    num_ref = body.get("numRef", "0")
    if not isinstance(num_ref, str) or not _NUMREF.match(num_ref):
        raise ApiError(400, "INVALID_PARAMETER", "numRef must be 1-7 digits")
    return num_ref


def _int_field(body: dict[str, Any], name: str, default: int) -> int:
    value = body.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "INVALID_PARAMETER", f"{name} must be an integer")
    return value


def _json_number(value: Decimal) -> int | float:
    # JSON number on the wire, like Pey; only the simulator's serializer touches float.
    return int(value) if value == value.to_integral_value() else float(value)


class Store(Protocol):
    def add(self, txn: dict[str, Any]) -> None: ...
    def get(self, txn_id: str) -> dict[str, Any] | None: ...
    def newest_first(self) -> list[dict[str, Any]]: ...
    def mark_paid(self, txn_id: str) -> dict[str, Any]: ...
    def first_request(self, phone: str) -> bool: ...


# (transactionId, event type, send the webhook?, delay in s): later, call Simulator.pay with the first three.
Schedule = Callable[[str, str, bool, float], None]


def paid_fields() -> dict[str, Any]:
    return {
        "status": "PAID",
        "datePaid": int(time.time()),
        "trackingKey": "".join(secrets.choice("0123456789") for _ in range(10)),
    }


class MemoryStore:
    """In-process state for the local server; resets on restart."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.transactions: dict[str, dict[str, Any]] = {}
        self.slow_seen: set[str] = set()

    def add(self, txn: dict[str, Any]) -> None:
        with self.lock:
            txn["seq"] = len(self.transactions)
            self.transactions[txn["id"]] = txn

    def get(self, txn_id: str) -> dict[str, Any] | None:
        with self.lock:
            txn = self.transactions.get(txn_id)
            return dict(txn) if txn else None

    def newest_first(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(t) for t in sorted(self.transactions.values(), key=lambda t: t["seq"], reverse=True)]

    def mark_paid(self, txn_id: str) -> dict[str, Any]:
        with self.lock:
            txn = self.transactions[txn_id]
            if txn["status"] != "PAID":  # paid once: a second call keeps datePaid and trackingKey
                txn.update(paid_fields())
            return dict(txn)

    def first_request(self, phone: str) -> bool:
        with self.lock:
            first = phone not in self.slow_seen
            self.slow_seen.add(phone)
            return first


class Simulator:
    """Pey routes over a `Store`, plus a `Schedule` that later 'pays' requests and delivers webhooks."""

    def __init__(self, config: Config, store: Store | None = None, schedule: Schedule | None = None) -> None:
        self.config = config
        self.store: Store = store or MemoryStore()
        self._schedule = schedule or self._timer
        self._webhook = Webhook(config.webhook_secret)

    # ---- routes -------------------------------------------------------------------------------------------

    def create_push(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], Callable[[], None] | None]:
        phone = body.get("phoneNumber")
        if phone is None:
            raise ApiError(400, "INCOMPLETE_PARAMETERS", "phoneNumber is required")
        if not isinstance(phone, str) or not _PHONE.match(phone):
            raise ApiError(400, "INVALID_PARAMETER", "phoneNumber must be 10 digits")
        amount = _amount(body, allow_zero=False)
        expiration = _int_field(body, "expiration", 360)
        if expiration < 360:
            raise ApiError(400, "INVALID_PARAMETER", "expiration must be >= 360")
        concept, num_ref, meta = body.get("concept"), _num_ref(body), _metadata(body)
        if concept is not None and not isinstance(concept, str):
            raise ApiError(400, "INVALID_PARAMETER", "concept must be a string")
        knob = phone[-4:]
        _log("push requested", "sim.push_requested", phone=mask_phone(phone), knob=knob)
        self._fail_if_knob(knob)
        txn = self._new_txn(amount, concept, num_ref, meta, "API_CODI_PN", ulid())
        response = {
            "transactionId": txn["id"],
            "codiId": "".join(secrets.choice("0123456789") for _ in range(20)),
        }
        after: Callable[[], None] | None = None
        if knob == "0006" and self.store.first_request(phone):
            time.sleep(
                self.config.slow_seconds
            )  # the txn already exists: a blind client retry creates another
        if knob == "0007":
            # Paid at once; the first delivery is sent before this create response, then 2 redeliveries.
            txn = self.store.mark_paid(txn["id"])
            payload, webhook_id = self._event(txn, "codi.pn.payment_received"), "msg_" + txn["id"]
            self._deliver(webhook_id, payload)

            def after() -> None:
                self._deliver(webhook_id, payload)
                self._deliver(webhook_id, payload)

        elif knob != "0002":
            self._schedule_payment(txn, "codi.pn.payment_received", send_webhook=knob != "0008")
        return 200, response, after

    def create_qr(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], None]:
        amount = _amount(body, allow_zero=True)
        concept = body.get("concept")
        if concept is not None and (not isinstance(concept, str) or len(concept) > 40):
            raise ApiError(400, "INVALID_PARAMETER", "concept must be a string of at most 40 chars")
        expiration = _int_field(body, "expiration", 0)
        if expiration != 0 and expiration < 360:
            raise ApiError(400, "INVALID_PARAMETER", "expiration must be 0 or >= 360")
        if not isinstance(body.get("generateImage", False), bool):
            raise ApiError(400, "INVALID_PARAMETER", "generateImage must be a boolean")
        num_ref, meta = _num_ref(body), _metadata(body)
        knob = num_ref[-4:].rjust(4, "0")
        self._fail_if_knob(knob)
        qr_id = "".join(secrets.choice(_CROCKFORD) for _ in range(10))
        payments = {"0002": 0, "0003": 2}.get(knob, 1)
        for i in range(payments):
            txn = self._new_txn(amount, concept, num_ref, meta, "API_CODI_QR", qr_id)
            self._schedule_payment(
                txn, "codi.qr.payment_received", send_webhook=knob != "0008", extra_delay=i
            )
        qr_string = json.dumps({"TYP": 1, "v": "01", "ic": 0, "IDC": qr_id}, separators=(",", ":"))
        # qrImage stays null: the spec allows null when the image can't be generated, and we render no PNGs.
        return 201, {"id": qr_id, "qrString": qr_string, "qrImage": None}, None

    def get_transaction(self, txn_id: str) -> dict[str, Any]:
        txn = self.store.get(txn_id)
        if txn is None:
            raise ApiError(404, "NOT_FOUND", "Transaction not found")
        return self._view(txn)

    def list_transactions(self, next_token: str | None) -> dict[str, Any]:
        start = 0
        if next_token is not None:
            if not next_token.isdigit():
                raise ApiError(400, "INVALID_PARAMETERS", "invalid nextToken")
            start = int(next_token)
        ordered = self.store.newest_first()
        page = [self._view(t) for t in ordered[start : start + PAGE_SIZE]]
        more = start + PAGE_SIZE < len(ordered)
        return {"items": page, "nextToken": str(start + PAGE_SIZE) if more else None}

    # ---- internals ----------------------------------------------------------------------------------------

    @staticmethod
    def _fail_if_knob(knob: str) -> None:
        if knob == "0004":
            raise ApiError(429, "CALL_LIMIT_REACHED", "API call limit reached for the current period")
        if knob == "0005":
            raise ApiError(503, "SERVICE_UNAVAILABLE", "Service unavailable")

    def _new_txn(
        self,
        amount: Decimal,
        concept: str | None,
        num_ref: str,
        meta: dict[str, str],
        kind: str,
        payable: str,
    ) -> dict[str, Any]:
        txn: dict[str, Any] = {
            "id": ulid(),
            "status": "PENDING",
            "amount": amount,
            "description": concept,
            "numRef": num_ref,
            "externalMetadata": meta,
            "payableType": kind,
            "payableId": payable,
            "dateCreated": int(time.time()),
            "datePaid": None,
            "trackingKey": None,
        }
        self.store.add(txn)
        return txn

    def pay(self, txn_id: str, event_type: str, *, send_webhook: bool) -> bool:
        """Mark the transaction paid (idempotent) and send its webhook. False when the webhook didn't land and
        a retry may help. The webhook-id is derived from the transaction, so a retry is a duplicate that the
        receiver's dedupe drops, as with Pey's own redeliveries."""
        txn = self.store.mark_paid(txn_id)
        _log("transaction paid", "sim.paid", transactionId=txn_id)
        return not send_webhook or self._deliver("msg_" + txn_id, self._event(txn, event_type))

    def _schedule_payment(
        self, txn: dict[str, Any], event_type: str, *, send_webhook: bool, extra_delay: float = 0
    ) -> None:
        self._schedule(txn["id"], event_type, send_webhook, self.config.pay_after + extra_delay)

    def _timer(self, txn_id: str, event_type: str, send_webhook: bool, delay: float) -> None:
        timer = threading.Timer(delay, self.pay, (txn_id, event_type), {"send_webhook": send_webhook})
        timer.daemon = True
        timer.start()

    def _view(self, txn: dict[str, Any]) -> dict[str, Any]:
        """GET /transaction/{id} shape (docs/reference/pey-api.md §3)."""
        view: dict[str, Any] = {
            "id": txn["id"],
            "status": txn["status"],
            "amount": _json_number(txn["amount"]),
            "amountBreakdown": {"base": _json_number(txn["amount"]), "tip": 0, "fee": 0},
            "currency": "MXN",
            "paymentMethod": "CODI",
            "payableType": txn["payableType"],
            "payableId": txn["payableId"],
            "applicationFee": 0,
            "dateCreated": txn["dateCreated"],
            "metadata": {"externalMetadata": dict(txn["externalMetadata"])},
        }
        if txn["description"] is not None:
            view["description"] = view["metadata"]["description"] = txn["description"]
        if txn["status"] == "PAID":
            view["datePaid"] = txn["datePaid"]
            view["metadata"]["trackingKey"] = txn["trackingKey"]
        return view

    def _event(self, txn: dict[str, Any], event_type: str) -> dict[str, Any]:
        """Webhook payload: exactly the fields in docs/reference/pey-api.md §7.1/§7.2.

        The payer CLABE is the docs' zeros.
        """
        event: dict[str, Any] = {
            "amount": _json_number(txn["amount"]),
            "apiKeyId": API_KEY_ID,
            "concept": txn["description"],
            "datePaid": txn["datePaid"],
            "metadata": {
                "clabe": "000000000000000000",
                "bankCode": 40012,
                "accountType": 40,
                "description": txn["description"],
                "trackingKey": txn["trackingKey"],
                "externalMetadata": dict(txn["externalMetadata"]),
            },
            "numRef": txn["numRef"],
            "transactionId": txn["id"],
            "type": event_type,
        }
        if event_type == "codi.qr.payment_received":
            event["codiQrId"] = txn["payableId"]
        return event

    def sign(self, webhook_id: str, body: bytes) -> dict[str, str]:
        now = datetime.now(tz=UTC)
        return {
            "webhook-id": webhook_id,
            "webhook-timestamp": str(int(now.timestamp())),
            "webhook-signature": self._webhook.sign(webhook_id, now, body),
            "content-type": "application/json",
            "x-pey-simulator": "true",
        }

    def _deliver(self, webhook_id: str, payload: dict[str, Any]) -> bool:
        """One attempt. False on a network error or a 5xx (worth a retry); a 4xx won't change on retry."""
        url = self.config.webhook_url
        if not url:
            _log("no webhook URL configured; event dropped", "sim.webhook_skipped", webhookId=webhook_id)
            return True
        body = json.dumps(payload, separators=(",", ":")).encode()
        try:
            status = httpx.post(url, content=body, headers=self.sign(webhook_id, body), timeout=5).status_code
        except httpx.HTTPError as exc:
            _log(
                "webhook delivery failed",
                "sim.webhook_failed",
                webhookId=webhook_id,
                error=type(exc).__name__,
            )
            return False
        _log(
            "webhook delivered", "sim.webhook_sent", webhookId=webhook_id, status=status, type=payload["type"]
        )
        return status < 500


Response = tuple[int, dict[str, Any], Callable[[], None] | None]  # status, JSON body, run after responding


def _error(err: ApiError) -> Response:
    return err.status, {"error": {"message": err.message, "type": err.type, "requestId": ulid()}}, None


def dispatch(sim: Simulator, method: str, target: str, authorization: str, raw: bytes) -> Response:
    """Route one request (local server and Lambda alike). `target` is the path plus any query string."""
    path, _, query = target.partition("?")
    if method == "GET" and path == "/healthz":
        return 200, {"ok": True, "simulator": True}, None
    routes = {"/codi/pn": sim.create_push, "/codi/qr": sim.create_qr}
    if (method == "POST" and path not in routes) or method not in {"GET", "POST"}:
        return _error(ApiError(404, "NOT_FOUND", "Route not found"))
    token, want = authorization[7:].strip(), sim.config.access_token
    if not (authorization.startswith("Bearer ") and token) or (
        want is not None and not hmac.compare_digest(token.encode(), want.encode())
    ):
        # Real Pey answers from an API Gateway authorizer here; the envelope is the simulator's own.
        return _error(ApiError(401, "UNAUTHORIZED", "Missing or malformed bearer token"))
    try:
        if method == "GET":
            if path == "/transaction/api-key":
                params = dict(p.partition("=")[::2] for p in query.split("&") if p)
                return 200, sim.list_transactions(params.get("nextToken")), None
            if path.startswith("/transaction/") and path.count("/") == 2:
                return 200, sim.get_transaction(path.removeprefix("/transaction/")), None
            raise ApiError(404, "NOT_FOUND", "Route not found")
        try:
            body = json.loads(raw, parse_float=Decimal)
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except ValueError:
            raise ApiError(400, "INVALID_REQUEST", "Body must be a JSON object") from None
        return routes[path](body)
    except ApiError as err:
        return _error(err)


def make_handler(sim: Simulator) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass  # the default access log isn't JSON; routes log their own events

        def _handle(self, raw: bytes) -> None:
            status, payload, after = dispatch(
                sim, self.command, self.path, self.headers.get("Authorization", ""), raw
            )
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Pey-Simulator", "true")
            self.end_headers()
            self.wfile.write(data)
            if after:
                after()

        def do_GET(self) -> None:
            self._handle(b"")

        def do_POST(self) -> None:
            self._handle(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    return Handler


def serve(config: Config, host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    """Build the server (port 0 picks a free port). Caller runs `serve_forever()`."""
    server = ThreadingHTTPServer((host, port), make_handler(Simulator(config)))
    server.daemon_threads = True
    return server
