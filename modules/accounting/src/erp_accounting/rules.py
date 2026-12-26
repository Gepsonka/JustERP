"""Shared posting rules for every general-ledger write path (issue #59).

`posting.validate_journal_lines` (Journal Entry submit) and
`service.post_gl_voucher` (the invoice/payment contract, issues #60/#61)
enforce exactly the same per-line rules through this module — one
validator, one closed-period helper — so the copies can never diverge
again. The module's write hooks (:mod:`erp_accounting.guards`) hold the
same rules for every write.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.services import get_service_registry
from erp_core.store import EntityStore

__all__ = [
    "BASE_PLACES",
    "DEFAULT_PLACES",
    "MAX_AMOUNT",
    "MAX_VOUCHER_LINES",
    "POSTING_DB_ERRORS",
    "check_line_amounts",
    "check_magnitude",
    "check_open_period",
    "check_postable_account",
    "check_scale",
    "coerce_decimal",
    "currency_places",
    "map_db_error",
    "require_finite",
    "txn_places",
]

#: Most legs one voucher may carry (issue #59 review): a bound on the
#: size of one posting batch (statement, guards and balance cache). A
#: thousand balanced legs post in a fraction of a second; anything
#: larger is refused with a clear error instead of a slow posting.
MAX_VOUCHER_LINES: Final = 1000

#: Outer sane bound on every amount (numeric(20,4)-style, issue #59
#: review): below 1e16 in absolute value, mirrored by CHECK constraints
#: so the database holds the bound whatever code posts the rows.
MAX_AMOUNT: Final = Decimal(10000000000000000)

#: Decimal places assumed when no currency resolves one (issue #59
#: review): the transaction currency's own places win whenever
#: masterdata names them, otherwise two.
DEFAULT_PLACES: Final = 2

#: Feature and service that own currencies (masterdata; ``uses`` with ``skip``).
CURRENCY_SERVICE: Final = "masterdata.currency"

#: The ledger's base scale (issue #59 review): debit/credit legs are
#: base-currency amounts and always carry at most two decimals. There
#: is no base-currency concept anywhere in the platform, so the fixed
#: scale is documented, not derived. The database holds the outer bound
#: (at most 4); the submit path holds this one.
BASE_PLACES: Final = 2


def coerce_decimal(value: Any, *, where: str, field: str, voucher: str) -> Decimal:
    """Coerce a voucher amount to Decimal: numeric and finite, or a 400."""
    if isinstance(value, bool):
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} must be numeric",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_not_numeric",
                    "message": "must be numeric",
                }
            ],
            code="accounting.error.amount_not_numeric",
        )
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} must be numeric",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_not_numeric",
                    "message": "must be numeric",
                }
            ],
            code="accounting.error.amount_not_numeric",
        ) from exc
    if not result.is_finite():
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} must be finite",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_not_finite",
                    "message": "must be finite",
                }
            ],
            code="accounting.error.amount_not_finite",
        )
    return result


def require_finite(value: Any, *, where: str, field: str, voucher: str) -> Decimal:
    """Refuse NaN, infinities and non-decimals on service-built legs."""
    if isinstance(value, bool) or not isinstance(value, Decimal) or not value.is_finite():
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} must be a finite decimal",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_not_finite",
                    "message": "must be finite",
                }
            ],
            code="accounting.error.amount_not_finite",
        )
    return value


def check_scale(value: Decimal, places: int, *, where: str, field: str, voucher: str) -> None:
    """Refuse an amount with more decimals than its currency carries."""
    exp = value.as_tuple().exponent
    if not isinstance(exp, int) or -exp > places:
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} carries more than {places} decimal places",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_scale",
                    "message": f"at most {places} decimal places",
                }
            ],
            code="accounting.error.amount_scale",
            params={"places": places},
        )


def check_magnitude(value: Decimal, *, where: str, field: str, voucher: str) -> None:
    """Refuse an amount outside the sane ledger range (below 1e16)."""
    if abs(value) >= MAX_AMOUNT:
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.{field} is too large",
            field_errors=[
                {
                    "field": f"{where}.{field}",
                    "code": "accounting.error.amount_too_large",
                    "message": "amount is too large",
                }
            ],
            code="accounting.error.amount_too_large",
        )


async def currency_places(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    codes: Iterable[str],
    services: Any = None,
) -> dict[str, int] | None:
    """Decimal places of the active currencies among ``codes``, in one service call.

    Asks the ``masterdata.currency`` service (``services``: the caller's
    registry, else the process registry). ``None`` when no provider is
    registered: codes stay plain ISO text and currency checks skip
    (§9.12). Unknown or inactive codes are absent from the result.
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(CURRENCY_SERVICE)
    if service is None:
        return None
    wanted = sorted({str(code).strip().upper() for code in codes if code})
    if not wanted:
        return {}
    found = await service.active_currencies(connection, tenant_id=tenant_id, codes=wanted)
    return {str(code): int(rule.decimal_places) for code, rule in found.items()}


