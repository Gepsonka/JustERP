"""Kernel country pack catalog (issue #64).

``GET /api/v1/countries`` lists the country packs this build registers and
the tenant-selected country from the kernel Company, without the kernel
naming any module. A pack is discovered from its ``country.pack.<code>``
feature/service and labelled from the pack itself. Availability is the
tenant-scoped feature verdict, so a pack disabled for the tenant stays
visible but marked unavailable, exactly like tax providers.

``GET /api/v1/countries/{code}`` returns one pack (404 when this build or
tenant does not have it). The selected company country feeds new-document
defaults; an explicit document or tenant value always wins.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from erp_core import errors
from erp_core.countries import (
    CountryDefaults,
    CountryPack,
    country_pack_feature,
    first_company_locale,
    registered_country_packs,
    resolve_country_pack,
)
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from erp_api.ratelimit import require_rate_limit
from erp_api.tenant_scope import feature_view

router = APIRouter(
    prefix="/api/v1/countries",
    tags=["countries"],
    dependencies=[Depends(require_rate_limit)],
)

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


class CountryDefaultsOut(BaseModel):
    """One country pack's regional defaults (serialized for clients)."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=2, max_length=2)
    name: str = Field(min_length=1)
    language: str = Field(min_length=2)
    locale: str = Field(min_length=2)
    currency: str = Field(min_length=3, max_length=3)
    tax_id_label: str = Field(min_length=1)
    tax_id_pattern: str | None = None
    tax_id_hint: str | None = None
    default_tax_provider: str | None = None

    @classmethod
    def from_defaults(cls, defaults: CountryDefaults) -> CountryDefaultsOut:
        """Build the response model from a country pack's defaults."""
        return cls(
            code=defaults.code,
            name=defaults.name,
            language=defaults.language,
            locale=defaults.locale,
            currency=defaults.currency,
            tax_id_label=defaults.tax_id_label,
            tax_id_pattern=defaults.tax_id_pattern or None,
            tax_id_hint=defaults.tax_id_hint or None,
            default_tax_provider=defaults.default_tax_provider,
        )


class CountryPackOut(BaseModel):
    """One country pack with the tenant's availability verdict.

    The country code and display name live inside ``defaults``; the outer
    object adds only the tenant verdict.
    """

    model_config = ConfigDict(extra="forbid")

    available: bool = False
    reason: str | None = None
    defaults: CountryDefaultsOut


class CountryListOut(BaseModel):
    """Registered packs plus the tenant's selected country."""

    model_config = ConfigDict(extra="forbid")

    countries: list[CountryPackOut] = Field(default_factory=list)
    selected: str | None = None
    selected_pack: CountryPackOut | None = None


class CountryPackResponse(BaseModel):
    """One country pack (path form)."""

    model_config = ConfigDict(extra="forbid")

    country: CountryPackOut
    selected: bool = False


def _pack_out(pack: CountryPack, *, available: bool, reason: str | None) -> CountryPackOut:
    defaults = pack.defaults
    return CountryPackOut(
        available=available,
        reason=reason,
        defaults=CountryDefaultsOut.from_defaults(defaults),
    )


async def _selected_country(tx: TransactionContext, tenant_id: UUID) -> str | None:
    country, _language = await first_company_locale(tx.connection, tenant_id=tenant_id)
    return country


@router.get(
    "",
    response_model=CountryListOut,
    summary="List country packs and the tenant's selected country",
    description=(
        "Country packs registered in this build with their regional defaults "
        "(language, locale, currency, tax-id rules and the suggested default "
        "tax provider). ``defaults.name`` is the pack's source-language name; "
        "the web picker localizes the code with ``Intl.DisplayNames``. "
        "``available`` is the tenant-scoped feature verdict; ``selected`` "
        "comes from the kernel Company country."
    ),
    responses={401: {"description": "Missing or invalid token."}},
)
async def list_countries(
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> CountryListOut:
    """List registered packs and the company's current selection."""
    tenant_id = UUID(ctx.tenant_id)
    view = await feature_view(tx, tenant_id=tenant_id, registries=registries)
    selected = await _selected_country(tx, tenant_id)
    countries: list[CountryPackOut] = []
    selected_pack: CountryPackOut | None = None
    for pack in registered_country_packs(registries.services):
        feature = country_pack_feature(pack.code)
        verdict = await view.status(feature)
        row = _pack_out(pack, available=verdict.available, reason=verdict.reason)
        countries.append(row)
        if selected and pack.code.upper() == selected:
            selected_pack = row
    return CountryListOut(countries=countries, selected=selected, selected_pack=selected_pack)


@router.get(
    "/{code}",
    response_model=CountryPackResponse,
    summary="Read one country pack",
    description="One country pack with its defaults and the tenant availability verdict.",
    responses={
        401: {"description": "Missing or invalid token."},
        404: {"description": "Unknown country pack in this build."},
    },
)
async def read_country(
    code: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> CountryPackResponse:
    """Return one pack or a 404 without leaking other modules' data."""
    tenant_id = UUID(ctx.tenant_id)
    pack = resolve_country_pack(registries.services, code)
    if pack is None:
        raise errors.NotFound(
            f"Unknown country pack {code!r}",
            code="not_found",
            params={"entity": "country pack"},
        )
    view = await feature_view(tx, tenant_id=tenant_id, registries=registries)
    feature = country_pack_feature(pack.code)
    verdict = await view.status(feature)
    selected = await _selected_country(tx, tenant_id)
    return CountryPackResponse(
        country=_pack_out(pack, available=verdict.available, reason=verdict.reason),
        selected=bool(selected and selected == pack.code.upper()),
    )
