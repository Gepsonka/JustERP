"""The rate providers this module ships.

A new provider is a class with the shape of
:class:`~erp_exchange_rates.providers.base.Provider`, an entry here and its
code among the ``provider`` choices of the metadata.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from erp_exchange_rates.providers.base import Provider
from erp_exchange_rates.providers.ecb import EuropeanCentralBank
from erp_exchange_rates.providers.mnb import HungarianNationalBank

__all__ = ["PROVIDERS", "default_provider"]

_ALL: Final[tuple[Provider, ...]] = (EuropeanCentralBank(), HungarianNationalBank())

#: Every provider by its code.
PROVIDERS: Final[Mapping[str, Provider]] = {provider.code: provider for provider in _ALL}

#: The bank whose rates a company in this base currency normally books with.
_BY_CURRENCY: Final[Mapping[str, str]] = {"HUF": "MNB"}


def default_provider(base_currency: str | None) -> str:
    """The provider a new company starts with (it still has to be turned on)."""
    return _BY_CURRENCY.get(base_currency or "", "ECB")
