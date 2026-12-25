"""One request serves every tenant whose schedule fires in the same minutes."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from erp_exchange_rates.feed import SHARED_SECONDS, RateFeed
from erp_exchange_rates.providers import PROVIDERS
from erp_exchange_rates.providers.base import ProviderError, RateQuery
from rates_helpers import Bank

QUERY = RateQuery("Mid", date(2026, 12, 10), date(2026, 12, 25))
ECB = PROVIDERS["ECB"]


async def test_an_answer_is_shared_for_a_while() -> None:
    bank, now = Bank(), [0.0]
    feed = RateFeed(make_sender=bank.sender, clock=lambda: now[0])

    await asyncio.gather(*(feed.rates(ECB, QUERY) for _ in range(5)))
    assert len(bank.requests) == 1

    now[0] = SHARED_SECONDS + 1
    await feed.rates(ECB, QUERY)
    assert len(bank.requests) == 2


async def test_a_failure_is_shared_but_a_person_asks_again() -> None:
    bank = Bank()
    bank.down = True
    feed = RateFeed(make_sender=bank.sender)
    for _ in range(3):
        with pytest.raises(ProviderError):
            await feed.rates(ECB, QUERY)
    assert len(bank.requests) == 1

    bank.down = False
    assert await feed.rates(ECB, QUERY, fresh=True)
    assert len(bank.requests) == 2
