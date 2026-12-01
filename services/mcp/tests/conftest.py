import os
from collections.abc import Iterator

import pytest

from tests.mcp_world import World, build_world


def pytest_sessionstart(session: pytest.Session) -> None:
    if os.environ.get("PEY_API_KEY"):
        pytest.exit("PEY_API_KEY is set; unset it before running tests", returncode=2)


@pytest.fixture
def world() -> Iterator[World]:
    yield from build_world()