def txn_places(
    *,
    txn_currency: str | None,
    validate_currency: bool,
    known: Mapping[str, int] | None,
) -> int:
    """Decimal places a transaction amount must fit.

    The transaction currency's own places win when masterdata resolved
    them (``known``, from :func:`currency_places`), else two. Base legs
    never consult this: they validate against the fixed :data:`BASE_PLACES`.
    """
    if validate_currency and txn_currency and known is not None:
        places = known.get(txn_currency.upper())
        if places is not None:
            return places
    return DEFAULT_PLACES


async def check_postable_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    where: str,
    voucher: str,
    is_reversal: bool = False,
) -> str | None:
    """Refuse unknown accounts (and, for originals, groups and disabled ones).

    Returns the account's ISO currency (or ``None``). Reversals skip the
    group/disabled checks: posted history must stay reversible, subject
    to the closed-period rule. A missing, deleted or foreign account
    fails one way, so existence in another tenant never leaks.
    """
    store = await EntityStore.for_entity(connection, "accounting.Account", tenant_id=tenant_id)
    account = await store.find_by_id(account_id)
    if account is None:
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.account is unknown",
            field_errors=[
                {
                    "field": f"{where}.account",
                    "code": "accounting.error.account_unknown",
                    "message": "account is unknown or deleted",
                }
            ],
            code="accounting.error.account_unknown",
        )
    if not is_reversal:
        if bool(account["is_group"]):
            raise errors.ValidationError(
                f"Invalid {voucher}: {where}.account is a group",
                field_errors=[
                    {
                        "field": f"{where}.account",
                        "code": "accounting.error.account_group",
                        "message": "groups hold no postings",
                    }
                ],
                code="accounting.error.account_group",
            )
        if bool(account["disabled"]):
            raise errors.ValidationError(
                f"Invalid {voucher}: {where}.account is disabled",
                field_errors=[
                    {
                        "field": f"{where}.account",
                        "code": "accounting.error.account_disabled",
                        "message": "account is disabled",
                    }
                ],
                code="accounting.error.account_disabled",
            )
    currency = account["currency"]
    return str(currency).strip().upper() if currency else None


def check_line_amounts(
    *,
    debit: Decimal,
    credit: Decimal,
    txn_currency: str | None,
    txn_amount: Decimal | None,
    rate: Decimal | None,
    account_currency: str | None,
    places: int,
    where: str,
    voucher: str,
) -> None:
    """One-sidedness, scale, magnitude, currency match and conversion.

    ``places`` is the transaction amount's scale (see :func:`txn_places`);
    base legs always validate against :data:`BASE_PLACES`. Pure: every
    database read it needs (account, currency places) already happened
    in the caller.
    """
    if debit < 0 or credit < 0:
        raise errors.ValidationError(
            f"Invalid {voucher}: {where} amounts must be non-negative",
            field_errors=[
                {
                    "field": where,
                    "code": "accounting.error.amount_negative",
                    "message": "amounts must be non-negative",
                }
            ],
            code="accounting.error.amount_negative",
        )
    if not ((debit > 0 and credit == 0) or (credit > 0 and debit == 0)):
        raise errors.ValidationError(
            f"Invalid {voucher}: {where} needs exactly one side non-zero",
            field_errors=[
                {
                    "field": where,
                    "code": "accounting.error.one_sided_line",
                    "message": "exactly one of debit/credit must be non-zero",
                }
            ],
            code="accounting.error.one_sided_line",
        )
    check_scale(debit, BASE_PLACES, where=where, field="debit", voucher=voucher)
    check_scale(credit, BASE_PLACES, where=where, field="credit", voucher=voucher)
    check_magnitude(debit, where=where, field="debit", voucher=voucher)
    check_magnitude(credit, where=where, field="credit", voucher=voucher)
    if (
        txn_currency is not None
        and account_currency is not None
        and txn_currency != account_currency
    ):
        raise errors.ValidationError(
            f"Invalid {voucher}: {where}.transaction_currency {txn_currency!r}"
            f" does not match the account currency {account_currency!r}",
            field_errors=[
                {
                    "field": f"{where}.transaction_currency",
                    "code": "accounting.error.currency_mismatch",
                    "message": "must match the account currency",
                }
            ],
            code="accounting.error.currency_mismatch",
        )
    if txn_amount is not None:
        check_scale(txn_amount, places, where=where, field="transaction_amount", voucher=voucher)
        check_magnitude(txn_amount, where=where, field="transaction_amount", voucher=voucher)
    if rate is not None:
        check_scale(rate, 6, where=where, field="exchange_rate", voucher=voucher)
        check_magnitude(rate, where=where, field="exchange_rate", voucher=voucher)
    if txn_currency is not None and txn_amount is not None and rate is not None:
        expected = (txn_amount * rate).quantize(
            Decimal(1).scaleb(-BASE_PLACES), rounding="ROUND_HALF_UP"
        )
        base = debit if debit > 0 else credit
        if round(abs(base - expected), BASE_PLACES) != 0:
            raise errors.ValidationError(
                f"Invalid {voucher}: {where} converts to {expected}"
                f" at the posting rate, not {base}",
                field_errors=[
                    {"field": where, "message": "transaction legs must convert to the base leg"}
                ],
            )


