"""Master data errors: one hierarchy for every masterdata failure.

Other modules catch :class:`MasterdataError` when they degrade without
master data, and the specific subclasses when they explain a failure to
the user (``ARCHITECTURE.md`` §20, issue #45).
"""

from __future__ import annotations

__all__ = [
    "MasterdataError",
    "MissingConversionError",
    "MissingRateError",
    "UnknownCurrencyError",
    "UnknownUomError",
    "UomCategoryError",
]


class MasterdataError(Exception):
    """Base class for all masterdata service failures."""


class MissingRateError(MasterdataError):
    """No exchange-rate quote covers the requested pair and date."""


class UnknownCurrencyError(MasterdataError):
    """A currency id names no active currency of the tenant."""


class MissingConversionError(MasterdataError):
    """No conversion path connects the two units."""


class UnknownUomError(MasterdataError):
    """A unit id names no active unit of the tenant."""


class UomCategoryError(MasterdataError):
    """The two units live in different categories and never convert."""
