"""The other party's details on an invoice draft (issue #527).

A sales invoice names a customer record in ``customer_id``. When that is set or
changes, the server copies the billing address and the tax number from CRM, read
with the rights of the person who saves. A supplier has no address to copy: what
the supplier's invoice says is typed in.

Three rules decide between the copy and what is there:

- What the request states wins. Then nothing is copied, or a typed street would
  get the city of the record. A field that it sends without a value stays empty.
- The invoice names the customer of the record. With another name the address stays
  empty.
- Another customer takes the old one's details off the draft, except those that the
  request sends back: a form shows them, an API client that names one field never
  saw them. No invoice mixes two customers.

A value that is too long for an invoice is left out, so the draft can be saved.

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
    "UNIT_LIMIT",
    "check_length",
    "check_lengths",
    "customer_record",
    "follow_party",
    "invoice_address",
    "parsed_id",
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

#: Most characters of the unit on a line.
UNIT_LIMIT: Final = 50

#: Most characters of each part of the address (the database checks repeat them).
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


def parsed_id(value: object) -> UUID | None:
    """The id in a text field; ``None`` if there is none."""
    try:
        return UUID(text(value))
    except ValueError:
        return None


def check_lengths(doc: Mapping[str, Any]) -> None:
    """Refuse a part of the address that is too long, naming the field."""
    for field, limit in _LIMITS.items():
        check_length(doc.get(field), limit, field=field)


def check_length(value: object, limit: int, *, field: str) -> None:
    """Refuse a text of more than ``limit`` characters, naming ``field``."""
    if len(text(value)) > limit:
        raise errors.ValidationError(
            f"Invalid {field}: more than {limit} characters",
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


def invoice_address(record: Any) -> tuple[dict[str, Any], list[str]]:
    """The address of a customer record for an invoice, and the parts too long for one."""
    address = (record.address if record is not None else None) or {}
    parts = {field: address.get(source) for field, source in ADDRESS_FIELDS.items()}
    too_long = [field for field, value in parts.items() if len(text(value)) > _LIMITS[field]]
    return parts | dict.fromkeys(too_long), too_long


async def customer_record(engine: Any, features: Any, services: Any, value: object) -> Any:
    """The CRM record behind ``customer_id``; ``None`` if the caller has none to read."""
    customer_id = parsed_id(value)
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

    def states(self, field: str) -> bool:
        """Whether the request gives the field another value than it had."""
        return field in self.sent and text(self.doc.get(field)) != text(self.before.get(field))

    def empties(self, field: str) -> bool:
        """Whether the request says that the field has no value."""
        return field in self.sent and not text(self.doc.get(field))

    def fills_in(self, field: str) -> bool:
        """Whether the request gives the field a new value, rather than emptying it."""
        return self.states(field) and not self.empties(field)

    def forget_unseen(self, *fields: str) -> None:
        """Empty those of ``fields`` that the request does not name."""
        for field in fields:
            if field not in self.sent:
                self.doc[field] = None


async def follow_party(
    doc: dict[str, Any], ctx: Any, *, kind: InvoiceKind, stored: Mapping[str, Any] | None
) -> None:
    """Keep the party's details with the party of a new (``stored`` None) or changed draft.

    An amendment names no field, so it keeps the details of the original.
    """
    request = _Request(doc, stored or {}, ctx.sent_fields)
    id_field = kind.party_id_field
    parsed = parsed_id(doc.get(id_field))
    if parsed is not None:  # One spelling, so that the record is found by its id.
        doc[id_field] = str(parsed)
    elif id_field in doc and not text(doc[id_field]):
        doc[id_field] = None
    if id_field not in request.sent:
        if stored is not None and request.states(kind.party_field):
            request.forget_unseen(id_field, *ADDRESS_FIELDS, _TAX_NUMBER)
        return
    if text(doc.get(id_field)) in ("", text(request.before.get(id_field))):
        if stored is not None and request.states(kind.party_field):
            request.forget_unseen(*ADDRESS_FIELDS, _TAX_NUMBER)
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
    if (
        text(request.before.get(kind.party_field)) == text(doc.get(kind.party_field))
        and not text(request.before.get(id_field))
        and any(text(doc.get(field)) for field in (*ADDRESS_FIELDS, _TAX_NUMBER))
    ):
        return  # The same customer, now with its record: what was typed in stays.
    _take_details(request, record)


def _take_details(request: _Request, record: Any) -> None:
    """Take address and tax number from ``record``, unless the request states them.

    A form that does not have the new details yet leaves the fields out.
    """
    if any(request.fills_in(field) for field in ADDRESS_FIELDS):
        request.forget_unseen(*ADDRESS_FIELDS, _TAX_NUMBER)
        return
    for field, value in invoice_address(record)[0].items():
        if not request.empties(field):
            request.doc[field] = value
    if request.fills_in(_TAX_NUMBER) or request.empties(_TAX_NUMBER):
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
