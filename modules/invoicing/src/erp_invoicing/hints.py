"""What a draft invoice still lacks, as hints that stop nobody (issue #527).

Each hint is the key of a text and what the text names. Hints about the customer
record appear only to somebody who may read it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from erp_core.countries import (
    CompanyHint,
    company_details,
    company_hints,
    normalize_country_code,
)

from erp_invoicing.buyer import ADDRESS_FIELDS, customer_record, text

__all__ = ["draft_hints"]

_ADDRESS_COUNTRY: Final = "party_address_country"


async def draft_hints(engine: Any, invoice: Mapping[str, Any]) -> list[CompanyHint]:
    """The hints for a sales invoice draft: our company first, then the customer."""
    company = await company_details(engine.tx.connection, tenant_id=engine.tenant_id)
    hints = await company_hints(company, services=engine.services, features=engine.features)
    record = await customer_record(
        engine, engine.features, engine.services, invoice.get("customer_id")
    )
    name = text(invoice.get("customer"))
    if record is not None and record.name and text(record.name) != name:
        hints.append(
            CompanyHint("invoicing.hint.other_name", {"record": record.name, "customer": name})
        )
    if not any(text(invoice.get(field)) for field in ADDRESS_FIELDS if field != _ADDRESS_COUNTRY):
        hints.append(CompanyHint("invoicing.hint.no_address"))
    if record is not None and text(record.tax_id) and not text(invoice.get("tax_number")):
        hints.append(CompanyHint("invoicing.hint.tax_number", {"number": text(record.tax_id)}))
    seller = invoice.get("tax_country") or (company or {}).get("country")
    return hints + _country_hints(invoice, seller=seller)


def _country_hints(invoice: Mapping[str, Any], *, seller: object) -> list[CompanyHint]:
    """The address is in another country than the one the tax is calculated for."""
    address = normalize_country_code(text(invoice.get(_ADDRESS_COUNTRY)))
    taxed = normalize_country_code(text(invoice.get("party_country")))
    if not address or address == (taxed or normalize_country_code(text(seller))):
        return []
    if taxed:
        return [CompanyHint("invoicing.hint.other_country", {"address": address, "country": taxed})]
    return [CompanyHint("invoicing.hint.no_party_country", {"address": address})]
