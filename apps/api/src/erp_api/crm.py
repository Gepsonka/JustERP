"""CRM module API routes: the ``/api/v1/m/crm`` example (issue #32).

``router`` holds the module's custom endpoints; :class:`CrmModule`
registers it through ``ctx.routers.add`` like any third-party module
(``ARCHITECTURE.md`` §9.4, §10.6). The API mounts it under
``/api/v1/m/crm`` with the router-level auth, tenant, rate-limit and
enablement guard, so the routes below only declare their own grant.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from erp_core.deps import RequestContext, TransactionContext
from erp_core.filters import compile_filter, compile_to_sql
from erp_core.modules.registration import Module, RegistrationContext
from erp_core.permissions import PermissionStore, record_filter, require_permission
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from erp_api.resource.common import _filter_fields, _offset_placeholders, _split_table
from erp_api.resource.compiled import _read_spec

CUSTOMER = "crm.Customer"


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
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    params: list[Any] = [tenant_id]
    if node is not None:
        # Same compilation as ``compiled._record_clause``: hidden rows are
        # excluded before aggregation, not after.
        predicate = compile_filter(node, fields=_filter_fields(bundle.spec))
        if predicate is not None:
            sql, bound = compile_to_sql(predicate)
            clauses.append(f"({_offset_placeholders(sql, len(params))})")
            params.extend(bound.values())
    schema, table = _split_table(bundle.entity.table)
    rows = await tx.connection.fetch(
        f'SELECT status, COUNT(*) AS n FROM "{schema}"."{table}"'
        f" WHERE {' AND '.join(clauses)} GROUP BY status",
        *params,
    )
    counts = {str(row["status"]): int(row["n"]) for row in rows}
    return CustomerSummary(counts=counts, total=sum(counts.values()))


class CrmModule(Module):
    """First-party CRM module: registers the CRM API routers."""

    name = "crm"

    def register(self, ctx: RegistrationContext) -> None:
        """Collect the CRM routers for mounting under ``/api/v1/m/crm``."""
        ctx.routers.add(router)
