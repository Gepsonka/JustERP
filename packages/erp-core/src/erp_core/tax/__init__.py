"""Kernel tax engine (issue #63, ``ARCHITECTURE.md`` §20).

The kernel provides the interface, the fallback and the tenant-selected
provider seam; country packs are optional modules. Nothing in this package
imports a module or an invoicing type, so a minimal build keeps the engine
dormant with the built-in ``simple`` provider.

Typical use from a document module::

    breakdown = await calculate_for_tenant(
        connection,
        services=ctx.services,
        tenant_id=tenant_id,
        context=TaxContext(...),
        lines=[TaxLineInput(net_amount=amount, tax_category=category)],
        features=ctx.features,
    )

A country pack registers ``ctx.services.provide("tax.provider.hu", provider,
protocol=TaxProvider)`` and ``ctx.features.provide("tax.provider.hu")``.
"""

from __future__ import annotations

from erp_core.tax.breakdown import build_breakdown, total_key
from erp_core.tax.contract import TaxContractError, assert_provider_contract
from erp_core.tax.engine import (
    PROVIDER_FEATURE_PREFIX,
    PROVIDER_SERVICE_PREFIX,
    TAX_SETTINGS_ENTITY,
    TaxCalculationError,
    calculate,
    calculate_for_tenant,
    configured_provider_code,
    provider_feature,
    provider_service_name,
    resolve_accounts,
    resolve_provider,
)
from erp_core.tax.simple import (
    SIMPLE_PROVIDER_CODE,
    SimpleTaxProvider,
    simple_tax_amount,
)
from erp_core.tax.types import (
    AccountRole,
    TaxAccountProvider,
    TaxAccounts,
    TaxBreakdown,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxProvider,
    TaxTotal,
    TransactionKind,
    format_rate,
    text_or_none,
)

__all__ = [
    "PROVIDER_FEATURE_PREFIX",
    "PROVIDER_SERVICE_PREFIX",
    "SIMPLE_PROVIDER_CODE",
    "TAX_SETTINGS_ENTITY",
    "AccountRole",
    "SimpleTaxProvider",
    "TaxAccountProvider",
    "TaxAccounts",
    "TaxBreakdown",
    "TaxCalculationError",
    "TaxContext",
    "TaxContractError",
    "TaxLineInput",
    "TaxLineResult",
    "TaxProvider",
    "TaxTotal",
    "TransactionKind",
    "assert_provider_contract",
    "build_breakdown",
    "calculate",
    "calculate_for_tenant",
    "configured_provider_code",
    "format_rate",
    "provider_feature",
    "provider_service_name",
    "resolve_accounts",
    "resolve_provider",
    "simple_tax_amount",
    "text_or_none",
    "total_key",
]
