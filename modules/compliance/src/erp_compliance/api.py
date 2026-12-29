"""Compliance module API: exports and anonymization (issue #71, section 19).

Every route is Tenant Admin only: a full export reads the tenant's whole
database (the offboarding path -- record rules do not apply by design),
and anonymization irreversibly rewrites personal data. The Tenant Admin
role is the explicit compliance permission, checked by name on every
route and recorded on every job. Exports are requester-only: one admin
cannot list, run, download or delete a colleague's export.

Data-subject exports additionally permission-check through the single
read path, so a hidden or foreign-tenant record reads as 404 even for
an admin.

Exports run in two calls (create, then run), like the import/export
preview/run split: creation commits the job row, so progress polling and
cancellation see it while the run streams. Anonymization runs in two
calls as well (preview, then execute with the typed confirmation).
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    get_engine_registries,
    read_document,
)
from erp_core.sdk.http import problem_response
from erp_core.storage import (
    S3Settings,
    get_s3_client,
    presigned_get_url,
    s3_settings_from_env,
)
from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from erp_compliance import common, limits
from erp_compliance import tables as compliance_tables
from erp_compliance.anonymize import (
    AnonymizationCancelled,
    build_preview,
    describe_record,
    execute_run,
    files_left,
    sanitize_scope,
)
from erp_compliance.copies import modules_off
from erp_compliance.service import (
    ExportCancelled,
    run_full_export,
    run_subject_export,
)

__all__ = ["router"]

#: The explicit compliance permission: Tenant Admin, checked by name on
#: every compliance route (section 19). Tenant Admins cannot delegate it;
#: the member-facing data-subject read path stays permission-checked per
#: record instead.
_TENANT_ADMIN_ROLE: Final = "Tenant Admin"

#: Per-process cap on heavy compliance requests (export run, download,
#: anonymization execute). Beyond it the route answers 503 + Retry-After
#: immediately instead of queueing behind the engine pool, so one
#: tenant's burst cannot stall the API for the others. A threading
#: semaphore on purpose: ``asyncio`` primitives bind to the creating
#: event loop (and pytest gives every test a fresh one), while this
#: try-acquire never blocks and is loop-free.
_HEAVY_REQUESTS = threading.Semaphore(limits.MAX_CONCURRENT_REQUESTS)

#: How long a 503 asks the client to wait before retrying (seconds).
_RETRY_AFTER_SECONDS: Final = 5

router = APIRouter()


def _overloaded() -> JSONResponse:
    """503 + Retry-After when the per-process heavy-request cap is hit."""
    return problem_response(
        503,
        "overloaded",
        "Server busy, retry shortly",
        detail="Too many concurrent compliance requests; retry after a few seconds.",
        retry_after=_RETRY_AFTER_SECONDS,
        headers={"Retry-After": str(_RETRY_AFTER_SECONDS)},
    )


@asynccontextmanager
async def _heavy_slot() -> AsyncIterator[JSONResponse | None]:
    """One heavy-request slot, or the 503 answer when the cap is hit.

    Yields ``None`` while holding a slot (released afterwards), else the
    overload response to return directly.
    """
    if not _HEAVY_REQUESTS.acquire(blocking=False):
        yield _overloaded()
        return
    try:
        yield None
    finally:
        _HEAVY_REQUESTS.release()


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _require_compliance_permission(ctx: CurrentContext) -> None:
    """Gate every compliance route on the explicit compliance permission."""
    if _TENANT_ADMIN_ROLE not in ctx.roles:
        raise errors.PermissionDenied(
            "Compliance needs the Tenant Admin role (export and anonymization)"
        )


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


def compliance_store() -> tuple[Any, S3Settings]:
    """S3 client plus settings (overridable in tests, like attachments)."""
    settings = s3_settings_from_env()
    if not settings.endpoint_url or not settings.bucket:
        return None, settings
    return get_s3_client(settings), settings


ComplianceStore = Annotated[tuple[Any, S3Settings], Depends(compliance_store)]


# --------------------------------------------------------------------------
# Export shapes
# --------------------------------------------------------------------------

ExportKind = Literal["full", "subject"]


class ExportCreate(BaseModel):
    """Create an export job (runs on ``POST /exports/{id}/run``)."""

    model_config = ConfigDict(extra="forbid")

    kind: ExportKind
    entity: str | None = Field(default=None, min_length=1, max_length=300)
    document_id: UUID | None = None
    include_attachments: bool = True
    one_time_use: bool = False
    retention_days: int = Field(default=limits.DEFAULT_RETENTION_DAYS, ge=1, le=90)


def _export_params(body: ExportCreate) -> dict[str, Any]:
    """Validate the create body into the stored job params."""
    if body.kind == "subject" and (not body.entity or body.document_id is None):
        raise errors.ValidationError(
            "Subject exports need an entity and a document_id",
            field_errors=[{"field": "scope", "message": "entity and document_id are required"}],
        )
    if body.kind == "full" and (body.entity or body.document_id is not None):
        raise errors.ValidationError(
            "Full exports take no entity or document_id",
            field_errors=[{"field": "scope", "message": "a full export covers the tenant"}],
        )
    common.refuse_made_entity(body.entity or "")
    return {
        "entity": body.entity,
        "document_id": str(body.document_id) if body.document_id is not None else None,
        "include_attachments": body.include_attachments,
        "one_time_use": body.one_time_use,
        "retention_days": body.retention_days,
    }


async def _owned_export(
    connection: Any, tenant_id: UUID, user_id: UUID, job_id: UUID
) -> dict[str, Any]:
    """Fetch one export the caller owns (colleagues' jobs read as missing)."""
    try:
        job = await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if str(job.get("requested_by")) != str(user_id):
        raise errors.NotFound("Unknown export " + str(job_id))
    return job


@router.post(
    "/exports",
    status_code=201,
    summary="Create an export job (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "No record the caller may read (subject exports)."},
    },
)
async def create_export(
    body: ExportCreate, ctx: CurrentContext, tx: TransactionContext, registries: RegistriesContext
) -> dict[str, Any]:
    """Stage an export job; ``POST /exports/{id}/run`` executes it inline."""
    _require_compliance_permission(ctx)
    params = _export_params(body)
    if body.entity is not None and body.document_id is not None:
        # Ordered only for a record the run can read: the same read.
        await read_document(_engine(ctx, tx, registries), body.entity, body.document_id)
    return await compliance_tables.create_export_job(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        kind=body.kind,
        requested_by=UUID(ctx.user_id),
        params=params,
        expires_at=datetime.now(UTC) + timedelta(days=body.retention_days),
        max_downloads=1 if body.one_time_use else None,
    )


