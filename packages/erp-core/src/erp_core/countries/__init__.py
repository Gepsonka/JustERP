"""Kernel country pack seam (issue #64, ``ARCHITECTURE.md`` §20).

The kernel declares the country/regional contract and the tenant's
selection (the Company country); country packs are optional modules that
register through the service registry. Nothing in this package imports or
names a module, so a minimal build has no packs and no trace of them.
"""

from __future__ import annotations

from erp_core.countries.company import (
    COMPANY_DETAIL_LIMITS,
    CompanyHint,
    company_details,
    company_hints,
)
from erp_core.countries.contract import CountryPackContractError, assert_country_pack_contract
from erp_core.countries.registry import (
    COUNTRY_PACK_FEATURE_PREFIX,
    COUNTRY_PACK_SERVICE_PREFIX,
    CountryPackError,
    country_pack_feature,
    country_pack_for_tenant,
    country_pack_service_name,
    document_language,
    first_company_locale,
    registered_country_packs,
    resolve_country_pack,
    validate_country_pack,
)
from erp_core.countries.types import CountryDefaults, CountryPack, normalize_country_code

__all__ = [
    "COMPANY_DETAIL_LIMITS",
    "COUNTRY_PACK_FEATURE_PREFIX",
    "COUNTRY_PACK_SERVICE_PREFIX",
    "CompanyHint",
    "CountryDefaults",
    "CountryPack",
    "CountryPackContractError",
    "CountryPackError",
    "assert_country_pack_contract",
    "company_details",
    "company_hints",
    "country_pack_feature",
    "country_pack_for_tenant",
    "country_pack_service_name",
    "document_language",
    "first_company_locale",
    "normalize_country_code",
    "registered_country_packs",
    "resolve_country_pack",
    "validate_country_pack",
]
