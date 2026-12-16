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

from typing import Annotated, Any
from uuid import UUID

from erp_core.deps import RequestContext, TransactionContext
from erp_core.filters import compile_filter, compile_to_sql
from erp_core.permissions import PermissionStore, record_filter, require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries
from erp_core.sdk.query import filter_fields, offset_placeholders, read_spec, split_table
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from erp_crm.conversion import (
    CUSTOMER,
    LEAD,
    ConvertLeadRequest,
    ConvertLeadResponse,
    convert_lead_documents,
)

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
    bundle, _select_list = await read_spec(tx, tenant_id, CUSTOMER)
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
        predicate = compile_filter(node, fields=filter_fields(bundle.spec), tenant_id=tenant_id)
        if predicate is not None:
            sql, bound = compile_to_sql(predicate)
            clauses.append(f"({offset_placeholders(sql, len(params))})")
            params.extend(bound.values())
    schema, table = split_table(bundle.entity.table)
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
    return await convert_lead_documents(_engine(ctx, tx, registries), lead_id, body)
