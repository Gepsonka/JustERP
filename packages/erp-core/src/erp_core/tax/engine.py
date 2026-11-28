"""Tax engine entry points: resolve, calculate, validate (issue #63).

The kernel owns one seam and one fallback:

- providers register under ``tax.provider.<code>`` in the service registry
  and declare a matching ``tax.provider.<code>`` feature;
- :func:`calculate` is the pure ``calculate(context, lines)`` call: it runs
  one provider and refuses an inconsistent breakdown before a document can
  store or post it;
- :func:`calculate_for_tenant` reads the tenant's active provider from the
  kernel ``core.TaxSettings`` singleton, checks the provider feature and
  then calls :func:`calculate`. The built-in ``simple`` provider is used
  when no provider is configured.

No function writes. A provider may read its own rate/settings rows through
``context.connection``; that is the only I/O allowed and it is why the
provider's ``calculate`` may be async.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core import errors
from erp_core.countries import country_pack_for_tenant
from erp_core.services import ServiceRegistry
from erp_core.tax.breakdown import build_breakdown, total_key
from erp_core.tax.simple import SIMPLE_PROVIDER_CODE, SimpleTaxProvider
from erp_core.tax.types import (
    TaxAccountProvider,
    TaxAccounts,
    TaxBreakdown,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxProvider,
    TaxTotal,
)

__all__ = [
    "PROVIDER_FEATURE_PREFIX",
    "PROVIDER_SERVICE_PREFIX",
    "TAX_SETTINGS_ENTITY",
    "TaxCalculationError",
    "calculate",
    "calculate_for_tenant",
    "configured_provider_code",
    "provider_feature",
    "provider_service_name",
    "resolve_accounts",
    "resolve_provider",
]

#: Service name prefix: a country pack provides ``tax.provider.<code>``.
PROVIDER_SERVICE_PREFIX: Final = "tax.provider."

#: Feature id prefix mirroring the service name (tenant gating, §9.12).
PROVIDER_FEATURE_PREFIX: Final = "tax.provider."

#: Kernel singleton holding the active provider code for one tenant.
TAX_SETTINGS_ENTITY: Final = "core.TaxSettings"

logger = logging.getLogger(__name__)


class TaxCalculationError(errors.ValidationError):
    """A refused tax calculation (provider missing, failed or inconsistent)."""

    def __init__(self, message: str, *, field: str = "tax") -> None:
        super().__init__(message, field_errors=[{"field": field, "message": message}])


def provider_service_name(code: str) -> str:
    """Stable service name for one provider code."""
    return f"{PROVIDER_SERVICE_PREFIX}{code.strip().lower()}"


def provider_feature(code: str) -> str:
    """Feature id a provider code must declare (tenant gating)."""
    return f"{PROVIDER_FEATURE_PREFIX}{code.strip().lower()}"


def _normalize_code(code: str | None) -> str:
    return (code or "").strip().lower() or SIMPLE_PROVIDER_CODE


def resolve_provider(services: ServiceRegistry | None, code: str | None) -> TaxProvider:
    """Resolve the provider for ``code`` (or the built-in simple one).

    An unknown code is an error, never a silent fallback: a tenant that
    selected a country pack which is not in the build must notice.
    """
    normalized = _normalize_code(code)
    if normalized == SIMPLE_PROVIDER_CODE:
        return SimpleTaxProvider()
    service = services.optional(provider_service_name(normalized)) if services is not None else None
    if service is None:
        raise TaxCalculationError(
            f"Tax provider {normalized!r} is not available in this deployment",
            field="provider",
        )
    if not isinstance(service, TaxProvider):
        raise TaxCalculationError(
            f"Tax provider {normalized!r} does not implement the tax protocol",
            field="provider",
        )
    return service


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def configured_provider_code(
    connection: Any,
    *,
    tenant_id: UUID,
    services: ServiceRegistry | None = None,
    features: Any = None,
) -> str:
    """The tenant's selected provider code, or a country-pack suggestion.

    Reads the kernel ``core.TaxSettings`` singleton. When no row exists
    (the tenant never chose), an enabled country pack's
    ``default_tax_provider`` is the suggestion; an explicit row always
    wins. A database without the table (a scratch database or an older
    kernel) reads as the fallback rather than failing.
    """
    query = "SELECT provider FROM core.tax_settings WHERE tenant_id = $1 AND deleted_at IS NULL"
    try:
        if hasattr(connection, "transaction"):
            async with connection.transaction():
                row = await connection.fetchrow(query, tenant_id)
        else:
            row = await connection.fetchrow(query, tenant_id)
    except asyncpg.UndefinedTableError:
        return SIMPLE_PROVIDER_CODE
    if row is None or not str(row["provider"] or "").strip():
        if services is not None:
            pack = await country_pack_for_tenant(
                connection, tenant_id=tenant_id, services=services, features=features
            )
            suggested = pack.defaults.default_tax_provider if pack is not None else None
            if suggested and (
                features is None or await features.available(provider_feature(suggested))
            ):
                return _normalize_code(suggested)
        return SIMPLE_PROVIDER_CODE
    return _normalize_code(row["provider"])


def _decimal(value: object, *, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise TaxCalculationError(f"Tax breakdown has an invalid {field}", field=field) from exc
    if not result.is_finite():
        raise TaxCalculationError(f"Tax breakdown has a non-finite {field}", field=field)
    return result


def _has_scale(value: Decimal, places: int) -> bool:
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and exponent == -places


def _validate_line(
    result: object, *, source: TaxLineInput, index: int, context: TaxContext
) -> TaxLineResult:
    """Validate one provider line against its input and the currency rule."""
    if not isinstance(result, TaxLineResult):
        raise TaxCalculationError("Tax breakdown has an invalid line", field="lines")
    if result.line_index != index:
        raise TaxCalculationError(
            f"Tax breakdown has an invalid line index {result.line_index!r}", field="lines"
        )
    if not result.tax_code.strip() or not result.tax_category.strip():
        raise TaxCalculationError(
            f"Tax breakdown line {index} has no tax code or category", field="lines"
        )
    if result.account_role not in ("output", "input"):
        raise TaxCalculationError(
            f"Tax breakdown line {index} has an invalid account role", field="lines"
        )
    rate = _decimal(result.rate, field=f"lines[{index}].rate")
    base = _decimal(result.taxable_base, field=f"lines[{index}].taxable_base")
    tax = _decimal(result.tax_amount, field=f"lines[{index}].tax_amount")
    if not Decimal(0) <= rate <= Decimal(100):
        raise TaxCalculationError(
            f"Tax breakdown line {index} has a rate outside 0-100",
            field=f"lines[{index}].rate",
        )
    if base != source.net_amount:
        raise TaxCalculationError(
            f"Tax breakdown line {index} does not match its net amount",
            field=f"lines[{index}].taxable_base",
        )
    if not _has_scale(base, context.places) or not _has_scale(tax, context.places):
        raise TaxCalculationError(
            f"Tax breakdown line {index} does not use {context.places} decimal place(s)",
            field=f"lines[{index}].tax_amount",
        )
    expected_tax = context.quantize(base * rate / Decimal(100))
    if tax != expected_tax:
        raise TaxCalculationError(
            f"Tax breakdown line {index} has an inconsistent tax amount",
            field=f"lines[{index}].tax_amount",
        )
    if result.reverse_charge and result.charged:
        raise TaxCalculationError(
            f"Tax breakdown line {index} is reverse charge but enters the total",
            field=f"lines[{index}].reverse_charge",
        )
    return result


def _validate_lines(
    breakdown: TaxBreakdown, *, lines: Sequence[TaxLineInput], context: TaxContext
) -> tuple[TaxLineResult, ...]:
    """Validate count, indices and every line; return them in input order."""
    if len(breakdown.lines) != len(lines):
        raise TaxCalculationError(
            f"Tax provider {breakdown.provider!r} returned {len(breakdown.lines)} line(s)"
            f" for {len(lines)} input line(s)",
            field="lines",
        )
    by_index: dict[int, TaxLineResult] = {}
    for result in breakdown.lines:
        if not isinstance(result, TaxLineResult):
            raise TaxCalculationError("Tax breakdown has an invalid line", field="lines")
        index = result.line_index
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(lines):
            raise TaxCalculationError(
                f"Tax breakdown has an invalid line index {index!r}", field="lines"
            )
        if index in by_index:
            raise TaxCalculationError(f"Tax breakdown repeats line index {index}", field="lines")
        by_index[index] = _validate_line(result, source=lines[index], index=index, context=context)
    # count + range + duplicate checks above make a missing index impossible;
    # keep the explicit lookup so a future validator change cannot hide one.
    return tuple(by_index[index] for index in range(len(lines)))


def _validate_totals(
    breakdown: TaxBreakdown, *, expected: TaxBreakdown, context: TaxContext
) -> None:
    """Prove the provider's totals are exactly the grouping of its lines."""
    supplied: dict[tuple[object, ...], TaxTotal] = {}
    for total in breakdown.totals:
        if not isinstance(total, TaxTotal):
            raise TaxCalculationError("Tax breakdown has an invalid total", field="totals")
        total_base = _decimal(total.taxable_base, field="totals.taxable_base")
        total_tax = _decimal(total.tax_amount, field="totals.tax_amount")
        if not _has_scale(total_base, context.places) or not _has_scale(total_tax, context.places):
            raise TaxCalculationError(
                f"Tax breakdown totals do not use {context.places} decimal place(s)",
                field="totals",
            )
        key = total_key(total)
        if key in supplied:
            raise TaxCalculationError("Tax breakdown repeats a tax total", field="totals")
        supplied[key] = total
    grouped = {total_key(total): total for total in expected.totals}
    if supplied != grouped:
        raise TaxCalculationError(
            "Tax breakdown totals do not match its line results", field="totals"
        )
    if tuple(breakdown.totals) != expected.totals:
        raise TaxCalculationError(
            "Tax breakdown totals do not match its line results", field="totals"
        )
    tax_total = _decimal(breakdown.tax_total, field="tax_total")
    if not _has_scale(tax_total, context.places):
        raise TaxCalculationError(
            f"Tax breakdown total does not use {context.places} decimal place(s)",
            field="tax_total",
        )
    if tax_total != expected.tax_total:
        raise TaxCalculationError(
            "Tax breakdown total does not equal its charged line taxes", field="tax_total"
        )