@router.get(
    "/exports",
    summary="List my export jobs (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_exports(ctx: CurrentContext, tx: TransactionContext) -> list[dict[str, Any]]:
    """Newest-first export jobs the caller requested (requester-only)."""
    _require_compliance_permission(ctx)
    return await compliance_tables.list_exports(
        tx.connection, tenant_id=UUID(ctx.tenant_id), requested_by=UUID(ctx.user_id)
    )


@router.get(
    "/exports/{job_id}",
    summary="Export job status and progress (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's or colleague's)."},
    },
)
async def get_export(ctx: CurrentContext, tx: TransactionContext, job_id: UUID) -> dict[str, Any]:
    """One export job: status, progress, manifest and integrity hashes."""
    _require_compliance_permission(ctx)
    return await _owned_export(tx.connection, UUID(ctx.tenant_id), UUID(ctx.user_id), job_id)


@router.post(
    "/exports/{job_id}/run",
    summary="Run an export job inline (Tenant Admin only)",
    response_model=None,
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's or colleague's)."},
        409: {"description": "The export was cancelled."},
        503: {"description": "Too many concurrent compliance requests; retry after 5 seconds."},
    },
)
async def run_export(
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: ComplianceStore,
    job_id: UUID,
) -> dict[str, Any] | JSONResponse:
    """Execute the job in the request: full exports stream a ZIP to S3."""
    _require_compliance_permission(ctx)
    async with _heavy_slot() as overloaded:
        if overloaded is not None:
            return overloaded
        engine = _engine(ctx, tx, registries)
        s3, s3_settings = store
        job = await _owned_export(tx.connection, engine.tenant_id, engine.user_id, job_id)
        params = job["params"] if isinstance(job.get("params"), dict) else {}
        try:
            if job["kind"] == "full":
                return await run_full_export(
                    engine,
                    job_id,
                    s3=s3,
                    s3_settings=s3_settings,
                    include_attachments=bool(params.get("include_attachments", True)),
                )
            subject = {
                "kind": "subject",
                "entity": str(params.get("entity") or ""),
                "document_id": str(params.get("document_id") or ""),
            }
            finished = await run_subject_export(
                engine,
                job_id,
                entity_key=subject["entity"],
                document_id=UUID(subject["document_id"]),
            )
            # Who the file is about, for the person handing it over.
            return {**finished, "record": await describe_record(engine, subject)}
        except ExportCancelled:
            return await compliance_tables.get_export(
                tx.connection, tenant_id=engine.tenant_id, job_id=job_id
            )


