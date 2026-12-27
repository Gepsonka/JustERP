"""The other party's details on an invoice draft (issue #527).

A sales invoice names a customer record in ``customer_id``. When that is set or
changes, the server copies the billing address and the tax number from CRM, read
with the rights of the person who saves. A supplier has no address to copy: what
the supplier's invoice says is typed in.

Three rules decide between the copy and what is there:

- What the request states wins. Then nothing is copied, or a typed street would
  get the city of the record.
- The invoice names the customer of the record. With another name the address stays
  empty.
- Another customer takes the old one's details off the draft, except those that the
  request sends back: a form shows them, an API client that names one field never
  saw them. No invoice mixes two customers.

The address country never becomes ``party_country``, and the tax number is not
copied while ``party_country`` is set: those two decide the tax, and nobody would
see it change. :mod:`erp_invoicing.hints` says so on the draft instead.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core import errors

from erp_invoicing.kinds import InvoiceKind

__all__ = [
    "ADDRESS_FIELDS",
    "CUSTOMERS_FEATURE",
    "check_lengths",
    "customer_record",
    "follow_party",
    "text",
]

#: Feature and service of the customer records (``crm``).
CUSTOMERS_FEATURE: Final = "crm.customers"

#: The address on an invoice, and the field of ``crm.Address`` each part comes from.
ADDRESS_FIELDS: Final[Mapping[str, str]] = {
    "party_address_line1": "address_line1",
    "party_address_line2": "address_line2",
    "party_postal_code": "postal_code",
    "party_city": "city",
    "party_address_country": "country_code",
}

#: Most characters of each part (the database checks repeat them).
_LIMITS: Final[Mapping[str, int]] = {
    "party_address_line1": 200,
    "party_address_line2": 200,
    "party_postal_code": 20,
    "party_city": 100,
    "party_address_country": 100,
}

_TAX_NUMBER: Final = "tax_number"


def text(value: object) -> str:
    """The value without the spaces around it; empty for ``None``."""
    return str(value).strip() if value is not None else ""


def _parsed_id(value: object) -> UUID | None:
    try:
        return UUID(text(value))
    except ValueError:
        return None


def check_lengths(entity: str, doc: Mapping[str, Any]) -> None:
    """Refuse a part of the address that is too long, naming the field."""
    for field, limit in _LIMITS.items():
        if len(text(doc.get(field))) > limit:
            raise errors.ValidationError(
                f"Invalid {entity} document: {field} has more than {limit} characters",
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


async def customer_record(engine: Any, features: Any, services: Any, value: object) -> Any:
    """The CRM record behind ``customer_id``; ``None`` if the caller has none to read."""
    customer_id = _parsed_id(value)
    if customer_id is None or not await features.available(CUSTOMERS_FEATURE):
        return None
    service = services.optional(CUSTOMERS_FEATURE)
    if service is None:
        return None
    return await service.billing_details(engine, customer_id=customer_id)


@dataclass(frozen=True, slots=True)
class _Request:
    """What the save says about the party, next to what the draft held before."""

    doc: dict[str, Any]
    before: Mapping[str, Any]
    sent: frozenset[str]
    emptied: frozenset[str]

    def states(self, field: str) -> bool:
        """Whether the request gives the field another value than it had."""
        value = None if field in self.emptied else self.doc.get(field)
        return field in self.sent and text(value) != text(self.before.get(field))

    def forget_unseen(self, *fields: str) -> None:
        """Empty those of ``fields`` that the request does not name."""
        for field in fields:
            if field not in self.sent:
                self.doc[field] = None


async def follow_party(
    doc: dict[str, Any], ctx: Any, *, kind: InvoiceKind, stored: Mapping[str, Any] | None
) -> None:
    """Keep the party's details with the party of a new (``stored`` None) or changed draft."""
    if ctx.amended_from is not None:  # The details of the original stay.
        return
    # An empty field of a new draft is one that nobody filled in, as everywhere.
    emptied = ctx.emptied_fields if stored is not None else frozenset()
    request = _Request(doc, stored or {}, ctx.sent_fields, emptied)
    id_field = kind.party_id_field
    parsed = _parsed_id(doc.get(id_field))
    if parsed is not None:  # One spelling, so that the record is found by its id.
        doc[id_field] = str(parsed)
    if id_field not in request.sent:
        if stored is not None and request.states(kind.party_field):
            request.forget_unseen(id_field, *ADDRESS_FIELDS, _TAX_NUMBER)
        return
    if text(doc.get(id_field)) in ("", text(request.before.get(id_field))):
        return
    record = (
        await customer_record(ctx.engine, ctx.features, ctx.services, doc[id_field])
        if kind.receivable
        else None
    )
    if stored is not None and not request.states(kind.party_field):
        _rename(request, record, kind=kind)
    if record is not None and text(record.name) != text(doc.get(kind.party_field)):
        record = None  # The invoice is for somebody else: no address of another customer.
    _take_details(request, record)


def _take_details(request: _Request, record: Any) -> None:
    """Take address and tax number from ``record``, unless the request states them."""
    if any(request.states(field) for field in ADDRESS_FIELDS):
        request.forget_unseen(*ADDRESS_FIELDS, _TAX_NUMBER)
        return
    address = (record.address if record is not None else None) or {}
    for field, source in ADDRESS_FIELDS.items():
        request.doc[field] = address.get(source)
    if request.states(_TAX_NUMBER):
        return
    decides_tax = bool(text(request.doc.get("party_country")))
    request.doc[_TAX_NUMBER] = None if record is None or decides_tax else record.tax_id


def _rename(request: _Request, record: Any, *, kind: InvoiceKind) -> None:
    """Give a draft with another party record the name of that party."""
    if record is not None and record.name:
        request.doc[kind.party_field] = record.name
    elif kind.party_field not in request.sent:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: {kind.party_id_field} names another record,"
            f" and {kind.party_field} is still the old name",
            field_errors=[
                {
                    "field": kind.party_field,
                    "code": "invoicing.error.party_name_needed",
                    "message": "give the name of the new party too",
                }
            ],
            code="invoicing.error.party_name_needed",
        )
