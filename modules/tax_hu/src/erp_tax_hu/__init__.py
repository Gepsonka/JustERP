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
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.countries import CountryPack, country_pack_feature, country_pack_service_name
from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.naming import allocate_name
from erp_core.sdk import Table, insert_many
from erp_core.tax import TaxProvider, provider_service_name

from erp_tax_hu.country import HungaryCountryPack
from erp_tax_hu.provider import HungarianTaxProvider

__all__ = ["HungaryTaxModule", "module"]

logger = logging.getLogger(__name__)

TAX_CATEGORY = "tax_hu.TaxCategory"
TAX_RATE = "tax_hu.TaxRate"
TAX_SETTINGS = "tax_hu.TaxSettings"

TAX_CATEGORY_TABLE = Table(
    "tax_hu.tax_category",
    columns=(
        "name",
        "code",
        "treatment",
        "exemption_reason",
        "active",
        "is_system",
        "owner_id",
        "version",
        "modified_at",
    ),
)
TAX_RATE_TABLE = Table(
    "tax_hu.tax_rate",
    columns=(
        "name",
        "code",
        "category",
        "rate",
        "valid_from",
        "valid_to",
        "active",
        "is_system",
        "owner_id",
        "version",
        "modified_at",
    ),
)

#: Stable seed categories: code, treatment. What an invoice prints as the reason
#: is ``tax_hu.reason.<code>`` in the catalogs, in the language of the invoice.
CATEGORIES = (
    ("standard", "vat"),
    ("reduced18", "vat"),
    ("reduced5", "vat"),
    ("zero", "vat"),
    ("exempt", "exempt"),
    ("exempt_activity", "exempt"),
    ("reverse_charge", "reverse_charge"),
    ("intra_eu", "intra_eu"),
    ("export", "export"),
)

