"""Compliance module API: exports and anonymization (issue #71, section 19).

Every route is Tenant Admin only: a full export reads the tenant's whole
database (the offboarding path -- record rules do not apply by design),
and anonymization irreversibly rewrites personal data. Data-subject
exports additionally permission-check through the single read path, so a
hidden or foreign-tenant record reads as 404 even for an admin.

Exports run in two calls (create, then run), like the import/export
preview/run split: creation commits the job row, so progress polling and
cancellation see it while the run streams. Anonymization runs in two
calls as well (preview, then execute with the typed confirmation).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final
from uuid import UUID

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.compiled import EngineHandle
from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.storage import S3Settings, get_s3_client, s3_settings_from_env
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from erp_compliance import tables as compliance_tables
from erp_compliance.anonymize import (
    AnonymizationCancelled,
    build_preview,
    execute_run,
)
from erp_compliance.service import (
    DEFAULT_RETENTION_DAYS,
    DOWNLOAD_URL_TTL_SECONDS,
    ExportCancelled,
    export_storage_key,
    run_full_export,
    run_subject_export,
)

__all__ = ["router"]

_ADMIN_ROLE: Final = "Tenant Admin"

router = APIRouter()

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _require_admin(ctx: CurrentContext) -> None:
    """Tenant Admin only (the explicit compliance permission, section 19)."""
    if _ADMIN_ROLE not in ctx.roles:
        raise errors.PermissionDenied(
            "Compliance needs the Tenant Admin role (export and anonymization)"
        )


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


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


class ExportCreate(BaseModel):
    """Create an export job (runs on ``POST /exports/{id}/run``)."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=20)
    entity: str | None = Field(default=None, min_length=1, max_length=300)
    document_id: UUID | None = None
    include_attachments: bool = True
    one_time_use: bool = False
    retention_days: int = Field(default=DEFAULT_RETENTION_DAYS, ge=1, le=90)


