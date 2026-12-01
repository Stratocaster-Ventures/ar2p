import os
import random
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr

from ar2p.pey import PeyClient

FAKE_BASE = "https://pey.test"
FAKE_KEY = "test-key-not-real"
PHONE = "0000000000"


def pytest_sessionstart(session: pytest.Session) -> None:
    # Tests must never be able to reach real money, even by accident.
    if os.environ.get("PEY_API_KEY"):
        pytest.exit("PEY_API_KEY is set; unset it before running tests", returncode=2)


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def make_client(sleeps: list[float]) -> Iterator[Callable[..., PeyClient]]:
    clients: list[PeyClient] = []

    def make(**overrides: Any) -> PeyClient:
        kwargs: dict[str, Any] = {
            "base_url": FAKE_BASE,
            "max_live_amount": Decimal("1000000"),
            "allowed_phones": {PHONE},
            "sleep": sleeps.append,
            "clock": lambda: 1_790_000_000.0,
            "rng": random.Random(0),  # noqa: S311 deterministic jitter for tests
        }
        kwargs.update(overrides)
        c = PeyClient(SecretStr(FAKE_KEY), **kwargs)
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.close()
