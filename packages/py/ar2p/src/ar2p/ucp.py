"""Platform-side UCP REST client (2026-08-25) for businesses that advertise `dev.ar2p.codi_push`.

Endpoints and headers come from `https://ucp.dev/2026-08-25/services/shopping/rest.openapi.json`; body fields
from the vendored schemas in `spec/vendor/ucp/2026-08-25/` (checkout, catalog search, fulfillment). Response
models keep only what the platform reads and allow extra fields, so a business adding fields never breaks us.
Sync httpx on purpose: callers are Lambda handlers doing a few calls per invocation.
"""

import uuid
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

UCP_VERSION = "2026-08-25"
CODI_PUSH = "dev.ar2p.codi_push"
AWAIT_BANK_APPROVAL = "dev.ar2p.codi_approval.await_bank_approval"
EXPIRED_CODE = "codi_request_expired"

_Open = ConfigDict(extra="allow", frozen=True)


class UcpError(Exception):
    """The business answered with an error status or a body we can't read. Carries no request body."""

    def __init__(self, message: str, *, status: int | None = None, codes: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.status = status
        self.codes = codes


class UcpOutcomeUnknown(UcpError):
    """A write timed out or the connection dropped: the business may or may not have applied it."""


# --- response models (subset of the schemas) ---------------------------------------------------------------


class Total(BaseModel):
    model_config = _Open
    type: str
    amount: StrictInt
    display_text: str | None = None


class Item(BaseModel):
    model_config = _Open
    id: str
    title: str = ""
    price: StrictInt = 0
    image_url: str | None = None


class LineItem(BaseModel):
    model_config = _Open
    id: str
    item: Item
    quantity: StrictInt
    totals: list[Total] = Field(default_factory=list)


class Message(BaseModel):
    model_config = _Open
    type: str
    code: str | None = None
    content: str | None = None
    severity: str | None = None


class ActionInstance(BaseModel):
    model_config = _Open
    id: str
    config: dict[str, Any] = Field(default_factory=dict)


class Order(BaseModel):
    model_config = _Open
    id: str
    permalink_url: str
    label: str | None = None


class HandlerInstance(BaseModel):
    model_config = _Open
    id: str
    version: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class UcpMeta(BaseModel):
    model_config = _Open
    version: str | None = None
    payment_handlers: dict[str, list[HandlerInstance]] = Field(default_factory=dict)


CheckoutStatus = Literal[
    "incomplete", "requires_escalation", "ready_for_complete", "complete_in_progress", "completed", "canceled"
]


class Checkout(BaseModel):
    model_config = _Open
    ucp: UcpMeta = Field(default_factory=UcpMeta)
    id: str
    status: CheckoutStatus
    currency: str
    line_items: list[LineItem]
    totals: list[Total]
    messages: list[Message] = Field(default_factory=list)
    actions: dict[str, list[ActionInstance]] = Field(default_factory=dict)
    order: Order | None = None
    expires_at: str | None = None
    continue_url: str | None = None

    def total(self) -> int:
        """The `total` entry; totals.json requires exactly one."""
        found = [t.amount for t in self.totals if t.type == "total"]
        if len(found) != 1:
            raise UcpError("checkout must have exactly one total")
        return found[0]

    def codi_handler(self) -> HandlerInstance | None:
        handlers = self.ucp.payment_handlers.get(CODI_PUSH) or []
        return handlers[0] if len(handlers) == 1 else None

    def await_action(self) -> ActionInstance | None:
        acts = self.actions.get(AWAIT_BANK_APPROVAL) or []
        return acts[0] if acts else None

    def error_codes(self) -> tuple[str, ...]:
        return tuple(m.code for m in self.messages if m.type == "error" and m.code)


class Price(BaseModel):
    model_config = _Open
    amount: StrictInt
    currency: str


class Media(BaseModel):
    model_config = _Open
    type: str
    url: str


class Availability(BaseModel):
    model_config = _Open
    available: bool | None = None
    status: str | None = None


class Description(BaseModel):
    model_config = _Open
    plain: str | None = None
    html: str | None = None
    markdown: str | None = None


class Variant(BaseModel):
    model_config = _Open
    id: str
    title: str
    price: Price
    description: Description | None = None
    availability: Availability | None = None
    media: list[Media] = Field(default_factory=list)


class Product(BaseModel):
    model_config = _Open
    id: str
    title: str
    description: Description | None = None
    media: list[Media] = Field(default_factory=list)
    variants: list[Variant]


class SearchResponse(BaseModel):
    model_config = _Open
    products: list[Product]


# --- client ----------------------------------------------------------------------------------------------


class UcpClient:
    """One business's UCP REST endpoint (`services["dev.ucp.shopping"][].endpoint` with `transport: rest`)."""

    def __init__(
        self,
        endpoint: str,
        *,
        agent_profile_url: str,
        timeout: float = 8.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._http = httpx.Client(
            base_url=self.endpoint,
            timeout=timeout,
            transport=transport,
            headers={"UCP-Agent": f'profile="{agent_profile_url}"', "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Request-Id": str(uuid.uuid4())}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        write = method != "GET"
        try:
            r = self._http.request(method, path, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            cls = UcpOutcomeUnknown if write else UcpError
            raise cls(f"{method} {path}: {type(e).__name__}") from None
        try:
            data = r.json()
        except ValueError:
            data = None
        if write and (r.status_code >= 500 or (r.status_code < 400 and not isinstance(data, dict))):
            # 5xx, or an accepted write we can't read: the business may have acted on it.
            raise UcpOutcomeUnknown(f"{method} {path}: HTTP {r.status_code}", status=r.status_code)
        if r.status_code >= 400 or not isinstance(data, dict):
            msgs = data.get("messages", []) if isinstance(data, dict) else []
            codes = tuple(str(m["code"]) for m in msgs if isinstance(m, dict) and m.get("code"))
            raise UcpError(f"{method} {path}: HTTP {r.status_code}", status=r.status_code, codes=codes)
        return data

    def _checkout(self, data: dict[str, Any], *, write: bool = False) -> Checkout:
        try:
            return Checkout.model_validate(data)
        except ValidationError as e:
            # After a write the business accepted, an unreadable answer is not a refusal.
            cls = UcpOutcomeUnknown if write else UcpError
            raise cls(f"unreadable checkout: {e.error_count()} errors") from None

    def search_catalog(self, query: str, limit: int) -> SearchResponse:
        data = self._call("POST", "/catalog/search", {"query": query, "pagination": {"limit": limit}})
        try:
            return SearchResponse.model_validate(data)
        except ValidationError as e:
            raise UcpError(f"unreadable search response: {e.error_count()} errors") from None

    def create_checkout(self, body: dict[str, Any], *, idempotency_key: str) -> Checkout:
        data = self._call("POST", "/checkout-sessions", body, idempotency_key=idempotency_key)
        return self._checkout(data, write=True)

    def get_checkout(self, checkout_id: str) -> Checkout:
        return self._checkout(self._call("GET", f"/checkout-sessions/{_seg(checkout_id)}"))

    def update_checkout(self, checkout_id: str, body: dict[str, Any], *, idempotency_key: str) -> Checkout:
        path = f"/checkout-sessions/{_seg(checkout_id)}"
        return self._checkout(self._call("PUT", path, body, idempotency_key=idempotency_key), write=True)

    def complete_checkout(self, checkout_id: str, body: dict[str, Any], *, idempotency_key: str) -> Checkout:
        """Retry-safe only with the SAME idempotency key; a new key is a new payment request."""
        path = f"/checkout-sessions/{_seg(checkout_id)}/complete"
        return self._checkout(self._call("POST", path, body, idempotency_key=idempotency_key), write=True)


def _seg(value: str) -> str:
    """A path segment we build from an id: refuse anything that could change the path."""
    if not value or any(c in value for c in "/?#%\\") or value in {".", ".."}:
        raise UcpError("invalid id")
    return value
