"""Spending mandate engine (docs/features/protocol.md §3).

Pure evaluation, spend reservations, mandate codes.
"""

from ar2p.mandate.authorization import (
    AuthorizationError,
    phone_binding,
    sign_purchase_authorization,
    verify_purchase_authorization,
)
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
    "AuthorizationError",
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
    "phone_binding",
    "sign_purchase_authorization",
    "verify_code",
    "verify_purchase_authorization",
]
