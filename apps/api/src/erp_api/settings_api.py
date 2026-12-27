"""Per-tenant singleton settings documents (issue #37, ``ARCHITECTURE.md`` §20).

``GET /api/v1/settings/{entity}`` returns the tenant's document, creating
it from the field defaults on first read in the caller's transaction
(idempotent under concurrent first reads: ``INSERT ... ON CONFLICT DO
NOTHING`` on the ``(tenant_id)`` unique index of every singleton table,
then read the winner's row), and
``PATCH /api/v1/settings/{entity}`` updates it with optimistic locking
(``version``, 409 on conflict, same error shapes as the resource API).

Everything the resource API enforces applies: permissions and permlevels
(``read`` grant to GET, ``write`` grant to PATCH), record rules, value
validation against the compiled fields including custom fields, hooks,
naming, audit, outbox events (``created`` on the lazy creation, ``updated``
on change), the rate limit dependency, and tenant isolation. The timeline
and comments routes keep working on the singleton's document id.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.tax import configured_provider_code
from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

from erp_api.idempotency import (
    ANSWER_GONE_RESPONSE,
    IDEMPOTENCY_KEY_HEADER,
    claim_for_request,
    complete_for_request,
    replay_response,
)
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.common import _json_body
from erp_api.resource.emptying import NEEDS_VALUE_RESPONSE
from erp_api.resource.read import read_document
from erp_api.resource.replays import readable_replay, records_in
from erp_api.resource.write import ensure_settings_document, patch_document

router = APIRouter(
    prefix="/api/v1/settings", tags=["settings"], dependencies=[Depends(require_rate_limit)]
)


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


async def _with_effective_provider(
    document: dict[str, object],
    *,
    entity: str,
    engine: EngineHandle,
    registries: EngineRegistries,
    features: object,
) -> dict[str, object]:
    """Add the effective provider without turning it into an explicit choice."""
    if entity != "core.TaxSettings":
        return document
    document["effective_provider"] = await configured_provider_code(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        services=registries.services,
        features=features,
    )
    return document


@router.get(
    "/{entity}",
    responses={
        400: {"description": "Not a singleton entity"},
        404: {"description": "Unknown entity"},
    },
)
async def read_settings(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Read the tenant's singleton document, creating it from defaults on first read."""
    engine = _engine(ctx, tx, registries)
    document_id = await ensure_settings_document(engine, entity, right="read")
    document = await read_document(engine, entity, document_id)
    return JSONResponse(
        content=await _with_effective_provider(
            document,
            entity=entity,
            engine=engine,
            registries=registries,
            features=tx.features,
        )
    )


@router.patch(
    "/{entity}",
    responses={
        400: {"description": "Validation failed or version missing"},
        404: {"description": "Unknown entity"},
        409: {"description": "Stale version"},
        410: ANSWER_GONE_RESPONSE,
        422: NEEDS_VALUE_RESPONSE,
    },
)
async def patch_settings(
    entity: str,
    request: Request,
    *,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Patch the tenant's singleton document; the body must carry the current ``version``.

    A field that is not sent stays; ``null`` empties an optional one.
    Accepts ``Idempotency-Key`` like a change to any other document.
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    key, replay = await claim_for_request(request, ctx, tx, await request.body())
    engine = _engine(ctx, tx, registries)
    if replay is None:
        body = await _json_body(request)
        document_id = await ensure_settings_document(engine, entity, right="write")
        document = await patch_document(engine, entity, document_id, body)
        if key is not None:
            records = records_in(entity, document)
            await complete_for_request(
                tx, ctx, key, status_code=200, body=document, records=records
            )
    else:
        replay = await readable_replay(engine, entity, replay)
        document = replay.body
    answer = await _with_effective_provider(
        document,
        entity=entity,
        engine=engine,
        registries=registries,
        features=tx.features,
    )
    if replay is not None:
        return replay_response(replace(replay, body=answer))
    return JSONResponse(content=answer)
