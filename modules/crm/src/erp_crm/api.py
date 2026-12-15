"""CRM module API routers (issue #47).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/crm`` with the router-level auth, tenant, rate-limit and
enablement guard, so the routes below only declare their own grant
(``ARCHITECTURE.md`` §9.4, §10.6).

Endpoints:

- ``GET /summary``: customer counts by status for the caller's tenant.
- ``POST /leads/{id}/convert``: convert a lead to an opportunity
  (optionally plus a customer and a contact) through the single write
  path — every write goes through the generic engine services
  (``create_document``/``patch_document``), so grants, validation,
  audit and the outbox behave exactly like the generic API.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.common import _filter_fields, _offset_placeholders, _split_table
from erp_api.resource.compiled import EngineHandle, _read_spec
from erp_api.resource.read import read_document
from erp_api.resource.write import create_document, patch_document
from erp_core import errors
from erp_core.deps import RequestContext, TransactionContext
from erp_core.filters import compile_filter, compile_to_sql
from erp_core.permissions import (
    PermissionStore,
    can,
    forbidden,
    record_filter,
    require_permission,
)
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

CUSTOMER = "crm.Customer"
CONTACT = "crm.Contact"
LEAD = "crm.Lead"
OPPORTUNITY = "crm.Opportunity"

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


class CustomerSummary(BaseModel):
    """Customer counts by status for the caller's tenant."""

    counts: dict[str, int] = Field(description="Documents per status value")
    total: int = Field(description="Documents visible to the caller across all statuses")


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


router = APIRouter()


@router.get(
    "/summary",
    response_model=CustomerSummary,
    summary="Customer counts by status",
    operation_id="crm_customer_summary",
)
async def customer_summary(
    ctx: Annotated[RequestContext, Depends(require_permission(CUSTOMER, "read"))],
    tx: TransactionContext,
) -> CustomerSummary:
    """Count visible customers per status (tenant-scoped, record rules apply).

    The ``read`` grant is enforced by :func:`require_permission`; row
    visibility uses the same record-rule compilation as the generic list
    endpoint, so hidden rows never reach the counts.
    """
    tenant_id = UUID(ctx.tenant_id)
    bundle, _select_list = await _read_spec(tx, tenant_id, CUSTOMER)
    grants = await PermissionStore().for_entity(
        tx.connection, tenant_id=tenant_id, entity_key=CUSTOMER
    )
    node = record_filter(
        grants,
        roles=ctx.roles,
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        entity_key=CUSTOMER,
        right="read",
    )
    clauses = ["c.deleted_at IS NULL"]
    params: list[Any] = [tenant_id]
    if node is not None:
        # Same compilation as ``compiled._record_clause``: hidden rows are
        # excluded before aggregation, not after.
        predicate = compile_filter(node, fields=_filter_fields(bundle.spec), tenant_id=tenant_id)
        if predicate is not None:
            sql, bound = compile_to_sql(predicate)
            clauses.append(f"({_offset_placeholders(sql, len(params))})")
            params.extend(bound.values())
    schema, table = _split_table(bundle.entity.table)
    rows = await tx.connection.fetch(
        f'SELECT c.status, COUNT(*) AS n FROM "{schema}"."{table}" c'
        f" WHERE c.tenant_id = $1 AND {' AND '.join(clauses)} GROUP BY c.status",
        *params,
    )
    counts = {str(row["status"]): int(row["n"]) for row in rows}
    return CustomerSummary(counts=counts, total=sum(counts.values()))


@router.post(
    "/leads/{lead_id}/convert",
    response_model=ConvertLeadResponse,
    status_code=201,
    summary="Convert a lead to an opportunity",
    operation_id="crm_lead_convert",
    responses={
        400: {"description": "Bad conversion options"},
        403: {"description": "No read grant on leads, or no write grant on this lead"},
        404: {"description": "Unknown lead in this tenant"},
        409: {"description": "Lead already converted"},
    },
)
async def convert_lead(
    lead_id: UUID,
    body: ConvertLeadRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(LEAD, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> ConvertLeadResponse:
    """Convert one lead to an opportunity (idempotent, audited, tenant-scoped).

    The ``read`` grant on leads gates the route; the lead itself loads
    through the generic read (record rules apply, so another tenant's
    lead reads as 404), and the caller's ``write`` grant is judged against
    the loaded document — a Sales User with an owner-only write grant
    converts only their own leads (403 otherwise). Every write runs
    through the single write path, so per-entity ``create`` grants,
    validation, the audit trail and the outbox apply unchanged.
    """
    engine = _engine(ctx, tx, registries)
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

    write_bundle = await PermissionStore().for_entity(
        tx.connection, tenant_id=engine.tenant_id, entity_key=LEAD
    )
    if not can(
        write_bundle,
        roles=ctx.roles,
        user_id=ctx.user_id,
        entity_key=LEAD,
        right="write",
        doc=lead,
    ):
        raise forbidden(LEAD, "write")

    company = _text_of(lead, "company")
    lead_name = _text_of(lead, "lead_name") or lead["name"]
    customer_name = body.customer_name or company or lead_name
    contact_name = body.contact_name or lead_name

    lead_email = lead.get("email")
    lead_phone = lead.get("phone")

    customer: dict[str, Any] | None = None
    if body.create_customer:
        if body.customer_id is not None:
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
    elif body.customer_id is not None:
        # Link the existing customer (tenant-scoped read: another
        # tenant's customer reads as 404, like every other lookup).
        customer = await read_document(engine, CUSTOMER, body.customer_id)

    contact: dict[str, Any] | None = None
    if body.create_contact:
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
                "opportunity_name": body.opportunity_name
                or (f"{company} Opportunity" if company else f"{lead_name} Opportunity"),
                "customer": customer_id,
                "stage": "New",
                "expected_value": body.expected_value,
                "currency_code": body.currency_code or "USD",
                "expected_close_date": body.expected_close_date,
                "probability": body.probability,
            }
        ),
    )

    stamped = await patch_document(
        engine,
        LEAD,
        lead_id,
        {
            "version": lead["version"],
            "status": "Qualified",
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
    """Drop unset optionals: the write model rejects explicit nulls."""
    return {key: value for key, value in values.items() if value is not None}


def _text_of(document: dict[str, Any], field: str) -> str:
    """Lead text value stripped, or empty when missing."""
    value = document.get(field)
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _ref_of(document: dict[str, Any], field: str) -> dict[str, str]:
    """Pointer into a 409 body: the converted document's id."""
    return {"id": str(document.get(field))}
