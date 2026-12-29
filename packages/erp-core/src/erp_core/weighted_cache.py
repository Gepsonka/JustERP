"""A cache with a limit on what it holds together, not on how many entries it has.

What companies define themselves can be small or huge, so a number of entries
says nothing about the memory they take.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable

__all__ = ["WeightedCache"]


class WeightedCache[Key: Hashable, Value]:
    """The entries used last, up to a total weight. Threads can share it.

    An entry heavier than the whole cache is kept until the next one comes: it is
    in use right now, and without it every request would build it again.
    """

    def __init__(self, max_weight: int) -> None:
        self.max_weight = max_weight
        self._entries: OrderedDict[Key, tuple[Value, int]] = OrderedDict()
        self._weight = 0
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._entries)

    def keys(self) -> list[Key]:
        """The keys, those used longest ago first."""
        with self._lock:
            return list(self._entries)

    @property
    def weight(self) -> int:
        """What the entries weigh together."""
        return self._weight

    def get(self, key: Key) -> Value | None:
        """The entry, which counts as used now."""
        with self._lock:
            found = self._entries.get(key)
            if found is None:
                return None
            self._entries.move_to_end(key)
            return found[0]

    def put(self, key: Key, value: Value, weight: int) -> None:
        """Keep an entry and drop those used longest ago that no longer fit."""
        with self._lock:
            self._drop(key)
            self._entries[key] = (value, weight)
            self._weight += weight
            while self._weight > self.max_weight and len(self._entries) > 1:
                self._drop(next(iter(self._entries)))

    def drop_where(self, is_stale: Callable[[Key], bool]) -> int:
        """Drop the entries whose key is stale; how many there were."""
        with self._lock:
            stale = [key for key in self._entries if is_stale(key)]
            for key in stale:
                self._drop(key)
            return len(stale)

    def clear(self) -> int:
        """Drop every entry; how many there were."""
        return self.drop_where(lambda _key: True)

    def _drop(self, key: Key) -> None:
        _value, weight = self._entries.pop(key, (None, 0))
        self._weight -= weight
