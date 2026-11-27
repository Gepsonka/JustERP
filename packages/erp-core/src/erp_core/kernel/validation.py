"""Kernel document validation outside the module hook registry (#9.11, #63).

The kernel is not a module, so its own entity rules must not appear as
module-style hooks in a minimal boot. The resource write path calls this
kernel validator explicitly for the entities the kernel owns. Today it
validates the active tax provider on ``core.TaxSettings``; adding another
kernel rule means adding it here, never registering a hook from ``core``.
"""

from __future__ import annotations

from typing import Any

from erp_core import errors
from erp_core.countries import normalize_country_code, resolve_country_pack
from erp_core.i18n.registry import canonical_tag, find_language
from erp_core.tax import TaxProvider, provider_feature, provider_service_name
from erp_core.tax.simple import SIMPLE_PROVIDER_CODE

__all__ = [
    "COMPANY",
    "TAX_SETTINGS",
    "validate_company",
    "validate_kernel_document",
    "validate_tax_settings",
]

COMPANY = "core.Company"
TAX_SETTINGS = "core.TaxSettings"


async def validate_tax_settings(doc: Any, *, services: Any, features: Any) -> None:
    """Normalize and validate the active tax provider at save time.

    ``simple`` and an empty value are the built-in fallback. Any other code
    must resolve to a provider service in this build and its
    ``tax.provider.<code>`` feature must be enabled for the tenant, so a
    typo never strands invoice writes with an error on an invoice field.
    """
    if not isinstance(doc, dict):
        return
    raw = doc.get("provider")
    code = str(raw or "").strip().lower() or SIMPLE_PROVIDER_CODE
    doc["provider"] = code
    if code == SIMPLE_PROVIDER_CODE:
        return
    provider = services.optional(provider_service_name(code)) if services is not None else None
    if provider is None:
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: unknown tax provider {code!r}",
            field_errors=[{"field": "provider", "message": "is not available in this deployment"}],
        )
    if not isinstance(provider, TaxProvider):
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: tax provider {code!r} is incompatible",
            field_errors=[{"field": "provider", "message": "does not implement the tax protocol"}],
        )
    if features is not None and not await features.available(provider_feature(code)):
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: tax provider {code!r} is not enabled",
            field_errors=[
                {
                    "field": "provider",
                    "message": "enable the country pack for this tenant first",
                }
            ],
        )


async def validate_company(doc: Any, *, services: Any) -> None:
    """Normalize the kernel Company's country/language/currency (issue #64).

    An explicit value always wins; blanks are filled from the country
    pack, never the other way round. Unknown countries are still allowed
    (a tenant can trade anywhere); without a pack the fields stay exactly
    as entered so a minimal build behaves as before.
    """
    if not isinstance(doc, dict):
        return
    raw_country = doc.get("country")
    if raw_country is not None and str(raw_country).strip():
        country = normalize_country_code(str(raw_country))
        if not country:
            raise errors.ValidationError(
                f"Invalid {COMPANY} document: country is not ISO 3166-1 alpha-2",
                field_errors=[
                    {
                        "field": "country",
                        "code": "invalid",
                        "message": "must be a two-letter country code (for example HU)",
                    }
                ],
                code="invalid",
            )
        doc["country"] = country
    pack = resolve_country_pack(services, str(doc.get("country") or ""))
    raw_language = doc.get("language")
    if raw_language is not None and str(raw_language).strip():
        language = canonical_tag(str(raw_language))
        if find_language(language) is None:
            raise errors.ValidationError(
                f"Invalid {COMPANY} document: language is not supported",
                field_errors=[
                    {
                        "field": "language",
                        "code": "invalid",
                        "message": "must be a supported language code",
                    }
                ],
                code="invalid",
            )
        doc["language"] = language
    elif pack is not None:
        doc["language"] = pack.defaults.language
    raw_currency = doc.get("currency")
    if raw_currency is not None and str(raw_currency).strip():
        currency = str(raw_currency).strip().upper()
        if len(currency) != 3 or not currency.isalpha() or not currency.isascii():
            raise errors.ValidationError(
                f"Invalid {COMPANY} document: currency is not ISO 4217",
                field_errors=[
                    {
                        "field": "currency",
                        "code": "invalid",
                        "message": "must be three uppercase letters (for example HUF)",
                    }
                ],
                code="invalid",
            )
        doc["currency"] = currency
    elif pack is not None:
        doc["currency"] = pack.defaults.currency


async def validate_kernel_document(
    entity_key: str, doc: Any, *, services: Any, features: Any
) -> None:
    """Apply the kernel-owned rules for ``entity_key`` (resource writes)."""
    if entity_key == COMPANY:
        await validate_company(doc, services=services)
    elif entity_key == TAX_SETTINGS:
        await validate_tax_settings(doc, services=services, features=features)