async def check_open_period(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    posting_date: date,
    voucher: str,
    field: str = "posting_date",
    is_closing: bool = False,
) -> None:
    """Refuse a posting date in a closed period or closed fiscal year.

    One helper for the Journal Entry submit path, the cancel path and
    the posting service: the database guard holds the same rule for
    direct writes. Closing journals skip it (they post into their
    closed year by design, exempted narrowly in the database too).
    """
    if is_closing:
        return
    day = posting_date.isoformat()
    period_store = await EntityStore.for_entity(
        connection, "accounting.FiscalPeriod", tenant_id=tenant_id
    )
    shut = await period_store.find_one(
        {
            "and": [
                {"field": "is_closed", "op": "=", "value": True},
                {"field": "start_date", "op": "<=", "value": day},
                {"field": "end_date", "op": ">=", "value": day},
            ]
        }
    )
    if shut is None:
        year_store = await EntityStore.for_entity(
            connection, "accounting.FiscalYear", tenant_id=tenant_id
        )
        shut = await year_store.find_one(
            {
                "and": [
                    {"field": "is_closed", "op": "=", "value": True},
                    {"field": "start_date", "op": "<=", "value": day},
                    {"field": "end_date", "op": ">=", "value": day},
                ]
            }
        )
    if shut is not None:
        raise errors.ValidationError(
            f"Invalid {voucher}: posting date {posting_date} falls in a closed period",
            field_errors=[
                {
                    "field": field,
                    "code": "accounting.error.closed_period",
                    "message": "falls in a closed period",
                }
            ],
            code="accounting.error.closed_period",
            params={"date": posting_date.isoformat()},
        )


#: What the database refuses a ledger insert with; :func:`map_db_error` words it.
POSTING_DB_ERRORS: Final = (
    asyncpg.RaiseError,
    asyncpg.CheckViolationError,
    asyncpg.ForeignKeyViolationError,
)


def map_db_error(exc: BaseException, *, voucher: str) -> errors.ValidationError:
    """Map a module guard failure to a 400 (issue #59 review).

    The submit/cancel pipeline does not translate database errors from
    hook writes, so a guard refusal (closed period, unbalanced voucher)
    would surface as a raw 500. Every ``P0001`` the accounting guards
    raise carries a readable message, amount CHECKs name their
    constraint, and a missing link is said in words.
    """
    message = str(exc).split("\n")[0]
    if isinstance(exc, asyncpg.CheckViolationError):
        constraint = getattr(exc, "constraint_name", None) or "amount check"
        message = f"Invalid {voucher}: a ledger amount failed the {constraint} check"
    elif isinstance(exc, asyncpg.ForeignKeyViolationError):
        # Deleted between the posting checks and the insert.
        message = f"Invalid {voucher}: a linked account or fiscal year no longer exists"
    return errors.ValidationError(
        message,
        field_errors=[{"field": "lines", "message": message}],
    )
