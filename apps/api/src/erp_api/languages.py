"""Supported-language listing (issue #254 §1).

``GET /api/v1/meta/languages`` lists the kernel's supported languages
(code, endonym, direction, beta/pseudo flags) with the tenant's default
language, allowed list and the resolved language for the caller. The
sign-in page renders its switcher from the bundled static registry (no
network before auth); authenticated surfaces reconcile through this
endpoint. Catalogs themselves stay static assets, lazy-loaded per
language by the web app.
"""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.i18n.registry import (
    SUPPORTED_LANGUAGES,
    allowed_languages,
    negotiate_language,
    parse_accept_language,
)
from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.i18n import (
    fetch_string_overrides,
    fetch_tenant_language,
    fetch_user_language,
    resolve_request_language,
)
from erp_api.ratelimit import require_rate_limit

router = APIRouter(prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)])


class LanguageOut(BaseModel):
    """One supported language (issue #254 §1)."""

    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    english_name: str
    direction: str
    beta: bool = False
    pseudo: bool = False


class LanguageListOut(BaseModel):
    """Supported languages plus the tenant's settings and the resolution."""

    model_config = ConfigDict(extra="forbid")

    languages: list[LanguageOut]
    default_language: str | None
    allowed_languages: list[str]
    current: str


@router.get(
    "/languages",
    response_model=LanguageListOut,
    summary="List the supported languages",
    description=(
        "Kernel language registry with the tenant default language, the "
        "allowed-language restriction, and the resolved language for the "
        "caller (user, tenant default, Accept-Language, then English)."
    ),
    responses={401: {"description": "Missing or invalid token."}},
)
async def list_languages(
    request: Request, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """List supported languages with tenant settings and the resolution."""
    tenant_id = UUID(ctx.tenant_id)
    default, configured = await fetch_tenant_language(tx.connection, tenant_id=tenant_id)
    allowed = allowed_languages(configured)
    user_language: str | None = None
    try:
        user_language = await fetch_user_language(
            tx.connection, tenant_id=tenant_id, user_id=UUID(ctx.user_id)
        )
    except ValueError:
        user_language = None
    current = negotiate_language(
        [
            user_language or "",
            default or "",
            *parse_accept_language(request.headers.get("accept-language")),
        ],
        allowed=allowed,
    )
    payload = LanguageListOut(
        languages=[
            LanguageOut(
                code=entry.code,
                name=entry.name,
                english_name=entry.english_name,
                direction=entry.direction,
                beta=entry.beta,
                pseudo=entry.pseudo,
            )
            for entry in SUPPORTED_LANGUAGES
        ],
        default_language=default,
        allowed_languages=allowed,
        current=current,
    )
    return JSONResponse(
        content=payload.model_dump(mode="json"), headers={"Content-Language": current}
    )


class StringsOut(BaseModel):
    """Tenant string overrides for one language (issue #254 §4)."""

    model_config = ConfigDict(extra="forbid")

    language: str
    strings: dict[str, str]


@router.get(
    "/strings",
    response_model=StringsOut,
    summary="Show the tenant's string overrides for one language",
    description=(
        "Merged ``string_override`` values keyed by catalog key or metadata "
        "path for the requested language (requested, then base language). "
        "The web app layers these over the static catalogs so a tenant "
        "admin can override any string for their tenant only."
    ),
    responses={401: {"description": "Missing or invalid token."}},
)
async def read_strings(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    language: str | None = None,
) -> Response:
    """Return the tenant's winning override per string for a language."""
    tenant_id = UUID(ctx.tenant_id)
    try:
        user_id = UUID(ctx.user_id)
    except ValueError:
        user_id = None
    resolved = language or await resolve_request_language(
        tx.connection,
        tenant_id=tenant_id,
        user_id=user_id,
        accept_language=request.headers.get("accept-language"),
    )
    overrides = await fetch_string_overrides(
        tx.connection, tenant_id=tx.tenant_id, entity_key="", language=resolved
    )
    payload = StringsOut(language=resolved, strings=overrides)
    body = payload.model_dump(mode="json")
    etag = hashlib.sha256(
        json.dumps(body, sort_keys=True).encode(), usedforsecurity=False
    ).hexdigest()[:16]
    quoted = f'"{resolved}:{etag}"'
    if request.headers.get("if-none-match") == quoted:
        return Response(status_code=304, headers={"ETag": quoted})
    return JSONResponse(content=body, headers={"ETag": quoted, "Content-Language": resolved})
