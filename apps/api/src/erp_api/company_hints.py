"""What the documents of a company will lack (issue #527).

``GET /api/v1/companies/{company_id}/hints`` feeds the note on the company form.
The address and the tax number are optional, so nothing here is an error.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from erp_core.countries import company_hints
from erp_core.deps import RequestContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.kernel.validation import COMPANY
from erp_core.permissions import require_permission
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from erp_api.ratelimit import require_rate_limit
from erp_api.resource.read import read_document

router = APIRouter(
    prefix="/api/v1/companies",
    tags=["companies"],
    dependencies=[Depends(require_rate_limit)],
)


class CompanyHintOut(BaseModel):
    """One hint: a catalog key and what its text names."""

    model_config = ConfigDict(extra="forbid")

    code: str
    params: dict[str, str] = Field(default_factory=dict)


class CompanyHintsOut(BaseModel):
    """The hints for one company; empty when nothing is missing."""

    model_config = ConfigDict(extra="forbid")

    hints: list[CompanyHintOut]


@router.get(
    "/{company_id}/hints",
    response_model=CompanyHintsOut,
    summary="What the documents of a company will lack",
    description=(
        "A missing address or tax number, and a tax number that the pack of the company's"
        " country finds malformed. Hints only: the company can be saved as it is."
    ),
    responses={
        403: {"description": "No read grant on companies."},
        404: {"description": "Unknown company in this tenant."},
    },
)
async def read_company_hints(
    company_id: UUID,
    ctx: Annotated[RequestContext, Depends(require_permission(COMPANY, "read"))],
    tx: TransactionContext,
    registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
) -> CompanyHintsOut:
    """Hints about one company, as it is stored."""
    engine = EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )
    company = await read_document(engine, COMPANY, company_id)
    found = await company_hints(company, services=engine.services, features=engine.features)
    return CompanyHintsOut(
        hints=[CompanyHintOut(code=hint.code, params=dict(hint.params)) for hint in found]
    )
