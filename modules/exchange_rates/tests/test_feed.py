"""One request serves every tenant whose schedule fires in the same minutes."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from erp_exchange_rates.feed import FRESH_SECONDS, SHARED_SECONDS, RateFeed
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


async def test_a_failure_is_shared_too() -> None:
    bank, now = Bank(), [0.0]
    bank.down = True
    feed = RateFeed(make_sender=bank.sender, clock=lambda: now[0])
    for _ in range(3):
        with pytest.raises(ProviderError):
            await feed.rates(ECB, QUERY)
    assert len(bank.requests) == 1


async def test_asking_again_and_again_reaches_the_bank_once_a_minute() -> None:
    bank, now = Bank(), [0.0]
    feed = RateFeed(make_sender=bank.sender, clock=lambda: now[0])
    for _ in range(5):
        await feed.rates(ECB, QUERY, fresh=True)
    assert len(bank.requests) == 1

    now[0] = FRESH_SECONDS + 1
    await feed.rates(ECB, QUERY, fresh=True)
    assert len(bank.requests) == 2


async def test_a_failure_does_not_replace_a_good_answer() -> None:
    bank, now = Bank(), [0.0]
    feed = RateFeed(make_sender=bank.sender, clock=lambda: now[0])
    await feed.rates(ECB, QUERY)

    bank.down, now[0] = True, FRESH_SECONDS + 1
    for _ in range(2):  # the one who asked sees it, once a minute
        with pytest.raises(ProviderError):
            await feed.rates(ECB, QUERY, fresh=True)
    assert len(bank.requests) == 2
    assert await feed.rates(ECB, QUERY)  # the others keep the answer
