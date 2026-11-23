"""Payment currency helpers (issue #61).

``masterdata.currency`` and its rate history are an optional ``uses``
feature (``ARCHITECTURE.md`` §9.12). With it enabled payments round with
the currency's own places and resolve the posting-date quote; without it
they fall back to two-place half-up rounding and require the document's
own rate for a foreign currency. Nothing here imports ``erp_masterdata``;
the SQL stays behind the feature check.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_payments.money import DEFAULT_PLACES, DEFAULT_ROUNDING, ROUNDINGS, to_decimal

__all__ = [
    "DEFAULT_CURRENCY",
    "RATE_PLACES",
    "currency_info",
    "quote_rate",
    "stored_rate",
    "valid_currency_code",
]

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


async def currency_info(
    connection: asyncpg.Connection, *, tenant_id: UUID, features: Any, code: str
) -> tuple[int, str] | None:
    """One currency's ``(decimal_places, rounding)``, or ``None`` when unknown."""
    if features is None or not await features.available("masterdata.currency"):
        return None
    try:
        async with connection.transaction():
            row = await connection.fetchrow(
                "SELECT decimal_places, rounding FROM masterdata.currency"
                " WHERE tenant_id = $1 AND upper(code) = upper($2)"
                " AND active AND deleted_at IS NULL",
                tenant_id,
                code,
            )
    except asyncpg.UndefinedTableError:
        return None
    if row is None:
        return None
    try:
        places = int(row["decimal_places"])
        rounding = str(row["rounding"] or DEFAULT_ROUNDING)
    except (TypeError, ValueError):
        return (DEFAULT_PLACES, DEFAULT_ROUNDING)
    return (places, rounding if rounding in ROUNDINGS else DEFAULT_ROUNDING)


async def quote_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    from_code: str,
    to_code: str,
    on_date: date,
) -> Decimal | None:
    """Latest stored quote converting ``from_code`` to ``to_code``."""
    if from_code == to_code:
        return Decimal(1)
    if features is None or not await features.available("masterdata.currency"):
        return None
    try:
        async with connection.transaction():
            row = await connection.fetchrow(
                "SELECT r.rate, upper(f.code) = upper($2) AS direct"
                " FROM masterdata.currency_rate r"
                " JOIN masterdata.currency f"
                "   ON f.id = r.from_currency AND f.tenant_id = r.tenant_id"
                " JOIN masterdata.currency t"
                "   ON t.id = r.to_currency AND t.tenant_id = r.tenant_id"
                " WHERE r.tenant_id = $1 AND r.deleted_at IS NULL"
                " AND f.active AND t.active"
                " AND f.deleted_at IS NULL AND t.deleted_at IS NULL"
                " AND r.rate_date <= $4"
                " AND ((upper(f.code) = upper($2) AND upper(t.code) = upper($3))"
                "   OR (upper(f.code) = upper($3) AND upper(t.code) = upper($2)))"
                " ORDER BY (upper(f.code) = upper($2)) DESC, r.rate_date DESC,"
                " r.created_at DESC LIMIT 1",
                tenant_id,
                from_code,
                to_code,
                on_date,
            )
    except asyncpg.UndefinedTableError:
        return None
    if row is None:
        return None
    rate = to_decimal(row["rate"])
    if rate <= 0:
        return None
    if not bool(row["direct"]):
        rate = Decimal(1) / rate
    return rate.quantize(Decimal(1).scaleb(-RATE_PLACES), rounding="ROUND_HALF_UP")