@router.post(
    "/exports/{job_id}/cancel",
    summary="Cancel an export job (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's or colleague's)."},
    },
)
async def cancel_export(
    ctx: CurrentContext, tx: TransactionContext, job_id: UUID
) -> dict[str, Any]:
    """Flag a running export for cancellation (checked between files)."""
    _require_compliance_permission(ctx)
    tenant_id = UUID(ctx.tenant_id)
    job = await _owned_export(tx.connection, tenant_id, UUID(ctx.user_id), job_id)
    if job["status"] == "queued":
        await common.write_job(tenant_id, "cancel_export", job_id=job_id)
    else:
        await common.write_job(tenant_id, "request_export_cancel", job_id=job_id)
    return await compliance_tables.get_export(tx.connection, tenant_id=tenant_id, job_id=job_id)


def _expiry_passed(expires_at: Any) -> bool:
    """Whether a download window has passed (naive datetimes are UTC)."""
    if isinstance(expires_at, str):
        return datetime.fromisoformat(expires_at) < datetime.now(UTC)
    if isinstance(expires_at, datetime):
        moment = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
        return moment < datetime.now(UTC)
    return False


@router.get(
    "/exports/{job_id}/download",
    summary="Download a finished export (Tenant Admin only)",
    response_model=None,
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown, expired or foreign export."},
        409: {"description": "The one-time link was already used."},
        503: {"description": "Too many concurrent compliance requests; retry after 5 seconds."},
    },
)
async def download_export(
    ctx: CurrentContext,
    tx: TransactionContext,
    store: ComplianceStore,
    job_id: UUID,
) -> dict[str, Any] | Response | JSONResponse:
    """Short-lived download: a presigned URL for ZIPs, bytes for subjects.

    One-time links claim a single download atomically: concurrent first
    uses serialize on the job row and every replay fails closed with 409.
    A losing replay only fails closed -- the winner's file and the minted
    URL stay usable until retention deletes them. (The minted presigned
    URL itself stays valid until its own short expiry; only the API link
    is single-use.)
    """
    _require_compliance_permission(ctx)
    async with _heavy_slot() as overloaded:
        if overloaded is not None:
            return overloaded
        tenant_id = UUID(ctx.tenant_id)
        try:
            row = await compliance_tables.get_export_for_download(
                tx.connection, tenant_id=tenant_id, job_id=job_id
            )
        except compliance_tables.ExportJobNotFound as exc:
            raise errors.NotFound("Unknown export " + str(job_id)) from exc
        if str(row.get("requested_by")) != str(ctx.user_id):
            raise errors.NotFound("Unknown export " + str(job_id))
        if row["status"] != "done":
            raise errors.NotFound("Unknown export " + str(job_id))
        if _expiry_passed(row["expires_at"]):
            await common.write_job(tenant_id, "mark_expired", job_id=job_id)
            raise errors.NotFound("Unknown export " + str(job_id))
        max_downloads = row["max_downloads"]
        if max_downloads is not None:
            # The claim commits through the side channel so the request
            # transaction never holds this row's lock: claiming here and
            # writing below in the same request used to deadlock, with the
            # request awaiting the side channel while it waited on the
            # request's own uncommitted claim.
            claimed = await common.write_job(tenant_id, "claim_download", job_id=job_id)
            if not claimed:
                # Only fail closed: retention (or an explicit delete)
                # removes the file, never a losing replay.
                raise errors.ConflictError("This one-time download link was already used")
        else:
            await common.write_job(tenant_id, "record_download", job_id=job_id)
        if row["storage_key"]:
            s3, s3_settings = store
            if s3 is None:
                raise errors.IntegrationError("Export storage is not configured")
            url = presigned_get_url(
                s3,
                s3_settings.bucket,
                str(row["storage_key"]),
                expires_in=limits.DOWNLOAD_URL_TTL_SECONDS,
                download_filename="justerp-export-" + str(job_id) + ".zip",
            )
            return {"url": url, "expires_in": limits.DOWNLOAD_URL_TTL_SECONDS}
        raw = row["result_data"]
        if raw is None:
            raise errors.NotFound("Unknown export " + str(job_id))
        return Response(
            content=bytes(raw),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="'
                + str(row["result_name"] or "export.json")
                + '"'
            },
        )


