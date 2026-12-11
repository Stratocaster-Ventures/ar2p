"""Hand-written response models (spike S1, docs/spikes/S01-pey-models.md).

Every field name exists in `spec/pey-openapi.json` (a contract test enforces it). Unknown fields are ignored.
Amounts are `Decimal`, parsed from the raw JSON text so no float ever appears.
"""

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class _PeyModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class PushCreated(_PeyModel):
    """`POST /codi/pn` 200. `codiId` is None when we recovered the push by lookup after a timeout."""

    transactionId: str
    codiId: str | None = None


class QrCreated(_PeyModel):
    """`POST /codi/qr` 201. `id` is the Banxico IDC."""

    id: str
    qrString: str
    qrImage: str | None = None


class AmountBreakdown(_PeyModel):
    base: Decimal | None = None
    tip: Decimal | None = None
    fee: Decimal | None = None


class Transaction(_PeyModel):
    """`GET /transaction/{id}` and the items of both transaction lists. There is no EXPIRED/FAILED status."""

    id: str
    status: Literal["PENDING", "PAID"]
    amount: Decimal | None = None
    amountBreakdown: AmountBreakdown | None = None
    currency: str | None = None
    paymentMethod: str | None = None  # CARD | CODI; kept open so a new method doesn't break polling
    payableType: str | None = None  # PAYMENT_LINK | API_CODI_QR | API_CODI_PN
    payableId: str | None = None
    description: str | None = None
    applicationFee: Decimal | None = None
    dateCreated: int | None = None
    datePaid: int | None = None
    metadata: dict[str, Any] | None = None

    @property
    def charge_id(self) -> str | None:
        """Our `chargeId`, which Pey echoes back under `metadata.externalMetadata`.

        See docs/reference/pey-api.md §4, §7.1.
        """
        external = (self.metadata or {}).get("externalMetadata")
        value = external.get("chargeId") if isinstance(external, dict) else None
        return value if isinstance(value, str) else None


class TransactionPage(_PeyModel):
    """`GET /transaction/api-key` (80/page) and `GET /transaction/codi/qr/{id}` (20/page), newest first."""

    items: list[Transaction] = []
    nextToken: str | None = None
