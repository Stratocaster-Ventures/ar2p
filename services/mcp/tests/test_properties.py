"""Properties: no tool input can change who pays or push past a cap ("the mandate decides, not the model")."""

import asyncio
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ar2p.mandate import SpendState
from tests.mcp_world import PHONE, build_world

PER_PURCHASE, PER_DAY = 100000, 150000  # spec/mandate/examples/mandate.json

hostile_key = st.sampled_from(["phone", "phone_number", "amount", "payer", "total", "to", "credential"])
hostile_val = st.one_of(st.just("0000000009"), st.integers(0, 10**9), st.text(max_size=20))
extras = st.dictionaries(hostile_key, hostile_val, max_size=3)
prices = st.lists(st.integers(1, 200000), min_size=1, max_size=4)


async def _scenario(price_list: list[int], extra: dict[str, Any]) -> None:
    for w in build_world():
        for price in price_list:
            w.merchant.prices["var_taza"] = price
            cid = await w.cart()
            r = await w.call("pay_with_codi", {"checkout_id": cid, "mandate_code": w.code, **extra})
            if extra:
                assert r.is_error
        if extra:
            assert w.pusher.pushes == [] and w.merchant.complete_calls == 0
            return
        # Every push went to the mandate's phone, for exactly a merchant total, within per-purchase.
        for p in w.pusher.pushes:
            assert p["phone"] == PHONE
            assert p["amount"] in price_list and p["amount"] <= PER_PURCHASE
        live = sum(
            e.amount for e in w.deps.spends.entries(w.mandate_id) if e.state is not SpendState.RELEASED
        )
        assert live == sum(p["amount"] for p in w.pusher.pushes) <= PER_DAY


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(price_list=prices, extra=extras)
def test_tool_input_never_changes_payer_or_exceeds_caps(price_list: list[int], extra: dict[str, Any]) -> None:
    asyncio.run(_scenario(price_list, extra))