@router.delete(
    "/exports/{job_id}",
    summary="Delete an export file (Tenant Admin only)",
    response_model=None,
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's or colleague's)."},
        409: {"description": "The export is still running: cancel it first."},
        502: {"description": "Export storage is unreachable; nothing was forgotten."},
    },
)
async def delete_export(
    ctx: CurrentContext, tx: TransactionContext, store: ComplianceStore, job_id: UUID
) -> dict[str, Any] | JSONResponse:
    """Delete the stored file now (the job row stays as the audit trail).

    The storage key clears only when the object is really gone (or was
    already missing); a failed delete keeps the key and fails the request
    so the retention job can retry. Deleting a running export is refused:
    its finish would flip the row back to done with the file.
    """
    _require_compliance_permission(ctx)
    tenant_id = UUID(ctx.tenant_id)
    try:
        row = await compliance_tables.get_export_for_download(
            tx.connection, tenant_id=tenant_id, job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if str(row.get("requested_by")) != str(ctx.user_id):
        raise errors.NotFound("Unknown export " + str(job_id))
    if str(row.get("status")) in ("queued", "running"):
        raise errors.ConflictError(
            "Export " + str(job_id) + " is still running: cancel it before deleting"
        )
    s3, s3_settings = store
    if row["storage_key"] and s3 is not None:
        ok, error = await common.delete_key(s3, s3_settings.bucket, str(row["storage_key"]))
        if not ok:
            from erp_core.sdk.http import problem_response as _problem

            return _problem(
                502,
                "upstream_error",
                "Export storage is unreachable",
                detail="Export file could not be deleted, nothing was forgotten: " + str(error),
            )
    await common.write_job(tenant_id, "mark_expired", job_id=job_id)
    return await compliance_tables.get_export(tx.connection, tenant_id=tenant_id, job_id=job_id)


# --------------------------------------------------------------------------
# Anonymization shapes
# --------------------------------------------------------------------------

AnonymizationKind = Literal["document", "entity", "subject"]


class AnonymizationScope(BaseModel):
    """What to anonymize: one document, one entity's filtered set, or a subject."""

    model_config = ConfigDict(extra="forbid")

    kind: AnonymizationKind
    entity: str = Field(min_length=1, max_length=300)
    document_id: UUID | None = None
    filters: str | None = Field(default=None, min_length=1, max_length=10000)
    include_attachments: bool = False


class AnonymizationExecute(BaseModel):
    """Execute a previewed run: what was confirmed, and the typed phrase.

    ``scope`` is what the person saw when they confirmed. Anonymization cannot
    be undone, so an execute without it, or with one that is not the run's, is
    refused (409). Optional in the schema only: a required field would count
    as a breaking change of the merged contract.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    confirmation: str = Field(min_length=1, max_length=100)
    scope: AnonymizationScope | None = None


def _scope_params(body: AnonymizationScope) -> dict[str, Any]:
    """Validate the wizard scope (values stay in memory, never in storage)."""
    if body.kind in ("document", "subject") and body.document_id is None:
        raise errors.ValidationError(
            "Document and subject scopes need a document_id",
            field_errors=[{"field": "document_id", "message": "must be a UUID"}],
        )
    if body.kind == "entity" and body.document_id is not None:
        raise errors.ValidationError(
            "Entity scopes take filters, not a document_id",
            field_errors=[{"field": "document_id", "message": "must be absent for entity scopes"}],
        )
    scope: dict[str, Any] = {"kind": body.kind, "entity": body.entity}
    if body.document_id is not None:
        scope["document_id"] = str(body.document_id)
    if body.filters is not None:
        scope["filters"] = body.filters
    scope["include_attachments"] = body.include_attachments
    return scope


@router.post(
    "/anonymizations/preview",
    status_code=201,
    summary="Preview an anonymization (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def preview_anonymization(
    body: AnonymizationScope,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """Dry-run: counts per entity and field plus the confirmation token.

    Never writes personal data anywhere. Only the filter SHAPE is stored;
    values never touch a job or log row. The token (the run id) binds the
    later execute to this exact preview: changed datasets fail closed.
    """
    _require_compliance_permission(ctx)
    engine = _engine(ctx, tx, registries)
    scope = _scope_params(body)
    preview = await build_preview(engine, scope)
    run = await compliance_tables.create_run(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        requested_by=UUID(ctx.user_id),
        scope=sanitize_scope(scope),
        expires_at=datetime.now(UTC) + timedelta(minutes=limits.PREVIEW_TTL_MINUTES),
    )
    await compliance_tables.mark_run_preview(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        run_id=UUID(str(run["id"])),
        preview={**preview["counts"], **{k: preview[k] for k in ("ids", "kept_ids", "identity")}},
        preview_hash=preview["hash"],
        confirmation=preview["confirmation"],
    )
    stored = await compliance_tables.get_run(
        tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=UUID(str(run["id"]))
    )
    # The record's name is personal data: in the answer only, never stored.
    return {
        **stored,
        "record": await describe_record(engine, scope),
        "files_left": await files_left(engine),
        "entities_left_out": await common.entities_left_out(engine),
        "modules_off": await modules_off(engine),
    }


@router.post(
    "/anonymizations/execute",
    summary="Execute a previewed anonymization (Tenant Admin only)",
    response_model=None,
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's or colleague's)."},
        409: {"description": "Stale preview, expired preview, or cancelled run."},
        503: {"description": "Too many concurrent compliance requests; retry after 5 seconds."},
    },
)
async def execute_anonymization(
    body: AnonymizationExecute,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: ComplianceStore,
) -> dict[str, Any] | JSONResponse:
    """Irreversibly replace every previewed personal value (audited).

    Verifies the typed confirmation and re-hashes the dataset: anything
    the preview did not cover fails closed. Every executed entity appends
    an ``anonymization_log`` row (field names, never values).
    """
    _require_compliance_permission(ctx)
    async with _heavy_slot() as overloaded:
        if overloaded is not None:
            return overloaded
        engine = _engine(ctx, tx, registries)
        s3, s3_settings = store
        await _owned_run(tx.connection, UUID(ctx.tenant_id), UUID(ctx.user_id), body.run_id)
        try:
            return await execute_run(
                engine,
                body.run_id,
                confirmation=body.confirmation,
                confirmed=None if body.scope is None else _scope_params(body.scope),
                s3=s3,
                s3_settings=s3_settings,
            )
        except AnonymizationCancelled:
            return await compliance_tables.get_run(
                tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=body.run_id
            )


async def _owned_run(
    connection: Any, tenant_id: UUID, user_id: UUID, run_id: UUID
) -> dict[str, Any]:
    """Fetch one run the caller owns (colleagues' runs read as missing)."""
    try:
        run = await compliance_tables.get_run(connection, tenant_id=tenant_id, run_id=run_id)
    except compliance_tables.RunNotFound as exc:
        raise errors.NotFound("Unknown anonymization run " + str(run_id)) from exc
    if str(run.get("requested_by")) != str(user_id):
        raise errors.NotFound("Unknown anonymization run " + str(run_id))
    return run


@router.get(
    "/anonymizations",
    summary="List my anonymization runs (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_anonymizations(ctx: CurrentContext, tx: TransactionContext) -> list[dict[str, Any]]:
    """Newest-first anonymization runs the caller requested (requester-only)."""
    _require_compliance_permission(ctx)
    return await compliance_tables.list_runs(
        tx.connection, tenant_id=UUID(ctx.tenant_id), requested_by=UUID(ctx.user_id)
    )


@router.get(
    "/anonymizations/{run_id}",
    summary="Anonymization run status and result (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's or colleague's)."},
    },
)
async def get_anonymization(
    ctx: CurrentContext, tx: TransactionContext, run_id: UUID
) -> dict[str, Any]:
    """One run: preview counts, confirmation, result and audit trail."""
    _require_compliance_permission(ctx)
    return await _owned_run(tx.connection, UUID(ctx.tenant_id), UUID(ctx.user_id), run_id)


@router.post(
    "/anonymizations/{run_id}/cancel",
    summary="Cancel an anonymization run (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's or colleague's)."},
    },
)
async def cancel_anonymization(
    ctx: CurrentContext, tx: TransactionContext, run_id: UUID
) -> dict[str, Any]:
    """Flag a running anonymization for cancellation (checked per entity)."""
    _require_compliance_permission(ctx)
    tenant_id = UUID(ctx.tenant_id)
    run = await _owned_run(tx.connection, tenant_id, UUID(ctx.user_id), run_id)
    if run["status"] == "preview":
        await common.write_job(tenant_id, "cancel_run", run_id=run_id)
    else:
        await common.write_job(tenant_id, "request_run_cancel", run_id=run_id)
    return await compliance_tables.get_run(tx.connection, tenant_id=tenant_id, run_id=run_id)


@router.get(
    "/anonymizations/log/entries",
    summary="Anonymization audit log (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_anonymization_log(
    ctx: CurrentContext, tx: TransactionContext
) -> list[dict[str, Any]]:
    """Append-only audit of every execution (field names, never values)."""
    _require_compliance_permission(ctx)
    return await compliance_tables.list_log(tx.connection, tenant_id=UUID(ctx.tenant_id))
