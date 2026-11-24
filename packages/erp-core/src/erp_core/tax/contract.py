"""Provider contract test helper shared by country packs (issue #63).

A country pack calls :func:`assert_provider_contract` in its own tests with
a context and lines that its rules accept. The helper proves the mechanical
contract every provider must satisfy before the engine trusts its output:
a code, an async (or awaitable) ``calculate``, deterministic results for
the same input, and a breakdown the kernel validator accepts.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from uuid import UUID

from erp_core.tax.engine import calculate
from erp_core.tax.types import TaxBreakdown, TaxContext, TaxLineInput, TaxProvider

__all__ = ["assert_provider_contract"]

_DEFAULT_TENANT = UUID(int=0)


async def assert_provider_contract(
    provider: TaxProvider,
    *,
    context: TaxContext | None = None,
    lines: Sequence[TaxLineInput] | None = None,
) -> TaxBreakdown:
    """Assert a provider satisfies the kernel contract and return its result.

    The defaults (one EUR 100.00 line, no explicit category/rate) work for
    providers whose default category needs no database; a country pack with
    stored rates passes a context carrying its request connection and lines
    with a valid category.
    """
    assert isinstance(provider, TaxProvider), "provider does not implement TaxProvider"
    assert isinstance(provider.code, str) and provider.code.strip(), "provider needs a code"
    active = context or TaxContext(
        tenant_id=_DEFAULT_TENANT,
        transaction_kind="sale",
        document_date=date(2026, 1, 1),
        currency="EUR",
        places=2,
    )
    sample = tuple(lines) if lines is not None else (TaxLineInput(net_amount=Decimal("100.00")),)
    first = await calculate(active, sample, provider=provider)
    second = await calculate(active, sample, provider=provider)
    assert first == second, "provider calculation is not deterministic"
    assert first.provider == provider.code
    return first
