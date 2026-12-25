"""Asking a provider, once for everybody.

Every tenant's schedule fires in the same minute and wants the same days, so
an answer (or a failure) is shared inside the process for a few minutes. A
person who asks for a fetch gets a fresh request.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Final

from erp_exchange_rates.providers.base import DayRates, Provider, ProviderError, RateQuery, Send
from erp_exchange_rates.transport import sender

__all__ = ["SHARED_SECONDS", "RateFeed", "rate_feed"]

#: How long an answer is shared; well under the hour between two schedules.
SHARED_SECONDS: Final = 300.0

type _Key = tuple[str, RateQuery]
type _Answer = list[DayRates] | ProviderError


class RateFeed:
    """Published rates by provider and query."""

    def __init__(
        self,
        *,
        make_sender: Callable[[frozenset[str]], Send] = sender,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make_sender = make_sender
        self._clock = clock
        self._answers: dict[_Key, tuple[float, _Answer]] = {}
        self._locks: dict[_Key, asyncio.Lock] = {}

    async def rates(
        self, provider: Provider, query: RateQuery, *, fresh: bool = False
    ) -> list[DayRates]:
        """The published days of ``query``; raises :class:`ProviderError`."""
        key = (provider.code, query)
        self._forget_old()
        async with self._locks.setdefault(key, asyncio.Lock()):
            known = self._answers.get(key)
            if known is None or fresh:
                known = (self._clock(), await self._ask(provider, query))
                self._answers[key] = known
        answer = known[1]
        if isinstance(answer, ProviderError):
            raise ProviderError(answer.problem, answer.details)
        return answer

    async def _ask(self, provider: Provider, query: RateQuery) -> _Answer:
        try:
            return await asyncio.to_thread(provider.fetch, query, self._make_sender(provider.hosts))
        except ProviderError as exc:
            return exc

    def _forget_old(self) -> None:
        limit = self._clock() - SHARED_SECONDS
        self._answers = {key: known for key, known in self._answers.items() if known[0] > limit}
        self._locks = {
            key: lock for key, lock in self._locks.items() if lock.locked() or key in self._answers
        }


#: The worker process's feed.
rate_feed: Final = RateFeed()
