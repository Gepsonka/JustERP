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
from erp_core.countries import (
    COMPANY_DETAIL_LIMITS,
    country_pack_feature,
    normalize_country_code,
    resolve_country_pack,
)
from erp_core.i18n.registry import canonical_tag, find_language
from erp_core.tax import TaxProvider, provider_feature, provider_service_name
from erp_core.tax.simple import SIMPLE_PROVIDER_CODE
from erp_core.time_zones import find_time_zone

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
    code = str(raw or "").strip().lower()
    doc["provider"] = code
    # Empty means "no explicit choice": country-pack suggestions stay
    # live until a person saves a concrete provider.
    if not code or code == SIMPLE_PROVIDER_CODE:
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


def _company_error(field: str, code: str, message: str) -> errors.ValidationError:
    """One Company field refusal with a specific catalog code."""
    return errors.ValidationError(
        f"Invalid {COMPANY} document: {field} {message}",
        field_errors=[{"field": field, "code": code, "message": message}],
        code=code,
    )


def _base_language(value: str) -> str | None:
    """Canonical supported language, accepting a regional variant (hu-HU)."""
    canonical = canonical_tag(value)
    if find_language(canonical) is not None:
        return canonical
    base = canonical.split("-", 1)[0]
    return base if find_language(base) is not None else None


def _time_zone(value: Any) -> str | None:
    name = str(value or "").strip()
    if name and find_time_zone(name) is None:
        raise _company_error(
            "time_zone",
            "invalid_time_zone",
            "must be the name of a time zone (for example Europe/Budapest)",
        )
    return name or None


def _normalize_details(doc: dict[str, Any]) -> None:
    """Trim the optional details; a blank one is empty, a too long one refused."""
    for field, limit in COMPANY_DETAIL_LIMITS.items():
        if field not in doc:
            continue
        text = str(doc.get(field) or "").strip()
        if len(text) > limit:
            raise errors.ValidationError(
                f"Invalid {COMPANY} document: {field} has more than {limit} characters",
                field_errors=[
                    {
                        "field": field,
                        "code": "too_long",
                        "message": f"at most {limit} characters",
                        "limit": str(limit),
                    }
                ],
                code="too_long",
                params={"limit": str(limit)},
            )
        doc[field] = text or None


async def validate_company(doc: Any, *, services: Any, features: Any = None) -> None:
    """Normalize the kernel Company's country, language, currency and time zone (issue #64).

    Blank values mean "no opinion" and become ``None``; explicit values
    always win. The country pack fills only blanks, and only while its
    tenant-scoped feature is available. Unknown countries are allowed (a
    tenant can trade anywhere); without an available pack the optional
    fields stay exactly as entered.
    """
    if not isinstance(doc, dict):
        return
    _normalize_details(doc)
    raw_country = doc.get("country")
    country: str | None = None
    if raw_country is not None and str(raw_country).strip():
        country = normalize_country_code(str(raw_country))
        if not country:
            raise _company_error(
                "country",
                "invalid_company_country",
                "must be a two-letter country code (for example HU)",
            )
    doc["country"] = country
    pack = resolve_country_pack(services, country)
    if (
        pack is not None
        and features is not None
        and not await features.available(country_pack_feature(pack.code))
    ):
        pack = None
    raw_language = doc.get("language")
    if raw_language is not None and str(raw_language).strip():
        language = _base_language(str(raw_language))
        if language is None:
            raise _company_error(
                "language", "invalid_company_language", "must be a supported language code"
            )
        doc["language"] = language
    elif pack is not None:
        doc["language"] = pack.defaults.language
    else:
        doc["language"] = None
    raw_currency = doc.get("currency")
    if raw_currency is not None and str(raw_currency).strip():
        currency = str(raw_currency).strip().upper()
        if len(currency) != 3 or not currency.isalpha() or not currency.isascii():
            raise _company_error(
                "currency",
                "invalid_company_currency",
                "must be three uppercase letters (for example HUF)",
            )
        doc["currency"] = currency
    elif pack is not None:
        doc["currency"] = pack.defaults.currency
    else:
        doc["currency"] = None
    doc["time_zone"] = _time_zone(doc.get("time_zone"))


async def validate_kernel_document(
    entity_key: str, doc: Any, *, services: Any, features: Any
) -> None:
    """Apply the kernel-owned rules for ``entity_key`` (resource writes)."""
    if entity_key == COMPANY:
        await validate_company(doc, services=services, features=features)
    elif entity_key == TAX_SETTINGS:
        await validate_tax_settings(doc, services=services, features=features)
