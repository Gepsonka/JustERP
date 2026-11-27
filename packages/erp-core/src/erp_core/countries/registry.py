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
from typing import Any, Final
from uuid import UUID

from erp_core.countries.types import CountryDefaults, CountryPack, normalize_country_code
from erp_core.services import ServiceRegistry

logger = logging.getLogger(__name__)

__all__ = [
    "COUNTRY_PACK_FEATURE_PREFIX",
    "COUNTRY_PACK_SERVICE_PREFIX",
    "CountryPackError",
    "country_pack_feature",
    "country_pack_for_tenant",
    "country_pack_service_name",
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
        return service if isinstance(service, CountryPack) else None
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


async def country_pack_for_tenant(
    connection: Any, *, tenant_id: UUID, services: ServiceRegistry | None
) -> CountryPack | None:
    """The pack selected by the tenant's first live company country.

    The Company entity is kernel-owned, so any module may ask this without
    importing it. No company (or a country without a pack in this build)
    reads as ``None``; callers keep their previous behavior.
    """
    try:
        country = await connection.fetchval(
            "SELECT country FROM core.company"
            " WHERE tenant_id = $1 AND deleted_at IS NULL"
            " ORDER BY created_at, id LIMIT 1",
            tenant_id,
        )
    except Exception:
        return None
    return resolve_country_pack(services, str(country) if country else None)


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
    if not code or code != pack.code.strip().upper():
        raise CountryPackError(
            "pack.code and defaults.code must be the same ISO 3166-1 alpha-2 code"
        )
    if code != defaults.code:
        raise CountryPackError("defaults.code must be uppercase ISO 3166-1 alpha-2")
    for name in ("language", "locale", "name", "tax_id_label"):
        value = getattr(defaults, name)
        if not isinstance(value, str) or not value.strip():
            raise CountryPackError(f"defaults.{name} must be non-empty")
    if not re.fullmatch(r"[A-Z]{3}", defaults.currency):
        raise CountryPackError("defaults.currency must be an ISO 4217 code")
    if isinstance(defaults.currency_places, bool) or not 0 <= defaults.currency_places <= 4:
        raise CountryPackError("defaults.currency_places must be between 0 and 4")
    if defaults.display_currency_places is not None and not (
        0 <= defaults.display_currency_places <= 4
    ):
        raise CountryPackError("defaults.display_currency_places must be between 0 and 4")
    if not 0 <= defaults.first_weekday <= 6:
        raise CountryPackError("defaults.first_weekday must be between 0 (Monday) and 6 (Sunday)")
    month, day = defaults.fiscal_year_start
    if not (1 <= month <= 12 and 1 <= day <= 31):
        raise CountryPackError("defaults.fiscal_year_start must be a valid month and day")
    for pattern in (
        defaults.postal_code_pattern,
        defaults.phone_pattern,
        defaults.tax_id_pattern,
    ):
        if pattern:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise CountryPackError(f"invalid pattern {pattern!r}: {exc}") from exc
    if defaults.default_tax_provider is not None and not re.fullmatch(
        r"[a-z0-9_]+", defaults.default_tax_provider
    ):
        raise CountryPackError("defaults.default_tax_provider must be a lowercase code")
    for method in ("validate_tax_id", "validate_postal_code", "validate_phone"):
        if not callable(getattr(pack, method, None)):
            raise CountryPackError(f"pack.{method} must be callable")
    if not isinstance(pack.validate_tax_id(""), bool):
        raise CountryPackError("validate_tax_id must return bool")
    return pack
