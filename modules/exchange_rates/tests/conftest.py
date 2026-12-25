"""Fixtures of the exchange rate tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio
from rates_helpers import Office, open_office


@pytest_asyncio.fixture
async def office() -> AsyncIterator[Office]:
    """A tenant with Master data and Exchange Rates enabled."""
    async with open_office() as opened:
        yield opened
