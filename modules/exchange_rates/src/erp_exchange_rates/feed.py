"""Asking a provider, once for everybody.

Every tenant's schedule fires in the same minute and wants the same days, so
an answer (or a failure) is shared inside the process for a few minutes. A
person who asks for a fetch gets an answer from the last minute at most, so
asking again and again does not reach the bank again and again.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from erp_exchange_rates.providers.base import DayRates, Provider, ProviderError, RateQuery, Send
from erp_exchange_rates.transport import sender

__all__ = ["FRESH_SECONDS", "SHARED_SECONDS", "RateFeed", "rate_feed"]

#: How long an answer is shared; well under the hour between two schedules.
SHARED_SECONDS: Final = 300.0
#: How old an answer may be for a person who asks for a fetch now.
FRESH_SECONDS: Final = 60.0

type _Key = tuple[str, RateQuery]


@dataclass(slots=True)
class _Known:
    """The last good answer and the last failure, each with its time."""

    answer: tuple[float, list[DayRates]] | None = None
    failure: tuple[float, ProviderError] | None = None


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
        self._known: dict[_Key, _Known] = {}
        self._locks: dict[_Key, asyncio.Lock] = {}

    async def rates(
        self, provider: Provider, query: RateQuery, *, fresh: bool = False
    ) -> list[DayRates]:
        """The published days of ``query``; raises :class:`ProviderError`.

        A failure never hides a good answer that is still young enough.
        """
        key = (provider.code, query)
        self._forget_old()
        async with self._locks.setdefault(key, asyncio.Lock()):
            known = self._known.setdefault(key, _Known())
            oldest = self._clock() - (FRESH_SECONDS if fresh else SHARED_SECONDS)
            if known.answer is not None and known.answer[0] >= oldest:
                return known.answer[1]
            if known.failure is None or known.failure[0] < oldest:
                try:
                    days = await asyncio.to_thread(
                        provider.fetch, query, self._make_sender(provider.hosts)
                    )
                except ProviderError as exc:
                    known.failure = (self._clock(), exc)
                else:
                    known.answer, known.failure = (self._clock(), days), None
                    return days
            failure = known.failure[1]
            raise ProviderError(failure.problem, failure.details)

    def _forget_old(self) -> None:
        limit = self._clock() - SHARED_SECONDS

        def young(known: _Known) -> bool:
            times = [item[0] for item in (known.answer, known.failure) if item is not None]
            return any(moment >= limit for moment in times)

        self._known = {
            key: known
            for key, known in self._known.items()
            if young(known) or (key in self._locks and self._locks[key].locked())
        }
        self._locks = {
            key: lock for key, lock in self._locks.items() if lock.locked() or key in self._known
        }


#: The worker process's feed.
rate_feed: Final = RateFeed()
