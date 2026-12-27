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

from typing import Annotated
from uuid import UUID

from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    get_engine_registries,
    permission_bundle,
)
from erp_core.sdk.http import repeat_safe
from erp_core.sdk.query import qualified, read_spec, record_clause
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
    registries: RegistriesContext,
) -> CustomerSummary:
    """Count the customers the caller may see, per status.

    The ``read`` grant is enforced by :func:`require_permission`; row
    visibility uses the same clause as the generic list endpoint (record
    rules, User Permissions, shares), so hidden rows never reach the counts.
    """
    tenant_id = UUID(ctx.tenant_id)
    engine = _engine(ctx, tx, registries)
    bundle, _select_list = await read_spec(tx, tenant_id, CUSTOMER)
    clause, values = await record_clause(
        engine,
        await permission_bundle(engine, CUSTOMER),
        bundle.spec,
        CUSTOMER,
        "read",
        offset=1,
        table_alias="c",
    )
    visible = f" AND {clause}" if clause is not None else ""
    rows = await tx.connection.fetch(
        f"SELECT c.status, COUNT(*) AS n FROM {qualified(bundle)} AS c"
        f" WHERE c.tenant_id = $1 AND c.deleted_at IS NULL{visible} GROUP BY c.status",
        tenant_id,
        *values,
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
@repeat_safe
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