#: Seed rates: code, category code, percentage.
RATES = (
    ("HU-27", "standard", "27"),
    ("HU-18", "reduced18", "18"),
    ("HU-5", "reduced5", "5"),
    ("HU-0", "zero", "0"),
    ("HU-EXEMPT", "exempt", "0"),
    ("HU-EXEMPT-ACTIVITY", "exempt_activity", "0"),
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


async def _guard_seeded_category(doc: Any, ctx: Any) -> None:
    """Rates, defaults and the printed reason of a seeded category go by its code."""
    document_id = getattr(ctx, "document_id", None)
    if not isinstance(doc, dict) or document_id is None:
        return
    stored = await _request_connection(ctx).fetchrow(
        "SELECT code, treatment, is_system FROM tax_hu.tax_category"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        UUID(str(document_id)),
        UUID(str(ctx.tenant_id)),
    )
    if stored is None or not bool(stored["is_system"]):
        return
    for field in ("code", "treatment"):
        if field in doc and str(doc[field] or "").strip() != str(stored[field]):
            raise errors.ValidationError(
                f"Invalid {TAX_CATEGORY} document: the {field} of a seeded category is read-only",
                field_errors=[
                    {
                        "field": field,
                        "code": "tax_hu.error.seeded_category",
                        "message": "a seeded category keeps it; add a category of your own",
                    }
                ],
                code="tax_hu.error.seeded_category",
            )


def _as_date(value: object) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _request_connection(ctx: Any) -> Any:
    connection = getattr(getattr(getattr(ctx, "engine", None), "tx", None), "connection", None)
    if connection is None:
        raise errors.IntegrationError("tax_hu rate hooks need the request transaction connection")
    return connection


async def _validate_rate(doc: Any, ctx: Any) -> None:
    """Refuse a blank code, backwards validity or overlapping rate ranges."""
    if not isinstance(doc, dict):
        return
    code = str(doc.get("code") or "").strip()
    if not code:
        raise errors.ValidationError(
            f"Invalid {TAX_RATE} document: code is required",
            field_errors=[{"field": "code", "message": "must not be blank"}],
        )
    doc["code"] = code
    valid_from = _as_date(doc.get("valid_from"))
    valid_to = _as_date(doc.get("valid_to"))
    if valid_from is None:
        raise errors.ValidationError(
            f"Invalid {TAX_RATE} document: valid_from is required",
            field_errors=[{"field": "valid_from", "message": "must be a date"}],
        )
    doc["valid_from"] = valid_from
    doc["valid_to"] = valid_to
    if valid_to is not None and valid_to < valid_from:
        raise errors.ValidationError(
            f"Invalid {TAX_RATE} document: valid_to precedes valid_from",
            field_errors=[{"field": "valid_to", "message": "must be on or after valid_from"}],
        )
    category = doc.get("category")
    if category is None:
        return
    connection = _request_connection(ctx)
    document_id = getattr(ctx, "document_id", None)
    rows = await connection.fetch(
        "SELECT id, valid_from, valid_to FROM tax_hu.tax_rate"
        " WHERE tenant_id = $1 AND category = $2 AND active AND deleted_at IS NULL",
        UUID(str(ctx.tenant_id)),
        category,
    )
    for row in rows:
        if document_id is not None and str(row["id"]) == str(document_id):
            continue
        other_from = _as_date(row["valid_from"])
        if other_from is None:
            continue
        other_to = _as_date(row["valid_to"])
        if valid_from <= (other_to or date.max) and (valid_to or date.max) >= other_from:
            raise errors.ValidationError(
                f"Invalid {TAX_RATE} document: the validity range overlaps an existing rate",
                field_errors=[
                    {
                        "field": "valid_from",
                        "message": (
                            "overlaps another rate for this category; close the old row first"
                        ),
                    }
                ],
            )


async def _guard_seeded_rate(doc: Any, ctx: Any) -> None:
    """Seeded rates are history: close them, never rewrite their rules."""
    if not isinstance(doc, dict):
        return
    document_id = getattr(ctx, "document_id", None)
    if document_id is None:
        return
    connection = _request_connection(ctx)
    stored = await connection.fetchrow(
        "SELECT code, category, rate, valid_from, is_system FROM tax_hu.tax_rate"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        UUID(str(document_id)),
        UUID(str(ctx.tenant_id)),
    )
    if stored is None or not bool(stored["is_system"]):
        return
    protected: dict[str, tuple[object, Callable[[object], object]]] = {
        "code": (str(stored["code"]), lambda value: str(value).strip()),
        "category": (str(stored["category"]), str),
        "rate": (Decimal(str(stored["rate"])), lambda value: Decimal(str(value))),
        "valid_from": (_as_date(stored["valid_from"]), _as_date),
    }
    for field, (old, convert) in protected.items():
        if field not in doc:
            continue
        if convert(doc[field]) != old:
            raise errors.ValidationError(
                f"Invalid {TAX_RATE} document: seeded rates are read-only",
                field_errors=[
                    {
                        "field": field,
                        "message": "close this seeded row with valid_to and add a new rate instead",
                    }
                ],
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
        # Country pack hook (issue #64): regional defaults through the same
        # service registry seam, so the kernel never names this module.
        ctx.features.provide(country_pack_feature("HU"))
        ctx.services.provide(
            country_pack_service_name("HU"),
            HungaryCountryPack(),
            protocol=CountryPack,
        )
        ctx.hooks.register(TAX_CATEGORY, "validate", _validate_category)
        ctx.hooks.register(TAX_CATEGORY, "before_update", _guard_seeded_category)
        ctx.hooks.register(TAX_RATE, "validate", _validate_rate)
        ctx.hooks.register(TAX_RATE, "before_update", _guard_seeded_rate)
        ctx.hooks.register(TAX_SETTINGS, "validate", _validate_settings)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the statutory categories and rates once per tenant (idempotent)."""
        tenant_id = tenant_ctx.tenant_id
        connection = tenant_ctx.connection
        category_ids: dict[str, object] = {}
        new_categories: list[dict[str, Any]] = []
        for code, treatment in CATEGORIES:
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
            new_categories.append(
                {
                    "name": docname,
                    "code": code,
                    "treatment": treatment,
                    "exemption_reason": None,
                    "active": True,
                    "is_system": True,
                    "owner_id": None,
                }
            )
        inserted = await insert_many(
            connection, TAX_CATEGORY_TABLE, new_categories, tenant_id=tenant_id
        )
        if len(inserted) != len(new_categories):
            raise errors.IntegrationError("tax_hu category seed did not return a row")
        category_ids.update({str(row["code"]): row["id"] for row in inserted})
        new_rates: list[dict[str, Any]] = []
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
            new_rates.append(
                {
                    "name": docname,
                    "code": code,
                    "category": category_ids[category_code],
                    "rate": percentage,
                    "valid_from": _SEED_FROM,
                    "valid_to": None,
                    "active": True,
                    "is_system": True,
                    "owner_id": None,
                }
            )
        await insert_many(connection, TAX_RATE_TABLE, new_rates, tenant_id=tenant_id)
        logger.info("tax_hu seeded %d categories for tenant %s", len(category_ids), tenant_id)


module = HungaryTaxModule()
