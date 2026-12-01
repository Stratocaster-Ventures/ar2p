"""Spending mandate engine (OPEN_PROTOCOL.md §3): pure evaluation, spend reservations, mandate codes."""

from ar2p.mandate.codes import NewCode, code_prefix, generate_code, normalize_code, verify_code
from ar2p.mandate.engine import (
    Decision,
    LedgerEntry,
    Limits,
    Mandate,
    Period,
    PurchaseRequest,
    Reason,
    SpendState,
    evaluate,
    period_keys,
)
from ar2p.mandate.spends import (
    DynamoSpendStore,
    InMemorySpendStore,
    SpendConflictError,
    SpendNotFoundError,
    SpendStateError,
    SpendStore,
)

__all__ = [
    "Decision",
    "DynamoSpendStore",
    "InMemorySpendStore",
    "LedgerEntry",
    "Limits",
    "Mandate",
    "NewCode",
    "Period",
    "PurchaseRequest",
    "Reason",
    "SpendConflictError",
    "SpendNotFoundError",
    "SpendState",
    "SpendStateError",
    "SpendStore",
    "code_prefix",
    "evaluate",
    "generate_code",
    "normalize_code",
    "period_keys",
    "verify_code",
]
