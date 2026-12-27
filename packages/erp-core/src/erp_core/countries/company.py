"""What a company says about itself on its documents (issue #527).

Everything is optional. What is missing or looks wrong is a hint and never an
error: the kernel says what an invoice usually names, and the country's pack
knows the shape of its tax number.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from erp_core.countries.registry import country_pack_feature, resolve_country_pack
from erp_core.countries.types import CountryPack
from erp_core.services import ServiceRegistry

__all__ = [
    "COMPANY_DETAIL_LIMITS",
    "CompanyHint",
    "company_details",
    "company_hints",
]

#: The optional details of a company and the most characters each takes.
COMPANY_DETAIL_LIMITS: Final[Mapping[str, int]] = {
    "address_line1": 200,
    "address_line2": 200,
    "city": 100,
    "postal_code": 20,
    "tax_id": 50,
    "vat_id": 50,
    "registration_number": 50,
    "email": 320,
    "phone": 50,
    "website": 200,
}

#: Without these an address names no place.
_ADDRESS: Final = ("address_line1", "city", "country")


@dataclass(frozen=True, slots=True)
class CompanyHint:
    """One hint: the key of its text and what the text names."""

    code: str
    params: Mapping[str, str] = field(default_factory=dict)


async def company_details(connection: Any, *, tenant_id: UUID) -> dict[str, Any] | None:
    """The tenant's company as its documents show it; ``None`` without one.

    The oldest live company, as for the country pack and the base currency.
    Internal: the caller decides who may see it.
    """
    row = await connection.fetchrow(
        "SELECT * FROM core.company WHERE tenant_id = $1 AND deleted_at IS NULL"
        " ORDER BY created_at, id LIMIT 1",
        tenant_id,
    )
    return None if row is None else dict(row)


async def company_hints(
    company: Mapping[str, Any] | None, *, services: ServiceRegistry | None, features: Any
) -> list[CompanyHint]:
    """What the documents of ``company`` will lack, and a tax number that looks wrong."""
    if company is None:
        return [CompanyHint("company.hint.no_company")]
    hints = []
    if not all(company.get(name) for name in _ADDRESS):
        hints.append(CompanyHint("company.hint.address_missing"))
    pack = resolve_country_pack(services, company.get("country"))
    if pack is not None and not await features.available(country_pack_feature(pack.code)):
        pack = None
    return hints + _tax_number_hints(company.get("tax_id"), pack)


def _tax_number_hints(value: str | None, pack: CountryPack | None) -> list[CompanyHint]:
    if pack is None or not pack.defaults.tax_id_hint:
        return [] if value else [CompanyHint("company.hint.tax_id_missing")]
    names = {"label": pack.defaults.tax_id_label, "example": pack.defaults.tax_id_hint}
    if not value:
        return [CompanyHint("company.hint.tax_id_missing_example", names)]
    if not pack.validate_tax_id(value):
        return [CompanyHint("company.hint.tax_id_shape", {**names, "value": value})]
    return []
