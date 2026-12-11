"""Typed Pey errors. They carry status, Pey's error `type` and `requestId`; never bodies or headers."""

import httpx


class PeyError(Exception):
    """A Pey API error (the `{"error": {message, type, requestId}}` envelope) or a client failure."""

    def __init__(self, status: int | None, type: str, message: str, request_id: str | None = None) -> None:
        self.status = status
        self.type = type
        self.message = message
        self.request_id = request_id
        super().__init__(f"Pey {status} {type}: {message} (requestId={request_id})")


class PeyRetryable(PeyError):
    """429, 5xx or a network failure on a read: safe to retry later with backoff."""


class PeyInvalidState(PeyError):
    """`INVALID_STATE`, e.g. "API key does not have CoDi enabled". Not retryable.

    See docs/reference/pey-api.md §9.
    """


class PeyOutcomeUnknown(PeyError):
    """A create may or may not have reached Pey and the lookup couldn't tell. Do NOT retry the create;
    reconcile by `chargeId` with `GET /transaction/api-key` first."""


class PeyGuardError(Exception):
    """A local safety guard refused the call before sending (live URL, amount cap, phones)."""


def error_from_response(resp: httpx.Response) -> PeyError:
    """Map an error response to a typed exception. Tolerates non-JSON and undocumented bodies."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        err = {}
    status = resp.status_code
    type_ = str(err.get("type") or "UNKNOWN")
    message = str(err.get("message") or resp.reason_phrase)
    request_id = err.get("requestId")
    request_id = str(request_id) if request_id is not None else None
    cls: type[PeyError]
    if status == 429 or status >= 500:
        cls = PeyRetryable
    elif type_ == "INVALID_STATE":
        cls = PeyInvalidState
    else:
        cls = PeyError
    return cls(status, type_, message, request_id)