def _validate_breakdown(
    breakdown: object,
    *,
    provider: TaxProvider,
    context: TaxContext,
    lines: Sequence[TaxLineInput],
) -> TaxBreakdown:
    """Refuse a provider answer the document and ledger cannot trust."""
    if not isinstance(breakdown, TaxBreakdown):
        raise TaxCalculationError(
            f"Tax provider {provider.code!r} did not return a tax breakdown",
            field="provider",
        )
    code = getattr(provider, "code", "")
    if not isinstance(code, str) or not code.strip():
        raise TaxCalculationError("Tax provider has no code", field="provider")
    if breakdown.provider != code:
        raise TaxCalculationError(
            f"Tax provider {code!r} returned a breakdown named {breakdown.provider!r}",
            field="provider",
        )
    validated_lines = _validate_lines(breakdown, lines=lines, context=context)
    expected = build_breakdown(code, validated_lines, context)
    _validate_totals(breakdown, expected=expected, context=context)
    return breakdown


async def calculate(
    context: TaxContext,
    lines: Sequence[TaxLineInput],
    *,
    provider: TaxProvider | None = None,
    provider_code: str | None = None,
    services: ServiceRegistry | None = None,
) -> TaxBreakdown:
    """Calculate and validate one document's tax.

    ``provider`` wins; otherwise ``provider_code`` resolves through
    ``services`` (and defaults to the simple provider). The call performs
    no writes and returns a deterministic, validated breakdown.
    """
    active = provider or resolve_provider(services, provider_code)
    supplied = tuple(lines)
    for index, line in enumerate(supplied):
        _decimal(line.net_amount, field=f"lines[{index}].net_amount")
    try:
        raw = await _maybe_await(active.calculate(context, supplied))
    except errors.ValidationError:
        raise
    except Exception as exc:  # provider failure is a refusal, never a 500
        logger.exception("Tax provider %r failed", getattr(active, "code", "?"))
        raise TaxCalculationError(
            f"Tax provider {getattr(active, 'code', '?')!r} could not calculate the tax",
            field="provider",
        ) from exc
    return _validate_breakdown(raw, provider=active, context=context, lines=supplied)


