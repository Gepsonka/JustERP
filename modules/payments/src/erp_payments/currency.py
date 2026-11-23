"""Pure payment currency helpers (issue #61).

Currency places, rounding and exchange-rate lookups come from the
``invoicing.invoices`` service, which already owns the master-data
feature gate. This module only normalizes document-level currency codes
and validates a stored rate; keeping it pure avoids a second copy of the
master-data SQL.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Final

from erp_core import errors

__all__ = ["DEFAULT_CURRENCY", "RATE_PLACES", "stored_rate", "valid_currency_code"]

DEFAULT_CURRENCY: Final = "USD"
RATE_PLACES: Final = 6
_CODE_LENGTH: Final = 3


def valid_currency_code(value: object) -> str | None:
    """Normalize an ISO-4217 code (uppercase, three letters) or ``None``."""
    text = str(value).strip().upper() if value is not None else ""
    if len(text) != _CODE_LENGTH or not text.isalpha() or not text.isascii():
        return None
    return text


def stored_rate(value: object, *, field: str = "exchange_rate") -> Decimal | None:
    """Validate a document exchange rate: positive, finite, at most six places."""
    if value is None:
        return None
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise errors.ValidationError(
            f"Invalid exchange rate {value!r}",
            field_errors=[{"field": field, "message": "must be a decimal number"}],
        ) from exc
    if not rate.is_finite() or rate <= 0:
        raise errors.ValidationError(
            f"Invalid exchange rate {rate}",
            field_errors=[{"field": field, "message": "must be greater than zero"}],
        )
    exponent = rate.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > RATE_PLACES:
        raise errors.ValidationError(
            f"Invalid exchange rate {rate}: at most {RATE_PLACES} decimals",
            field_errors=[{"field": field, "message": f"at most {RATE_PLACES} decimals"}],
        )
    return rate