class RunOut(BaseModel):
    """An executed job or run (status plus progress)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    status: str


def _export_params(body: ExportCreate) -> dict[str, Any]:
    """Validate the create body into the stored job params."""
    if body.kind not in ("full", "subject"):
        raise errors.ValidationError(
            "Invalid export kind " + repr(body.kind),
            field_errors=[{"field": "kind", "message": "expected 'full' or 'subject'"}],
        )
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
    try:
        UUID(str(body.document_id)) if body.document_id is not None else None
    except (ValueError, TypeError) as exc:
        raise errors.ValidationError(
            "Invalid document_id",
            field_errors=[{"field": "document_id", "message": "must be a UUID"}],
        ) from exc
    return {
        "entity": body.entity,
        "document_id": str(body.document_id) if body.document_id is not None else None,
        "include_attachments": body.include_attachments,
        "one_time_use": body.one_time_use,
        "retention_days": body.retention_days,
    }


@router.post(
    "/exports",
    status_code=201,
    summary="Create an export job (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def create_export(
    body: ExportCreate, ctx: CurrentContext, tx: TransactionContext
) -> dict[str, Any]:
    """Stage an export job; ``POST /exports/{id}/run`` executes it inline."""
    _require_admin(ctx)
    params = _export_params(body)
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
    summary="List export jobs (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_exports(ctx: CurrentContext, tx: TransactionContext) -> list[dict[str, Any]]:
    """Newest-first export jobs for the tenant (bounded page)."""
    _require_admin(ctx)
    return await compliance_tables.list_exports(
        tx.connection, tenant_id=UUID(ctx.tenant_id)
    )


@router.get(
    "/exports/{job_id}",
    summary="Export job status and progress (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's)."},
    },
)
async def get_export(
    ctx: CurrentContext, tx: TransactionContext, job_id: UUID
) -> dict[str, Any]:
    """One export job: status, progress, manifest and integrity hashes."""
    _require_admin(ctx)
    try:
        return await compliance_tables.get_export(
            tx.connection, tenant_id=UUID(ctx.tenant_id), job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc


@router.post(
    "/exports/{job_id}/run",
    summary="Run an export job inline (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's)."},
        409: {"description": "The export was cancelled."},
    },
)
async def run_export(
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: ComplianceStore,
    job_id: UUID,
) -> dict[str, Any]:
    """Execute the job in the request: full exports stream a ZIP to S3."""
    _require_admin(ctx)
    engine = _engine(ctx, tx, registries)
    s3, s3_settings = store
    try:
        job = await compliance_tables.get_export(
            tx.connection, tenant_id=engine.tenant_id, job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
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
        return await run_subject_export(
            engine,
            job_id,
            entity_key=str(params.get("entity") or ""),
            document_id=UUID(str(params.get("document_id") or "")),
        )
    except ExportCancelled:
        return await compliance_tables.get_export(
            tx.connection, tenant_id=engine.tenant_id, job_id=job_id
        )


@router.post(
    "/exports/{job_id}/cancel",
    summary="Cancel an export job (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's)."},
    },
)
async def cancel_export(
    ctx: CurrentContext, tx: TransactionContext, job_id: UUID
) -> dict[str, Any]:
    """Flag a running export for cancellation (checked between files)."""
    _require_admin(ctx)
    try:
        job = await compliance_tables.get_export(
            tx.connection, tenant_id=UUID(ctx.tenant_id), job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if job["status"] == "queued":
        await compliance_tables.cancel_export(
            tx.connection, tenant_id=UUID(ctx.tenant_id), job_id=job_id
        )
    else:
        await compliance_tables.request_export_cancel(
            tx.connection, tenant_id=UUID(ctx.tenant_id), job_id=job_id
        )
    return await compliance_tables.get_export(
        tx.connection, tenant_id=UUID(ctx.tenant_id), job_id=job_id
    )


@router.get(
    "/exports/{job_id}/download",
    summary="Download a finished export (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's)."},
        410: {"description": "The one-time link was already used, or the file expired."},
    },
)
async def download_export(
    ctx: CurrentContext,
    tx: TransactionContext,
    store: ComplianceStore,
    job_id: UUID,
) -> Any:
    """Short-lived download: a presigned URL for ZIPs, bytes for subjects.

    One-time links refuse replays with 410 and delete the stored file, so a
    forwarded link never works twice.
    """
    from erp_core.storage import delete_object, presigned_get_url

    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    try:
        row = await compliance_tables.get_export_for_download(
            tx.connection, tenant_id=tenant_id, job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if row["status"] != "done":
        raise errors.NotFound("Unknown export " + str(job_id))
    expires_at = row["expires_at"]
    if isinstance(expires_at, str):
        expired = datetime.fromisoformat(expires_at) < datetime.now(UTC)
    elif isinstance(expires_at, datetime):
        moment = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
        expired = moment < datetime.now(UTC)
    else:
        expired = False
    if expired:
        await compliance_tables.mark_expired(tx.connection, tenant_id=tenant_id, job_id=job_id)
        raise errors.NotFound("Unknown export " + str(job_id))
    max_downloads = row["max_downloads"]
    if max_downloads is not None and int(row["download_count"] or 0) >= int(max_downloads):
        s3, s3_settings = store
        if row["storage_key"] and s3 is not None:
            try:
                delete_object(s3, s3_settings.bucket, str(row["storage_key"]))
            except Exception:
                pass
        await compliance_tables.mark_expired(tx.connection, tenant_id=tenant_id, job_id=job_id)
        raise HTTPException(status_code=410, detail="This one-time download link was already used")
    await compliance_tables.record_download(tx.connection, tenant_id=tenant_id, job_id=job_id)
    if row["storage_key"]:
        s3, s3_settings = store
        if s3 is None:
            raise errors.IntegrationError("Export storage is not configured")
        from erp_core.storage import get_s3_client

        client = s3 if s3 is not None else get_s3_client(s3_settings)
        url = presigned_get_url(
            client,
            s3_settings.bucket,
            str(row["storage_key"]),
            expires_in=DOWNLOAD_URL_TTL_SECONDS,
            download_filename="justerp-export-" + str(job_id) + ".zip",
        )
        return {"url": url, "expires_in": DOWNLOAD_URL_TTL_SECONDS}
    raw = row["result_data"]
    if raw is None:
        raise errors.NotFound("Unknown export " + str(job_id))
    return Response(
        content=bytes(raw),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="' + str(row["result_name"] or "export.json") + '"'
        },
    )


@router.delete(
    "/exports/{job_id}",
    summary="Delete an export file (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown export (or another tenant's)."},
    },
)
async def delete_export(
    ctx: CurrentContext, tx: TransactionContext, store: ComplianceStore, job_id: UUID
) -> dict[str, Any]:
    """Delete the stored file now (the job row stays as the audit trail)."""
    from erp_core.storage import delete_object

    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    try:
        row = await compliance_tables.get_export_for_download(
            tx.connection, tenant_id=tenant_id, job_id=job_id
        )
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    s3, s3_settings = store
    if row["storage_key"] and s3 is not None:
        try:
            delete_object(s3, s3_settings.bucket, str(row["storage_key"]))
        except Exception:
            pass
    await compliance_tables.mark_expired(tx.connection, tenant_id=tenant_id, job_id=job_id)
    return await compliance_tables.get_export(tx.connection, tenant_id=tenant_id, job_id=job_id)


# --------------------------------------------------------------------------
# Anonymization shapes
# --------------------------------------------------------------------------


class AnonymizationScope(BaseModel):
    """What to anonymize: one document, one entity's filtered set, or a subject."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=20)
    entity: str = Field(min_length=1, max_length=300)
    document_id: UUID | None = None
    filters: str | None = Field(default=None, min_length=1, max_length=10000)
    include_attachments: bool = False