async def calculate_for_tenant(
    connection: Any,
    *,
    services: ServiceRegistry | None,
    tenant_id: UUID,
    context: TaxContext,
    lines: Sequence[TaxLineInput],
    features: Any = None,
) -> TaxBreakdown:
    """The document path: selected provider, tenant gate, then calculate.

    With ``features`` the provider's ``tax.provider.<code>`` feature must be
    available for the tenant, so a module that is installed process-wide but
    disabled for this tenant never prices its documents.
    """
    code = await configured_provider_code(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    # Resolve first: a code that is not in the build is a clear provider
    # error, not a malformed feature-id error from the tenant gate.
    active = resolve_provider(services, code)
    if (
        code != SIMPLE_PROVIDER_CODE
        and features is not None
        and not await features.available(provider_feature(code))
    ):
        raise TaxCalculationError(
            f"Tax provider {code!r} is not enabled for this tenant;"
            " choose another provider in Tax Settings",
            field="provider",
        )
    return await calculate(context, lines, provider=active)


async def resolve_accounts(
    provider: TaxProvider, connection: Any, *, tenant_id: UUID
) -> TaxAccounts:
    """A country pack's preferred VAT accounts, or empty for the fallback."""
    if not isinstance(provider, TaxAccountProvider):
        return TaxAccounts()
    return await provider.resolve_accounts(connection, tenant_id=tenant_id)
