"""Lead conversion (issue #47): one lead into an opportunity, customer and contact.

Business logic only, on the module SDK (``erp_core.sdk``, issue #347): the
lead loads through the generic read (tenant scope and record rules apply,
another tenant's lead is ``NotFound``), the write grant is judged on the
loaded lead, and every document is created or stamped through the single
write path, so grants, validation, audit and the outbox apply unchanged.
The API route (:mod:`erp_crm.api`) only builds the engine handle; unit
tests run this against the in-memory double (``erp_core.testing``).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.outbox import emit_event
from erp_core.sdk import (
    NOW,
    EngineHandle,
    Table,
    create_document,
    ensure_document_right,
    patch_document,
    read_document,
    update,
)
from pydantic import BaseModel, ConfigDict, Field

CUSTOMER = "crm.Customer"
CONTACT = "crm.Contact"
LEAD = "crm.Lead"
OPPORTUNITY = "crm.Opportunity"
LEAD_TABLE: Final = Table(
    "crm.lead",
    columns=(
        "converted_customer",
        "converted_contact",
        "converted_opportunity",
        "modified_at",
        "version",
    ),
)

__all__ = [
    "CONTACT",
    "CUSTOMER",
    "LEAD",
    "OPPORTUNITY",
    "ConvertLeadRequest",
    "ConvertLeadResponse",
    "ConvertedRef",
    "convert_lead_documents",
]


class ConvertLeadRequest(BaseModel):
    """Options for ``POST /leads/{id}/convert``.

    The opportunity always links the (new or reused) customer; the
    customer and contact are created unless the caller opts out. Names
    default from the lead so an empty ``{}`` body converts end to end.
    """

    model_config = ConfigDict(extra="forbid")

    opportunity_name: str | None = Field(
        default=None, description="Opportunity title; defaults from the lead"
    )
    expected_value: Decimal | None = Field(default=None, description="Deal amount")
    currency_code: str | None = Field(default=None, description="3-letter code, e.g. USD")
    expected_close_date: date | None = Field(default=None, description="Expected close date")
    probability: Decimal | None = Field(default=None, description="Win probability, 0-100")
    create_customer: bool = Field(default=True, description="Create a customer for the lead")
    customer_id: UUID | None = Field(
        default=None,
        description="Existing customer to convert into (skips customer creation)",
    )
    customer_name: str | None = Field(
        default=None, description="Customer name; defaults from the lead"
    )
    create_contact: bool = Field(default=True, description="Create a contact for the lead")
    contact_name: str | None = Field(
        default=None, description="Contact name; defaults from the lead"
    )


class ConvertedRef(BaseModel):
    """Pointer to one document created (or read) by the conversion."""

    id: UUID = Field(description="Document id")
    name: str = Field(description="Document name (naming-series value)")


class ConvertLeadResponse(BaseModel):
    """Result of a lead conversion: the lead plus every created document."""

    lead: ConvertedRef = Field(description="The converted lead")
    opportunity: ConvertedRef = Field(description="The created opportunity")
    customer: ConvertedRef | None = Field(
        default=None, description="The created customer (unless opted out)"
    )
    contact: ConvertedRef | None = Field(
        default=None, description="The created contact (unless opted out)"
    )


async def _link_created(
    engine: EngineHandle, lead: dict[str, Any], made: dict[str, str | None]
) -> None:
    """Store on the converted lead which records it became.

    The fields are read-only for people and the API, so they do not go through
    the document, and its event does not name them: receivers get one for this
    write too, with the final version.
    """
    lead_id = UUID(str(lead["id"]))
    linked = await update(
        engine.tx.connection,
        LEAD_TABLE,
        lead_id,
        {
            **{name: None if value is None else UUID(value) for name, value in made.items()},
            "modified_at": NOW,
        },
        tenant_id=engine.tenant_id,
    )
    if linked is None:
        raise errors.NotFound(f"Unknown {LEAD} document {lead_id}")
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type=f"{LEAD}.updated",
        entity_key=LEAD,
        document_id=lead_id,
        payload={
            "values": {"status": lead["status"], **made},
            "docstatus": lead["docstatus"],
            "actor": str(engine.user_id),
            "version": linked["version"],
        },
    )


async def convert_lead_documents(
    engine: EngineHandle, lead_id: UUID, options: ConvertLeadRequest
) -> ConvertLeadResponse:
    """Convert one lead (idempotent: a converted lead is a 409 naming its records)."""
    lead = await read_document(engine, LEAD, lead_id)

    converted = lead.get("converted_opportunity")
    if converted is not None:
        conflict = errors.ConflictError(
            f"{LEAD} {lead['name']} is already converted"
            f" to opportunity {lead.get('converted_opportunity')}"
        )
        conflict.details["opportunity"] = _ref_of(lead, "converted_opportunity")
        if lead.get("converted_customer") is not None:
            conflict.details["customer"] = _ref_of(lead, "converted_customer")
        if lead.get("converted_contact") is not None:
            conflict.details["contact"] = _ref_of(lead, "converted_contact")
        raise conflict

    # The write grant is judged against the loaded lead: an owner-only
    # grant converts only the caller's own leads.
    await ensure_document_right(engine, LEAD, "write", lead)

    company = _text_of(lead, "company")
    lead_name = _text_of(lead, "lead_name") or lead["name"]
    customer_name = options.customer_name or company or lead_name
    contact_name = options.contact_name or lead_name

    lead_email = lead.get("email")
    lead_phone = lead.get("phone")

    customer: dict[str, Any] | None = None
    if options.create_customer:
        if options.customer_id is not None:
            raise errors.ValidationError(
                "Lead conversion takes either a new or an existing customer",
                field_errors=[
                    {
                        "field": "customer_id",
                        "message": "omit it when create_customer is true",
                    }
                ],
            )
        customer = await create_document(
            engine,
            CUSTOMER,
            _drop_none(
                {
                    "customer_name": customer_name,
                    "kind": "Company" if company else "Person",
                    "email": lead_email,
                    "phone": lead_phone,
                    "status": "Active",
                }
            ),
        )
    elif options.customer_id is not None:
        # Link the existing customer (tenant-scoped read: another
        # tenant's customer reads as 404, like every other lookup).
        customer = await read_document(engine, CUSTOMER, options.customer_id)

    contact: dict[str, Any] | None = None
    if options.create_contact:
        if customer is None:
            # The contact's required customer link needs a target: the
            # caller opted out of customer creation without naming one.
            raise errors.ValidationError(
                "Lead conversion needs a customer for the new contact",
                field_errors=[
                    {
                        "field": "create_customer",
                        "message": "create the customer or pass customer_id",
                    }
                ],
            )
        contact = await create_document(
            engine,
            CONTACT,
            _drop_none(
                {
                    "contact_name": contact_name,
                    "customer": customer["id"],
                    "email": lead_email,
                    "phone": lead_phone,
                    "is_primary": True,
                }
            ),
        )

    if customer is None:
        raise errors.ValidationError(
            "Lead conversion needs a customer for the new opportunity",
            field_errors=[
                {
                    "field": "create_customer",
                    "message": "create the customer or pass customer_id",
                }
            ],
        )
    customer_id = customer["id"]
    opportunity = await create_document(
        engine,
        OPPORTUNITY,
        _drop_none(
            {
                "opportunity_name": options.opportunity_name
                or (f"{company} Opportunity" if company else f"{lead_name} Opportunity"),
                "customer": customer_id,
                "stage": "New",
                "expected_value": options.expected_value,
                "currency_code": options.currency_code or "USD",
                "expected_close_date": options.expected_close_date,
                "probability": options.probability,
            }
        ),
    )

    # First, because it refuses a lead that somebody changed in the meantime.
    stamped = await patch_document(
        engine, LEAD, lead_id, {"version": lead["version"], "status": "Qualified"}
    )
    await _link_created(
        engine,
        stamped,
        {
            "converted_customer": customer["id"] if customer is not None else None,
            "converted_contact": contact["id"] if contact is not None else None,
            "converted_opportunity": opportunity["id"],
        },
    )
    return ConvertLeadResponse(
        lead=ConvertedRef(id=stamped["id"], name=stamped["name"]),
        opportunity=ConvertedRef(id=opportunity["id"], name=opportunity["name"]),
        customer=(
            ConvertedRef(id=customer["id"], name=customer["name"]) if customer is not None else None
        ),
        contact=(
            ConvertedRef(id=contact["id"], name=contact["name"]) if contact is not None else None
        ),
    )


def _drop_none(values: dict[str, Any]) -> dict[str, Any]:
    """Drop unset optionals: ``null`` would keep a field empty instead of giving it its default."""
    return {key: value for key, value in values.items() if value is not None}


def _text_of(document: dict[str, Any], field: str) -> str:
    """Lead text value stripped, or empty when missing."""
    value = document.get(field)
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _ref_of(document: dict[str, Any], field: str) -> dict[str, str]:
    """Pointer into a 409 body: the converted document's id."""
    return {"id": str(document.get(field))}