class AnonymizationExecute(BaseModel):
    """Execute a previewed run: the run id plus the typed confirmation."""

    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    confirmation: str = Field(min_length=1, max_length=100)


def _scope_params(body: AnonymizationScope) -> dict[str, Any]:
    """Validate the wizard scope into the stored run scope."""
    if body.kind not in ("document", "entity", "subject"):
        raise errors.ValidationError(
            "Invalid anonymization scope kind " + repr(body.kind),
            field_errors=[{"field": "kind", "message": "expected document, entity or subject"}],
        )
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
    body: AnonymizationScope, ctx: CurrentContext, tx: TransactionContext, registries: RegistriesContext
) -> dict[str, Any]:
    """Dry-run: counts per entity and field plus the confirmation token.

    Never writes personal data anywhere. The token (the run id) binds the
    later execute to this exact preview: changed datasets fail closed.
    """
    from datetime import timedelta as _timedelta

    from erp_compliance.anonymize import PREVIEW_TTL_MINUTES

    _require_admin(ctx)
    engine = _engine(ctx, tx, registries)
    scope = _scope_params(body)
    preview = await build_preview(engine, scope)
    run = await compliance_tables.create_run(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        requested_by=UUID(ctx.user_id),
        scope=scope,
        expires_at=datetime.now(UTC) + _timedelta(minutes=PREVIEW_TTL_MINUTES),
    )
    await compliance_tables.mark_run_preview(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        run_id=UUID(str(run["id"])),
        preview=preview["counts"],
        preview_hash=preview["hash"],
        confirmation=preview["confirmation"],
    )
    return await compliance_tables.get_run(
        tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=UUID(str(run["id"]))
    )


@router.post(
    "/anonymizations/execute",
    summary="Execute a previewed anonymization (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's)."},
        409: {"description": "Stale preview, expired preview, or cancelled run."},
    },
)
async def execute_anonymization(
    body: AnonymizationExecute,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
    store: ComplianceStore,
) -> dict[str, Any]:
    """Irreversibly replace every previewed personal value (audited).

    Verifies the typed confirmation and re-hashes the dataset: anything
    the preview did not cover fails closed. Every executed entity appends
    an ``anonymization_log`` row (field names, never values).
    """
    _require_admin(ctx)
    engine = _engine(ctx, tx, registries)
    s3, s3_settings = store
    try:
        return await execute_run(
            engine, body.run_id, confirmation=body.confirmation, s3=s3, s3_settings=s3_settings
        )
    except AnonymizationCancelled:
        return await compliance_tables.get_run(
            tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=body.run_id
        )


@router.get(
    "/anonymizations",
    summary="List anonymization runs (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_anonymizations(
    ctx: CurrentContext, tx: TransactionContext
) -> list[dict[str, Any]]:
    """Newest-first anonymization runs for the tenant (bounded page)."""
    _require_admin(ctx)
    return await compliance_tables.list_runs(tx.connection, tenant_id=UUID(ctx.tenant_id))


@router.get(
    "/anonymizations/{run_id}",
    summary="Anonymization run status and result (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's)."},
    },
)
async def get_anonymization(
    ctx: CurrentContext, tx: TransactionContext, run_id: UUID
) -> dict[str, Any]:
    """One run: preview counts, confirmation, result and audit trail."""
    _require_admin(ctx)
    try:
        return await compliance_tables.get_run(
            tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=run_id
        )
    except compliance_tables.RunNotFound as exc:
        raise errors.NotFound("Unknown anonymization run " + str(run_id)) from exc


@router.post(
    "/anonymizations/{run_id}/cancel",
    summary="Cancel an anonymization run (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown run (or another tenant's)."},
    },
)
async def cancel_anonymization(
    ctx: CurrentContext, tx: TransactionContext, run_id: UUID
) -> dict[str, Any]:
    """Flag a running anonymization for cancellation (checked per entity)."""
    _require_admin(ctx)
    try:
        run = await compliance_tables.get_run(
            tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=run_id
        )
    except compliance_tables.RunNotFound as exc:
        raise errors.NotFound("Unknown anonymization run " + str(run_id)) from exc
    if run["status"] == "preview":
        await compliance_tables.cancel_run(
            tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=run_id
        )
    else:
        await compliance_tables.request_run_cancel(
            tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=run_id
        )
    return await compliance_tables.get_run(
        tx.connection, tenant_id=UUID(ctx.tenant_id), run_id=run_id
    )


@router.get(
    "/anonymizations/log/entries",
    summary="Anonymization audit log (Tenant Admin only)",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_anonymization_log(
    ctx: CurrentContext, tx: TransactionContext
) -> list[dict[str, Any]]:
    """Append-only audit of every execution (field names, never values)."""
    _require_admin(ctx)
    return await compliance_tables.list_log(tx.connection, tenant_id=UUID(ctx.tenant_id))
