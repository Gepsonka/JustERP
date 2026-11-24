"""Hungary VAT pack: categories, rates and the kernel tax provider (issue #63).

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3).
The pack is optional: it registers ``tax.provider.hu`` as a service and a
feature, seeds the statutory categories/rates per tenant, and never
imports invoicing or accounting. The kernel selects it through
``core.TaxSettings.provider = 'hu'``; without invoicing it still registers,
and without accounting it only stores account ids (nothing posts here).
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from erp_core import errors
from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.naming import allocate_name
from erp_core.tax import TaxProvider, provider_service_name

from erp_tax_hu.provider import HungarianTaxProvider

__all__ = ["HungaryTaxModule", "module"]

logger = logging.getLogger(__name__)

TAX_CATEGORY = "tax_hu.TaxCategory"
TAX_RATE = "tax_hu.TaxRate"
TAX_SETTINGS = "tax_hu.TaxSettings"

#: Stable seed categories: code, treatment, exemption reason.
CATEGORIES = (
    ("standard", "vat", None),
    ("reduced18", "vat", None),
    ("reduced5", "vat", None),
    ("zero", "vat", None),
    ("exempt", "exempt", "Tárgyi adómentes (AAM)"),
    ("reverse_charge", "reverse_charge", "Fordított adózás (reverse charge)"),
    ("intra_eu", "intra_eu", "Intra-EU supply"),
    ("export", "export", "Export"),
)

#: Seed rates: code, category code, percentage.
RATES = (
    ("HU-27", "standard", "27"),
    ("HU-18", "reduced18", "18"),
    ("HU-5", "reduced5", "5"),
    ("HU-0", "zero", "0"),
    ("HU-EXEMPT", "exempt", "0"),
    ("HU-REVERSE", "reverse_charge", "27"),
    ("HU-INTRA-EU", "intra_eu", "0"),
    ("HU-EXPORT", "export", "0"),
)

_SEED_FROM = date(2012, 1, 1)


async def _validate_category(doc: Any, ctx: Any) -> None:
    """Normalise and validate one category before it is stored."""
    del ctx
    if not isinstance(doc, dict):
        return
    code = str(doc.get("code") or "").strip()
    if not code:
        raise errors.ValidationError(
            f"Invalid {TAX_CATEGORY} document: code is required",
            field_errors=[{"field": "code", "message": "must not be blank"}],
        )
    doc["code"] = code
    treatment = str(doc.get("treatment") or "vat").strip()
    if treatment not in {"vat", "exempt", "reverse_charge", "intra_eu", "export"}:
        raise errors.ValidationError(
            f"Invalid {TAX_CATEGORY} document: unknown treatment {treatment!r}",
            field_errors=[{"field": "treatment", "message": "use a known treatment"}],
        )
    doc["treatment"] = treatment


async def _validate_rate(doc: Any, ctx: Any) -> None:
    """Refuse a blank code or a validity range that runs backwards."""
    del ctx
    if not isinstance(doc, dict):
        return
    code = str(doc.get("code") or "").strip()
    if not code:
        raise errors.ValidationError(
            f"Invalid {TAX_RATE} document: code is required",
            field_errors=[{"field": "code", "message": "must not be blank"}],
        )
    doc["code"] = code
    valid_from = doc.get("valid_from")
    valid_to = doc.get("valid_to")
    if valid_from is not None and valid_to is not None and valid_to < valid_from:
        raise errors.ValidationError(
            f"Invalid {TAX_RATE} document: valid_to precedes valid_from",
            field_errors=[{"field": "valid_to", "message": "must be on or after valid_from"}],
        )


async def _validate_settings(doc: Any, ctx: Any) -> None:
    """Normalise the default category code; the rest is typed metadata."""
    del ctx
    if not isinstance(doc, dict):
        return
    code = str(doc.get("default_category") or "").strip()
    if not code:
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: default_category is required",
            field_errors=[{"field": "default_category", "message": "must not be blank"}],
        )
    doc["default_category"] = code


class HungaryTaxModule(Module):
    """First-party Hungary VAT pack: provider registration and seed data."""

    name = "tax_hu"

    def register(self, ctx: RegistrationContext) -> None:
        """Register the provider, its feature and the validation hooks."""
        ctx.features.provide("tax.provider.hu")
        ctx.services.provide(
            provider_service_name("hu"),
            HungarianTaxProvider(),
            protocol=TaxProvider,
        )
        ctx.hooks.register(TAX_CATEGORY, "validate", _validate_category)
        ctx.hooks.register(TAX_RATE, "validate", _validate_rate)
        ctx.hooks.register(TAX_SETTINGS, "validate", _validate_settings)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the statutory categories and rates once per tenant (idempotent)."""
        tenant_id = tenant_ctx.tenant_id
        connection = tenant_ctx.connection
        category_ids: dict[str, object] = {}
        for code, treatment, reason in CATEGORIES:
            existing = await connection.fetchval(
                "SELECT id FROM tax_hu.tax_category"
                " WHERE tenant_id = $1 AND lower(code) = lower($2) AND deleted_at IS NULL",
                tenant_id,
                code,
            )
            if existing is not None:
                category_ids[code] = existing
                continue
            docname = await allocate_name(
                connection, tenant_id=tenant_id, series="TAXCAT-.#####", gap_free=True
            )
            row = await connection.fetchrow(
                "INSERT INTO tax_hu.tax_category"
                " (tenant_id, name, code, treatment, exemption_reason, active, is_system, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, true, true, NULL) RETURNING id",
                tenant_id,
                docname,
                code,
                treatment,
                reason,
            )
            assert row is not None
            category_ids[code] = row["id"]
        for code, category_code, percentage in RATES:
            existing = await connection.fetchval(
                "SELECT 1 FROM tax_hu.tax_rate"
                " WHERE tenant_id = $1 AND code = $2 AND deleted_at IS NULL",
                tenant_id,
                code,
            )
            if existing is not None:
                continue
            docname = await allocate_name(
                connection, tenant_id=tenant_id, series="TAXRATE-.#####", gap_free=True
            )
            await connection.execute(
                "INSERT INTO tax_hu.tax_rate"
                " (tenant_id, name, code, category, rate, valid_from, valid_to,"
                "  active, is_system, owner_id)"
                " VALUES ($1, $2, $3, $4, $5, $6, NULL, true, true, NULL)",
                tenant_id,
                docname,
                code,
                category_ids[category_code],
                percentage,
                _SEED_FROM,
            )
        logger.info("tax_hu seeded %d categories for tenant %s", len(category_ids), tenant_id)


module = HungaryTaxModule()
