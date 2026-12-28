"""Country pack registry and tenant selection (issue #64).

Packs live in the service registry under ``country.pack.<code>`` and
declare the matching ``country.pack.<code>`` feature for tenant gating,
exactly like tax providers. The kernel never names a module: catalogs are
discovered from registered features/services, and the tenant's company
country picks one. Nothing here writes; selecting a country is a Company
field write, and defaults only ever fill fields a caller left blank.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from babel import Locale
from babel.core import UnknownLocaleError

from erp_core.countries.types import CountryDefaults, CountryPack, normalize_country_code
from erp_core.i18n.registry import canonical_tag, find_language
from erp_core.services import ServiceRegistry

logger = logging.getLogger(__name__)

__all__ = [
    "COUNTRY_PACK_FEATURE_PREFIX",
    "COUNTRY_PACK_SERVICE_PREFIX",
    "CountryPackError",
    "country_pack_feature",
    "country_pack_for_tenant",
    "country_pack_service_name",
    "document_language",
    "first_company_locale",
    "registered_country_packs",
    "resolve_country_pack",
    "validate_country_pack",
]

#: Service and feature name prefixes (mirroring the tax provider seam).
COUNTRY_PACK_SERVICE_PREFIX: Final = "country.pack."
COUNTRY_PACK_FEATURE_PREFIX: Final = "country.pack."


class CountryPackError(ValueError):
    """A pack registration or request for an unavailable country."""


def country_pack_service_name(code: str) -> str:
    """Stable service name for one ISO country code (lowercase)."""
    return f"{COUNTRY_PACK_SERVICE_PREFIX}{normalize_country_code(code).lower()}"


def country_pack_feature(code: str) -> str:
    """Feature id a pack must declare for tenant availability."""
    return f"{COUNTRY_PACK_FEATURE_PREFIX}{normalize_country_code(code).lower()}"


def resolve_country_pack(services: ServiceRegistry | None, code: str | None) -> CountryPack | None:
    """Resolve the pack for ``code``, or ``None`` when this build has none."""
    normalized = normalize_country_code(code)
    if not normalized or services is None:
        return None
    try:
        service = services.optional(country_pack_service_name(normalized), protocol=CountryPack)
        if isinstance(service, CountryPack) and isinstance(service.defaults, CountryDefaults):
            return service
        return None
    except Exception:
        logger.warning("country pack %s failed its protocol check", normalized, exc_info=True)
        return None


def registered_country_packs(services: ServiceRegistry | None) -> list[CountryPack]:
    """Every registered pack, sorted by country code (never raises)."""
    if services is None:
        return []
    packs: list[CountryPack] = []
    for name in services.names(prefix=COUNTRY_PACK_SERVICE_PREFIX):
        try:
            service = services.optional(name, protocol=CountryPack)
            if isinstance(service, CountryPack) and isinstance(service.defaults, CountryDefaults):
                packs.append(service)
        except Exception:
            # One broker pack must not hide every other country.
            logger.warning("skipping broken country pack %s", name, exc_info=True)
    return sorted(packs, key=lambda pack: pack.code.upper())


async def first_company_locale(
    connection: Any, *, tenant_id: UUID
) -> tuple[str | None, str | None]:
    """First live company's ``(country, language)`` for a tenant.

    One query shared by the country catalog, document defaults and print
    language resolution; ``(None, None)`` without a company.
    """
    row = await connection.fetchrow(
        "SELECT country, language FROM core.company"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " ORDER BY created_at, id LIMIT 1",
        tenant_id,
    )
    if row is None:
        return None, None
    country = normalize_country_code(str(row["country"])) if row["country"] else None
    language = str(row["language"]) if row["language"] else None
    return country or None, language


async def document_language(
    connection: Any, *, tenant_id: UUID, document: Mapping[str, Any]
) -> str:
    """The language a document is written in: its own, else the company's, else the tenant's."""
    own = document.get("language")
    if isinstance(own, str) and own.strip():
        return own.strip()
    _country, company = await first_company_locale(connection, tenant_id=tenant_id)
    tenant = await connection.fetchval(
        "SELECT default_language FROM core.tenant WHERE id = $1", tenant_id
    )
    return str(company or tenant or "en")


async def country_pack_for_tenant(
    connection: Any,
    *,
    tenant_id: UUID,
    services: ServiceRegistry | None,
    features: Any = None,
) -> CountryPack | None:
    """The pack selected by the tenant's first live company country.

    ``features`` is the request's tenant-scoped feature view: when given,
    the matching ``country.pack.<code>`` feature must be available, exactly
    like a tax provider. No company, an absent pack, or a disabled pack
    reads as ``None``; callers keep their previous behavior.
    """
    country, _language = await first_company_locale(connection, tenant_id=tenant_id)
    pack = resolve_country_pack(services, country)
    if pack is None:
        return None
    if features is not None and not await features.available(country_pack_feature(pack.code)):
        return None
    return pack


def validate_country_pack(pack: object) -> CountryPack:
    """Validate one pack against the kernel contract; return it narrowed.

    Raises :class:`CountryPackError` with a specific reason so a pack author
    sees which rule broke instead of a bare assertion. This is the runtime
    half of :func:`erp_core.countries.assert_country_pack_contract`.
    """
    if not isinstance(pack, CountryPack):
        raise CountryPackError("pack does not implement CountryPack")
    defaults = pack.defaults
    if not isinstance(defaults, CountryDefaults):
        raise CountryPackError("pack.defaults must be a CountryDefaults")
    code = normalize_country_code(defaults.code)
    if not code or code != defaults.code:
        raise CountryPackError("defaults.code must be uppercase ISO 3166-1 alpha-2")
    if code != pack.code.strip().upper():
        raise CountryPackError(
            "pack.code and defaults.code must be the same ISO 3166-1 alpha-2 code"
        )
    for name in ("name", "tax_id_label"):
        value = getattr(defaults, name)
        if not isinstance(value, str) or not value.strip():
            raise CountryPackError(f"defaults.{name} must be non-empty")
    language = canonical_tag(defaults.language)
    if find_language(language) is None and find_language(language.split("-", 1)[0]) is None:
        raise CountryPackError(f"defaults.language {defaults.language!r} is not supported")
    try:
        Locale.parse(defaults.locale.replace("-", "_"))
    except (UnknownLocaleError, ValueError) as exc:
        raise CountryPackError(f"defaults.locale {defaults.locale!r} is not a CLDR locale") from exc
    if not re.fullmatch(r"[A-Z]{3}", defaults.currency):
        raise CountryPackError("defaults.currency must be an ISO 4217 code")
    if defaults.tax_id_pattern:
        try:
            re.compile(defaults.tax_id_pattern)
        except re.error as exc:
            raise CountryPackError(f"invalid pattern {defaults.tax_id_pattern!r}: {exc}") from exc
    if defaults.default_tax_provider is not None and not re.fullmatch(
        r"[a-z0-9_]+", defaults.default_tax_provider
    ):
        raise CountryPackError("defaults.default_tax_provider must be a lowercase code")
    if not callable(getattr(pack, "validate_tax_id", None)):
        raise CountryPackError("pack.validate_tax_id must be callable")
    first = pack.validate_tax_id("")
    second = pack.validate_tax_id("")
    if not isinstance(first, bool) or not isinstance(second, bool):
        raise CountryPackError("pack.validate_tax_id must return bool")
    if first != second:
        raise CountryPackError("pack.validate_tax_id is not deterministic")
    return pack
