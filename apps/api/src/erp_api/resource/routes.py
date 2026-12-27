"""HTTP routes for the generic resource API."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext, allow_service_accounts
from erp_core.engine import EngineHandle
from erp_core.kernel.stored_answers import record_name
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel

from erp_api.http_cache import (
    apply_if_match,
    entity_etag,
    is_not_modified,
    list_etag,
    parse_if_match,
)
from erp_api.idempotency import (
    ANSWER_GONE_RESPONSE,
    IDEMPOTENCY_KEY_HEADER,
    claim_for_request,
    complete_for_request,
    replay_response,
)
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.aggregate import aggregate_documents
from erp_api.resource.attachments import (
    AttachmentStore,
    delete_attachment,
    download_attachment,
    finalize_attachment_upload,
    list_attachments,
    request_attachment_upload,
)
from erp_api.resource.bulk import BULK_MAX_ITEMS, bulk_write
from erp_api.resource.comments import (
    create_comment,
    delete_comment,
    list_comments,
    list_mentionable,
    patch_comment,
)
from erp_api.resource.common import _LIST_LIMIT_DEFAULT, _SEARCH_LIMIT_DEFAULT, _json_body
from erp_api.resource.emptying import NEEDS_VALUE_RESPONSE
from erp_api.resource.lifecycle import (
    amend_document,
    cancel_document,
    delete_document,
    run_workflow_transition,
    submit_document,
)
from erp_api.resource.read import (
    document_rights,
    list_ancestor_documents,
    list_child_documents,
    list_documents,
    read_document,
    search_documents,
)
from erp_api.resource.replays import (
    COMMENT_ENTITY,
    readable_replay,
    records_in,
    require_kept,
    require_readable_documents,
    saying_it_went_through,
)
from erp_api.resource.timeline import read_timeline
from erp_api.resource.write import (
    create_document,
    patch_document,
    reject_singleton_resource,
)
from erp_api.text_input import checks_its_items, refuse_unstorable_value

router = APIRouter(
    prefix="/api/v1/resource", tags=["resource"], dependencies=[Depends(require_rate_limit)]
)


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------
def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


@router.get(
    "/{entity}",
    responses={
        400: {"description": "Bad filter, fields, order_by, limit or cursor"},
        404: {"description": "Unknown entity"},
    },
)
@allow_service_accounts
async def list_resources(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    filters: str | None = None,
    fields: str | None = None,
    order_by: str | None = None,
    limit: int = _LIST_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> Response:
    """List documents with filter DSL and keyset pagination (§12)."""
    engine = _engine(ctx, tx, registries)
    await reject_singleton_resource(engine, entity)
    result = await list_documents(
        engine,
        entity,
        filters=filters,
        fields=fields,
        order_by=order_by,
        limit=limit,
        cursor=cursor,
    )
    etag = list_etag(result)
    if is_not_modified(request, etag):
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(content=result, headers={"ETag": etag})


@router.post(
    "/{entity}",
    status_code=201,
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity"},
        410: ANSWER_GONE_RESPONSE,
        422: {"description": "Idempotency key reused with a different body"},
    },
)
@allow_service_accounts
async def create_resource(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Create a document through the §11 lifecycle (201 with the document).

    Accepts ``Idempotency-Key`` (issue #104): a replay with the same key
    and body returns the original response with ``Idempotent-Replay``.
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    raw = await request.body()
    key, replay = await claim_for_request(request, ctx, tx, raw)
    engine = _engine(ctx, tx, registries)
    if replay is not None:
        return replay_response(await readable_replay(engine, entity, replay))
    body = await _json_body(request)
    await reject_singleton_resource(engine, entity)
    document = await create_document(engine, entity, body)
    if key is not None:
        records = records_in(entity, document)
        await complete_for_request(tx, ctx, key, status_code=201, body=document, records=records)
    return JSONResponse(status_code=201, content=document)


@router.post(
    "/{entity}/bulk",
    responses={
        400: {"description": "Bad mode, too many items, or an item failed (atomic)"},
        410: ANSWER_GONE_RESPONSE,
        422: {"description": "Idempotency key reused with a different body"},
        404: {"description": "Unknown entity"},
        409: {"description": "An item is stale or conflicts (atomic)"},
    },
)
@allow_service_accounts
@checks_its_items
async def bulk_resources(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    atomic: bool = True,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Create or update up to 200 documents in one request (§12).

    Body: ``{"mode": "create"|"update", "items": [...]}``; update
    items carry their ``id`` and current ``version``. ``?atomic=false``
    returns per-item results (207 when some items fail) instead of
    rolling everything back. Accepts ``Idempotency-Key`` (issue #104).
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    raw = await request.body()
    key, replay = await claim_for_request(request, ctx, tx, raw)
    engine = _engine(ctx, tx, registries)
    if replay is not None:
        return replay_response(await readable_replay(engine, entity, replay))
    body = await _json_body(request)
    refuse_unstorable_value({name: value for name, value in body.items() if name != "items"})
    mode = body.get("mode")
    items = body.get("items")
    if not isinstance(mode, str) or not isinstance(items, list):
        raise errors.ValidationError(
            f'Invalid {entity} bulk body: expected {{"mode": "create"|"update", "items": [...]}}',
            field_errors=[
                {"field": "mode", "message": "expected 'create' or 'update'"},
                {"field": "items", "message": f"expected a list of at most {BULK_MAX_ITEMS} items"},
            ],
        )
    await reject_singleton_resource(engine, entity)
    status, result = await bulk_write(engine, entity, mode, items, atomic=atomic)
    if key is not None:
        records = records_in(entity, result)
        await complete_for_request(tx, ctx, key, status_code=status, body=result, records=records)
    return JSONResponse(status_code=status, content=result)


@router.get(
    "/{entity}/search",
    responses={
        400: {"description": "Bad q, filters, limit or unknown entity"},
        404: {"description": "Unknown entity"},
    },
)
@allow_service_accounts
async def search_resources(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    q: str = "",
    limit: int = _SEARCH_LIMIT_DEFAULT,
    filters: str | None = None,
) -> JSONResponse:
    """Autocomplete search over an entity's search_fields (§12)."""
    engine = _engine(ctx, tx, registries)
    await reject_singleton_resource(engine, entity)
    result = await search_documents(engine, entity, q=q, limit=limit, filters=filters)
    return JSONResponse(content=result)


