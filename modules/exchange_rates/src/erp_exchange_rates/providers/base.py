"""What a rate provider is: the one interface a new bank or service implements.

A provider turns "rates of this type for these days" into quotes exactly as
published. It knows its addresses, its answer format and its publication
calendar, and nothing about tenants, companies or storage. It never opens a
connection itself: ``fetch`` gets a ``send`` function that already limits
hosts, time and size (:mod:`erp_exchange_rates.transport`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
from typing import Final, Protocol
from zoneinfo import ZoneInfo

__all__ = [
    "BANK_REFUSED",
    "BANK_UNREACHABLE",
    "MID",
    "UNEXPECTED_ANSWER",
    "DayRates",
    "Provider",
    "ProviderError",
    "Quote",
    "RateQuery",
    "Request",
    "Send",
]

#: Rate types a company can choose (``rate_type`` in the metadata).
MID: Final = "Mid"

#: ``ProviderError.problem`` values, all of them ``problem`` choices.
BANK_UNREACHABLE: Final = "Bank unreachable"
BANK_REFUSED: Final = "Bank refused"
UNEXPECTED_ANSWER: Final = "Unexpected answer"


class ProviderError(Exception):
    """The provider gave no usable rates; ``problem`` says why in one choice."""

    def __init__(self, problem: str, details: str) -> None:
        super().__init__(details)
        self.problem = problem
        self.details = details


@dataclass(frozen=True, slots=True)
class Quote:
    """One published rate: ``units`` of ``base`` cost ``value`` of ``counter``."""

    base: str
    units: int
    counter: str
    value: Decimal

    def __str__(self) -> str:
        return f"{self.units} {self.base} = {self.value} {self.counter}"


@dataclass(frozen=True, slots=True)
class DayRates:
    """Everything a provider published for one day, by currency code.

    Every quote has the provider's own currency (``pivot``) on one side; the
    key is the currency on the other side.
    """

    day: date
    pivot: str
    quotes: Mapping[str, Quote]


@dataclass(frozen=True, slots=True)
class RateQuery:
    """The rates wanted: one type, every publication day of a period."""

    rate_type: str
    first: date
    last: date


@dataclass(frozen=True, slots=True)
class Request:
    """One HTTPS request; a body makes it a POST."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes | None = None


#: Performs a request and returns the body of a 200 answer, or raises
#: :class:`ProviderError`.
type Send = Callable[[Request], bytes]


class Provider(Protocol):
    """A source of exchange rates."""

    @property
    def code(self) -> str:
        """The ``provider`` choice in the metadata."""
        ...

    @property
    def hosts(self) -> frozenset[str]:
        """The only hosts its requests may go to."""
        ...

    @property
    def rate_types(self) -> frozenset[str]:
        """The rate types it publishes."""
        ...

    @property
    def timezone(self) -> ZoneInfo:
        """Where :attr:`published_at` and the publication days are counted."""
        ...

    @property
    def published_at(self) -> time:
        """Local time by which the rates of a publication day are out."""
        ...

    def publishes_on(self, day: date) -> bool:
        """Whether rates are expected for ``day``."""
        ...

    def fetch(self, query: RateQuery, send: Send) -> list[DayRates]:
        """The published rates in the period; days without rates are left out."""
        ...