@router.get(
    "/{entity}/aggregate",
    responses={
        400: {"description": "Bad group_by, measure, field, bucket, limit or filters"},
        404: {"description": "Unknown entity"},
    },
)
@allow_service_accounts
async def aggregate_resources(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    group_by: str,
    measure: str = "count",
    field: str | None = None,
    bucket: str | None = None,
    limit: int = 10,
    filters: str | None = None,
) -> JSONResponse:
    """Group an entity's visible rows and reduce each group (§12, issue #178)."""
    result = await aggregate_documents(
        _engine(ctx, tx, registries),
        entity,
        group_by=group_by,
        measure=measure,
        field=field,
        bucket=bucket,
        limit=limit,
        filters=filters,
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}",
    responses={
        400: {"description": "Bad fields selection"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def get_resource(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    fields: str | None = None,
) -> Response:
    """Read one document by id (404 when missing, deleted or foreign).

    ``?fields=a,b`` projects the document like the list endpoint (issue
    #104); the response carries ``ETag: "<version>"`` and answers ``304``
    on ``If-None-Match``.
    """
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    document = await read_document(_engine(ctx, tx, registries), entity, wanted, fields=fields)
    etag = entity_etag(int(document["version"]))
    if is_not_modified(request, etag):
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(content=document, headers={"ETag": etag})


class DocumentRights(BaseModel):
    """What the caller may do with one document."""

    write: bool
    read_only_fields: list[str]
    """Fields the caller reads but may not change, by their level; a column of a
    table field as ``lines.rate``."""


@router.get(
    "/{entity}/{document_id}/rights",
    responses={404: {"description": "Unknown entity or document"}},
)
async def get_resource_rights(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> DocumentRights:
    """Whether the caller may change this document, and which fields not (issue #538).

    The API answers as the document's PATCH would: by roles, shares and record
    rules. The state of a document can forbid a change all the same.
    """
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    rights = await document_rights(_engine(ctx, tx, registries), entity, wanted)
    return DocumentRights(write=rights.write, read_only_fields=rights.read_only_fields)


@router.get(
    "/{entity}/{document_id}/children",
    responses={
        400: {"description": "Not a tree entity or bad paging"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def list_resource_children(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    fields: str | None = None,
    order_by: str | None = None,
    limit: int = _LIST_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> JSONResponse:
    """List the direct children of one tree document (issue #263, §12)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await list_child_documents(
        _engine(ctx, tx, registries),
        entity,
        wanted,
        fields=fields,
        order_by=order_by,
        limit=limit,
        cursor=cursor,
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}/ancestors",
    responses={
        400: {"description": "Not a tree entity"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def list_resource_ancestors(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """List the path from one tree document to the root, root-first (issue #263)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await list_ancestor_documents(_engine(ctx, tx, registries), entity, wanted)
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}/timeline",
    responses={
        400: {"description": "Bad limit or cursor"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def get_timeline(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    limit: int = 50,
    cursor: str | None = None,
) -> JSONResponse:
    """Document history: versions and lifecycle transitions, newest first (§19)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await read_timeline(
        _engine(ctx, tx, registries), entity, wanted, limit=limit, cursor=cursor
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}/comments",
    responses={
        400: {"description": "Bad limit or cursor"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def list_resource_comments(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    limit: int = 50,
    cursor: str | None = None,
) -> JSONResponse:
    """A document's comments, newest first (§20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await list_comments(
        _engine(ctx, tx, registries), entity, wanted, limit=limit, cursor=cursor
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}/mentionable",
    responses={
        400: {"description": "Bad q or limit"},
        404: {"description": "Unknown entity or document"},
    },
)
async def list_resource_mentionable(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    q: str | None = None,
    limit: int = 20,
) -> JSONResponse:
    """Tenant members who may read the document, for @mentions (§20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await list_mentionable(_engine(ctx, tx, registries), entity, wanted, q=q, limit=limit)
    return JSONResponse(content=result)


@router.post(
    "/{entity}/{document_id}/comments",
    status_code=201,
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity or document"},
        410: ANSWER_GONE_RESPONSE,
        422: {"description": "Idempotency key reused with a different body"},
    },
)
@allow_service_accounts
async def create_resource_comment(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Comment on a document; the author comes from the token (§20).

    Accepts ``Idempotency-Key`` (issue #104).
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    raw = await request.body()
    key, replay = await claim_for_request(request, ctx, tx, raw)
    engine = _engine(ctx, tx, registries)
    if replay is not None:
        with saying_it_went_through():
            await require_readable_documents(engine, entity, [wanted])
        await require_kept(engine, replay)
        return replay_response(replay)
    body = await _json_body(request)
    document = await create_comment(engine, entity, wanted, body)
    if key is not None:
        records = [record_name(entity, wanted), record_name(COMMENT_ENTITY, document["id"])]
        await complete_for_request(tx, ctx, key, status_code=201, body=document, records=records)
    return JSONResponse(status_code=201, content=document)


@router.patch(
    "/{entity}/{document_id}/comments/{comment_id}",
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity, document or comment"},
    },
)
@allow_service_accounts
async def patch_resource_comment(
    entity: str,
    document_id: str,
    comment_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Edit a comment; only the author may edit (§20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    try:
        comment_wanted = UUID(comment_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown comment {comment_id!r} on {entity} {document_id}") from exc
    body = await _json_body(request)
    document = await patch_comment(
        _engine(ctx, tx, registries), entity, wanted, comment_wanted, body
    )
    return JSONResponse(content=document)


@router.delete(
    "/{entity}/{document_id}/comments/{comment_id}",
    responses={
        404: {"description": "Unknown entity, document or comment"},
    },
)
@allow_service_accounts
async def delete_resource_comment(
    entity: str,
    document_id: str,
    comment_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Soft-delete a comment; the author or a Tenant Admin may delete (§20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    try:
        comment_wanted = UUID(comment_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown comment {comment_id!r} on {entity} {document_id}") from exc
    await delete_comment(_engine(ctx, tx, registries), entity, wanted, comment_wanted)
    return Response(status_code=204)


@router.post(
    "/{entity}/{document_id}/actions/{action}",
    responses={
        400: {"description": "Wrong state, non-submittable entity or bad version"},
        410: ANSWER_GONE_RESPONSE,
        422: {"description": "Idempotency key reused with a different body"},
        404: {"description": "Unknown entity, document or action"},
        409: {"description": "Stale version or name clash on amend"},
    },
)
@allow_service_accounts
async def run_lifecycle_action(
    entity: str,
    document_id: str,
    action: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Run a lifecycle action: ``submit``, ``cancel``, ``amend`` (§11) or a
    workflow transition (§16).

    Workflow transitions match by transition name; they check the caller's
    roles, the optimistic lock, the state, the condition and
    ``require_comment``.
    Accepts ``Idempotency-Key`` (issue #104): redelivering a ``submit`` after
    a timeout replays instead of double-submitting.
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    raw = await request.body()
    key, replay = await claim_for_request(request, ctx, tx, raw)
    engine = _engine(ctx, tx, registries)
    if replay is not None:
        return replay_response(await readable_replay(engine, entity, replay))
    body = await _json_body(request)
    if action == "submit":
        document = await submit_document(engine, entity, wanted, body)
    elif action == "cancel":
        document = await cancel_document(engine, entity, wanted, body)
    elif action == "amend":
        document = await amend_document(engine, entity, wanted, body)
    else:
        document = await run_workflow_transition(engine, entity, wanted, action, body)
    if key is not None:
        records = records_in(entity, document)
        await complete_for_request(tx, ctx, key, status_code=200, body=document, records=records)
    return JSONResponse(content=document)


@router.delete(
    "/{entity}/{document_id}",
    responses={
        400: {"description": "Missing version or submitted document"},
        404: {"description": "Unknown entity or document"},
        409: {"description": "Stale version"},
    },
)
@allow_service_accounts
async def delete_resource(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Delete a draft outright (204) or soft-delete a cancelled document (§11)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    await reject_singleton_resource(engine, entity)
    result = await delete_document(engine, entity, wanted, body)
    if result is None:
        return Response(status_code=204)
    return JSONResponse(content=result)


@router.patch(
    "/{entity}/{document_id}",
    responses={
        400: {"description": "Validation failed or version missing"},
        404: {"description": "Unknown entity or document"},
        409: {"description": "Stale version or non-editable document"},
        410: ANSWER_GONE_RESPONSE,
        422: NEEDS_VALUE_RESPONSE,
    },
)
@allow_service_accounts
async def patch_resource(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> JSONResponse:
    """Patch a document; the body must carry the current ``version`` (§11).

    A field that is not sent stays as it is; ``null`` empties an optional
    field, also in a table row, and its default does not come back.

    ``If-Match"`` is accepted as an alias for the body ``version`` (issue
    #104): a lone ``If-Match: "3"`` guards the write, and when both are
    present they must agree. The response carries the new ``ETag``.

    Accepts ``Idempotency-Key`` (issue #421): a repeated change gets the
    answer of the first one, not a 409 about the version it made itself.
    """
    del idempotency_key  # documented via OpenAPI; read from headers in claim
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    # A version in the header is as much of the change as one in the body.
    raw = await request.body() + (if_match or "").encode()
    key, replay = await claim_for_request(request, ctx, tx, raw)
    engine = _engine(ctx, tx, registries)
    if replay is not None:
        shown = await readable_replay(engine, entity, replay)
        return _changed(shown.body, replay_response(shown))
    body = await _json_body(request)
    body = apply_if_match(body, parse_if_match(if_match))
    document = await patch_document(engine, entity, wanted, body)
    if key is not None:
        records = records_in(entity, document)
        await complete_for_request(tx, ctx, key, status_code=200, body=document, records=records)
    return _changed(document, JSONResponse(content=document))


def _changed(document: dict[str, Any], response: JSONResponse) -> JSONResponse:
    """The answer to a change, with the ``ETag`` of the version it made."""
    response.headers["ETag"] = entity_etag(int(document["version"]))
    return response


def _attachment_id_or_404(entity: str, attachment_id: str) -> UUID:
    """Parse an attachment id; malformed ids read as 404 (no existence leak)."""
    try:
        return UUID(attachment_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown attachment {attachment_id!r} on {entity}") from exc


@router.post(
    "/{entity}/attachments/uploads",
    status_code=201,
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity"},
    },
)
@allow_service_accounts
async def request_parentless_attachment_upload(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: AttachmentStore,
) -> JSONResponse:
    """Start an upload for a document being created (§20).

    Returns a ``pending`` attachment id plus a presigned PUT; the document
    write claims the id, and unclaimed rows are purged after the TTL.
    """
    body = await _json_body(request)
    result = await request_attachment_upload(
        _engine(ctx, tx, registries), entity, None, body, store=store
    )
    return JSONResponse(status_code=201, content=result)


@router.post(
    "/{entity}/{document_id}/attachments/uploads",
    status_code=201,
    responses={
        400: {"description": "Validation failed"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def request_document_attachment_upload(
    entity: str,
    document_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: AttachmentStore,
) -> JSONResponse:
    """Start an upload on an existing document (needs write; §20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    body = await _json_body(request)
    result = await request_attachment_upload(
        _engine(ctx, tx, registries), entity, wanted, body, store=store
    )
    return JSONResponse(status_code=201, content=result)


@router.post(
    "/{entity}/attachments/{attachment_id}/finalize",
    responses={
        400: {"description": "Validation failed or missing object"},
        404: {"description": "Unknown entity or attachment"},
    },
)
@allow_service_accounts
async def finalize_document_attachment_upload(
    entity: str,
    attachment_id: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: AttachmentStore,
) -> JSONResponse:
    """Verify the stored object and mark the upload ``attached`` (§20)."""
    wanted = _attachment_id_or_404(entity, attachment_id)
    # The checksum is optional, so an empty body finalizes as-is.
    body = await _json_body(request) if await request.body() else {}
    result = await finalize_attachment_upload(
        _engine(ctx, tx, registries), entity, wanted, body, store=store
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/{document_id}/attachments",
    responses={
        400: {"description": "Bad limit"},
        404: {"description": "Unknown entity or document"},
    },
)
@allow_service_accounts
async def list_document_attachments(
    entity: str,
    document_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: AttachmentStore,
    field_name: str | None = None,
    limit: int = 100,
) -> JSONResponse:
    """A document's attached files with fresh download URLs (§20)."""
    try:
        wanted = UUID(document_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity} document {document_id!r}") from exc
    result = await list_attachments(
        _engine(ctx, tx, registries),
        entity,
        wanted,
        store=store,
        field_name=field_name,
        limit=limit,
    )
    return JSONResponse(content=result)


@router.get(
    "/{entity}/attachments/{attachment_id}",
    responses={
        404: {"description": "Unknown entity or attachment"},
    },
)
@allow_service_accounts
async def read_document_attachment(
    entity: str,
    attachment_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: AttachmentStore,
) -> JSONResponse:
    """One attachment with a fresh download URL (needs read; §20)."""
    wanted = _attachment_id_or_404(entity, attachment_id)
    result = await download_attachment(_engine(ctx, tx, registries), entity, wanted, store=store)
    return JSONResponse(content=result)


@router.delete(
    "/{entity}/attachments/{attachment_id}",
    responses={
        404: {"description": "Unknown entity or attachment"},
    },
)
@allow_service_accounts
async def remove_document_attachment(
    entity: str,
    attachment_id: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Soft-delete one attachment; the parent must be writable (§20)."""
    wanted = _attachment_id_or_404(entity, attachment_id)
    await delete_attachment(_engine(ctx, tx, registries), entity, wanted)
    return Response(status_code=204)
