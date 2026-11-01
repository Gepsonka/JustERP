"""Tenant data export: full-tenant ZIP and data-subject JSON (issue #71, §19).

The full export is the GDPR access path and the hosted offboarding path,
so correctness and isolation matter more than speed. The table set comes
from the metadata of the modules enabled for the tenant (strict
enablement: the kernel's own entities plus ``meta.tenant_module`` rows in
state ``enabled``) — never from a hardcoded list and never from
``information_schema`` guessing. Reads run inside the request-scoped
tenant transaction/RLS in keyset-paged chunks and stream into a ZIP in
S3 (bounded memory: rows and attachment blobs are never loaded whole);
progress and cancellation are reported through a side connection between
chunks, because the request transaction itself stays invisible to pollers
until it commits.

``meta`` customizations (custom fields, layouts, themes, workflows,
string overrides) join the export in the config-as-code format when that
module is enabled, through ``ctx.features`` with ``fallback="skip"`` —
otherwise they are left out, never guessed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import tempfile
import zipfile
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from importlib import metadata as importlib_metadata
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.storage import attachment_key

from erp_compliance import tables as compliance_tables

__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "DOWNLOAD_URL_TTL_SECONDS",
    "EXPORT_CHUNK_ROWS",
    "ExportCancelled",
    "export_storage_key",
    "list_export_entities",
    "run_full_export",
    "run_subject_export",
]

#: Default export file retention (days); overridable per export at creation.
DEFAULT_RETENTION_DAYS: Final = 7

#: Presigned download URLs stay valid for 15 minutes (short-lived).
DOWNLOAD_URL_TTL_SECONDS: Final = 900

#: Rows per keyset page: bounded memory no matter how large the tenant is.
EXPORT_CHUNK_ROWS: Final = 500

#: Largest single attachment streamed into the export (larger ones are
#: listed in the manifest as skipped instead of exhausting disk).
MAX_ATTACHMENT_BYTES: Final = 500 * 1024 * 1024

#: Data-subject exports ride on the job row (bounded by the row cap below).
SUBJECT_INLINE_MAX_BYTES: Final = 10 * 1024 * 1024

#: S3 streaming read size (attachments are never loaded whole).
_STREAM_CHUNK: Final = 65536

_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")


class ExportCancelled(RuntimeError):
    """The tenant cancelled the export between chunks (status persisted)."""


class _HashWriter:
    """File-like tee: everything written also feeds a SHA-256 digest."""

    def __init__(self, dest: Any) -> None:
        self._dest = dest
        self._hash = hashlib.sha256()
        self.bytes_written = 0

    def write(self, data: bytes) -> int:
        self._hash.update(data)
        self.bytes_written += len(data)
        return self._dest.write(data)

    def hexdigest(self) -> str:
        """Hex digest of everything written so far."""
        return self._hash.hexdigest()


def _sanitize_segment(value: str) -> str:
    """Make one ZIP path segment safe: no traversal, no separators, non-empty."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", value).strip("._")
    return cleaned or "unnamed"


def _zip_name(*parts: str) -> str:
    """Join sanitized segments into a ZIP arcname that cannot escape.

    Every segment is sanitized (``..``, ``/`` and backslash become ``_``),
    so hostile entity or attachment names can never write outside the
    archive -- the ZIP-slip backstop, proven by the adversarial-names test.
    """
    name = "/".join(_sanitize_segment(part) for part in parts)
    assert ".." not in name.split("/") and not name.startswith("/")
    return name


def _qi(identifier: str) -> str:
    """Quote a SQL identifier from metadata (defense in depth)."""
    if not _SEGMENT.match(identifier):
        raise errors.ValidationError(f"Invalid identifier {identifier!r}")
    return '"' + identifier + '"'


def _jsonable(value: Any) -> Any:
    """Render one database value JSON-safe (asyncpg has no JSONB codec here)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$bytes_base64": base64.b64encode(bytes(value)).decode("ascii")}
    text = str(value)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text


def _row_to_json(row: Any) -> bytes:
    """One NDJSON line for a table row (sorted keys: stable hashes).

    ``dict(row)`` is deliberate, not ``for key in row``: iterating an
    asyncpg Record yields its VALUES, so indexing back by key raises
    KeyError (ruff SIM118 suggests the broken form here; do not apply it).
    """
    mapping = dict(row)
    return (
        json.dumps({key: _jsonable(mapping[key]) for key in mapping}, sort_keys=True) + "\n"
    ).encode("utf-8")


def platform_version() -> str:
    """JustERP version for the manifest (the ``erp-core`` package version)."""
    try:
        return importlib_metadata.version("erp-core")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def export_storage_key(tenant_id: UUID, job_id: UUID) -> str:
    """Tenant-namespaced S3 key for a finished export ZIP (section 20 layout)."""
    return attachment_key(str(tenant_id), "compliance", str(job_id), "export.zip")


async def list_export_entities(connection: Any, tenant_id: UUID) -> list[dict[str, Any]]:
    """Tables in scope: kernel entities plus the tenant's enabled modules.

    Strict enablement: ``meta.entity`` rows whose module is ``core`` or has
    a ``meta.tenant_module`` row in state ``enabled`` for this tenant --
    never a hardcoded list, never ``information_schema`` guessing.
    """
    rows = await connection.fetch(
        "SELECT e.key, e.table_name, e.module,"
        " COALESCE(e.is_child, false) AS is_child"
        " FROM meta.entity AS e"
        " WHERE e.is_active"
        " AND (e.module = 'core' OR e.module IN ("
        "   SELECT module FROM meta.tenant_module"
        "   WHERE tenant_id = $1 AND state = 'enabled'))"
        " ORDER BY e.key",
        tenant_id,
    )
    return [dict(row) for row in rows]


async def installed_module_versions(connection: Any) -> dict[str, str]:
    """Installed module versions for the manifest (code versions at install)."""
    rows = await connection.fetch(
        "SELECT name, version FROM meta.installed_module WHERE state = 'installed'"
    )
    return {str(row["name"]): str(row["version"]) for row in rows}


@asynccontextmanager
async def _side_connection(tenant_id: UUID) -> Any:
    """Second engine connection for progress writes and cancel checks.

    The request transaction stays invisible to pollers until it commits,
    so progress and the cancel flag live on this autocommitted side
    channel (tenant-scoped like the request: the same RLS policies
    apply). Yields a connection inside an explicit transaction with the
    tenant GUC set transaction-locally, so pooled connections stay clean.
    """
    from erp_core.db import get_pool

    pool = await get_pool()
    conn = await pool.acquire()
    try:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            yield conn
    finally:
        await pool.release(conn)


async def _cancel_requested(tenant_id: UUID, *, job_id: UUID, kind: str) -> bool:
    """Whether the tenant cancelled the job (side channel, committed read)."""
    table = "compliance.export_job" if kind == "export" else "compliance.anonymization_run"
    async with _side_connection(tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT cancel_requested, status FROM " + table + " WHERE id = $1 AND tenant_id = $2",
            job_id,
            tenant_id,
        )
    if row is None:
        return True
    return bool(row["cancel_requested"]) or str(row["status"]) == "cancelled"


async def _report_export_progress(
    tenant_id: UUID,
    *,
    job_id: UUID,
    done_entities: int,
    row_counts: dict[str, Any],
) -> None:
    """Persist export progress where pollers can see it (side channel)."""
    async with _side_connection(tenant_id) as conn:
        await compliance_tables.report_export_progress(
            conn,
            tenant_id=tenant_id,
            job_id=job_id,
            done_entities=done_entities,
            row_counts=row_counts,
        )


async def _job_write(tenant_id: UUID, op: str, **kwargs: Any) -> Any:
    """Mutate an export job row through the side channel (committed at once).

    The request transaction only ever READS the job row: every mutation
    (start, progress, cancel, finish, fail) commits immediately on a
    second connection, so pollers see progress and the runner can never
    deadlock against its own row lock.
    """
    async with _side_connection(tenant_id) as conn:
        return await getattr(compliance_tables, op)(conn, tenant_id=tenant_id, **kwargs)


async def _iter_table_rows(
    connection: Any, schema: str, table: str, tenant_id: UUID, chunk: int = EXPORT_CHUNK_ROWS
) -> Any:
    """Yield pages of one tenant table, keyset-ordered on id."""
    last: UUID | None = None
    while True:
        rows = await connection.fetch(
            "SELECT * FROM "
            + _qi(schema)
            + "."
            + _qi(table)
            + " WHERE tenant_id = $1 AND ($2::uuid IS NULL OR id > $2::uuid)"
            + " ORDER BY id LIMIT $3",
            tenant_id,
            last,
            chunk,
        )
        if not rows:
            return
        yield rows
        last = rows[-1]["id"]


async def _write_ndjson_file(zf: Any, arcname: str, rows_pages: Any) -> dict[str, Any]:
    """Stream pages of rows into one ZIP entry; return rows/deleted/sha256."""
    total = 0
    deleted = 0
    with zf.open(arcname, "w", force_zip64=True) as raw:
        writer = _HashWriter(raw)
        async for rows in rows_pages:
            for row in rows:
                writer.write(_row_to_json(row))
                total += 1
                if "deleted_at" in row and row["deleted_at"] is not None:
                    deleted += 1
        digest = writer.hexdigest()
    return {"rows": total, "deleted": deleted, "sha256": digest, "file": arcname}


def _export_readme() -> str:
    """Human-readable format description shipped as ``README.txt``."""
    return """JustERP tenant export (issue #71, ARCHITECTURE.md section 19)
=====================================================
One ZIP per export. Every `*.ndjson` file holds one JSON object per
line with the row's columns as stored (UUIDs and timestamps as text,
`deleted_at` set on soft-deleted rows, which are included and marked
by their `deleted_at` value, never dropped).

- entities/<Entity>.ndjson ... one file per entity table of the modules
  enabled for the tenant at export time (kernel entities plus enabled
  modules; parents and child tables each get their own file),
  keyset-ordered by id.
- audit/change_log.ndjson ... the tenant's audit trail rows
  (tenant, entity, document, action, JSON diff, actor, timestamp).
- attachments.ndjson ... metadata of finalized attachments (no storage
  keys: the blobs live under attachments/files/ and the keys that
  address them in storage are never exported).
- attachments/files/<id>_<filename> ... the stored blobs, streamed
  byte-identical (SHA-256 in the manifest proves it).
- meta/config-as-code.json ... tenant customizations (custom fields,
  layouts, themes, workflows, string overrides) in the config-as-code
  format, only when the config_as_code module is enabled for the
  tenant; otherwise absent (see manifest config_as_code.included).
- manifest.json ... tenant, created_at, JustERP version, module list
  and versions, per-entity row counts and the SHA-256 of every file.
  Verify with: sha256sum of each extracted file against its entry.

The export file is deleted after the retention window (default 7 days);
download links are short-lived (15 minutes) and optionally one-time-use.
"""


async def _config_as_code_payload(engine: Any, tenant_id: UUID) -> tuple:
    """Tenant customizations in config-as-code format, or the skip reason.

    Returns ``(included, payload, reason)``: the payload when the
    ``config.export`` feature is available for the tenant, otherwise the
    degradation reason. The import stays lazy so a build without the
    config_as_code module never imports it (section 9.12).
    """
    if not await engine.features.available("config.export"):
        return False, None, "config_as_code is not enabled for the tenant (skipped)"
    try:
        from dataclasses import asdict, is_dataclass

        from erp_config_as_code.engine import export_tenant

        config = await export_tenant(engine.tx.connection, tenant_id=tenant_id)
    except Exception as exc:
        return False, None, "config export failed and was skipped: " + str(exc)
    payload = asdict(config) if is_dataclass(config) else dict(config)
    return True, payload, "exported with the tenant's enabled config kinds"


async def run_full_export(
    engine: Any,
    job_id: UUID,
    *,
    s3: Any,
    s3_settings: Any,
    include_attachments: bool = True,
) -> dict[str, Any]:
    """Run a full-tenant export inline and store the ZIP in S3 (issue #71).

    Created by ``POST /compliance/exports`` and executed by
    ``POST /compliance/exports/{id}/run`` in the request: keyset-paged
    reads inside the request transaction/RLS stream into a ZIP on local
    disk (bounded memory), progress and cancellation flow through the side
    channel between files, and the finished ZIP uploads to the tenant
    prefix. Raises :class:`ExportCancelled` when the tenant cancels (the
    job row already says ``cancelled``); any other failure marks the job
    ``failed`` and re-raises.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    try:
        job = await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if job["kind"] != "full":
        raise errors.ValidationError(
            "Export " + str(job_id) + " is not a full export",
            field_errors=[{"field": "kind", "message": "expected a full export"}],
        )
    if job["status"] == "cancelled":
        raise ExportCancelled(str(job_id))
    if job["status"] not in ("queued", "running", "failed"):
        raise errors.ValidationError(
            "Export " + str(job_id) + " already finished (status " + str(job["status"]) + ")",
            field_errors=[{"field": "job", "message": "this export already finished"}],
        )
    if await _cancel_requested(tenant_id, job_id=job_id, kind="export"):
        await _job_write(tenant_id, "cancel_export", job_id=job_id)
        raise ExportCancelled(str(job_id))

    entities = await list_export_entities(connection, tenant_id)
    total_files = len(entities) + 2
    await _job_write(tenant_id, "start_export", job_id=job_id, total_entities=total_files)
    row_counts: dict[str, Any] = {}
    files: dict[str, dict[str, Any]] = {}
    skipped_attachments: list[dict[str, Any]] = []
    done = 0
    with tempfile.TemporaryFile(prefix="compliance-export-") as tmp:
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for entity in entities:
                    if await _cancel_requested(tenant_id, job_id=job_id, kind="export"):
                        await _job_write(tenant_id, "cancel_export", job_id=job_id)
                        raise ExportCancelled(str(job_id))
                    schema, _, table = str(entity["table_name"]).partition(".")
                    arcname = _zip_name("entities", str(entity["key"]) + ".ndjson")
                    stats = await _write_ndjson_file(
                        zf, arcname, _iter_table_rows(connection, schema, table, tenant_id)
                    )
                    files[str(entity["key"])] = {"table": entity["table_name"]}
                    files[str(entity["key"])].update(stats)
                    row_counts[str(entity["key"])] = {
                        "rows": stats["rows"],
                        "deleted": stats["deleted"],
                    }
                    done += 1
                    await _report_export_progress(
                        tenant_id, job_id=job_id, done_entities=done, row_counts=row_counts
                    )
                audit_stats = await _write_ndjson_file(
                    zf,
                    "audit/change_log.ndjson",
                    _iter_table_rows(connection, "audit", "change_log", tenant_id),
                )
                files["audit.change_log"] = {"table": "audit.change_log"}
                files["audit.change_log"].update(audit_stats)
                row_counts["audit.change_log"] = {"rows": audit_stats["rows"], "deleted": 0}
                done += 1
                await _report_export_progress(
                    tenant_id, job_id=job_id, done_entities=done, row_counts=row_counts
                )
                if include_attachments:
                    attachment_stats = await _write_attachments(
                        zf, engine, skipped_attachments, s3=s3, s3_settings=s3_settings
                    )
                else:
                    attachment_stats = {
                        "rows": 0,
                        "sha256": hashlib.sha256(b"").hexdigest(),
                        "file": "attachments.ndjson",
                        "blob_bytes": 0,
                        "blob_sha256": {},
                    }
                    with zf.open("attachments.ndjson", "w", force_zip64=True):
                        pass
                    skipped_attachments.append(
                        {"id": "*", "reason": "attachments excluded by request"}
                    )
                files["core.attachment"] = {"table": "core.attachment"}
                files["core.attachment"].update(attachment_stats)
                row_counts["core.attachment"] = {"rows": attachment_stats["rows"], "deleted": 0}
                done += 1
                await _report_export_progress(
                    tenant_id, job_id=job_id, done_entities=done, row_counts=row_counts
                )
                included, payload, reason = await _config_as_code_payload(engine, tenant_id)
                if included:
                    blob = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
                    arcname = "meta/config-as-code.json"
                    with zf.open(arcname, "w", force_zip64=True) as dest:
                        dest.write(blob)
                    files["meta.config-as-code"] = {
                        "sha256": hashlib.sha256(blob).hexdigest(),
                        "rows": len(payload.get("kinds", {})),
                        "file": arcname,
                    }
                versions = await installed_module_versions(connection)
                modules = [{"name": "core", "version": platform_version()}]
                for module in sorted({str(item["module"]) for item in entities} - {"core"}):
                    modules.append({"name": module, "version": versions.get(module, "unknown")})
                manifest = {
                    "format": "justerp-tenant-export",
                    "format_version": 1,
                    "tenant": str(tenant_id),
                    "created_at": datetime.now(UTC).isoformat(),
                    "justerp_version": platform_version(),
                    "modules": modules,
                    "entities": files,
                    "attachments_skipped": skipped_attachments,
                    "config_as_code": {"included": included, "reason": reason},
                    "row_counts": row_counts,
                }
                manifest_blob = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
                with zf.open("manifest.json", "w") as dest:
                    dest.write(manifest_blob)
                with zf.open("README.txt", "w") as dest:
                    dest.write(_export_readme().encode("utf-8"))
            file_size = _temp_size(tmp)
            file_sha256 = _temp_sha256(tmp)
            key = export_storage_key(tenant_id, job_id)
            _require_storage(s3_settings)
            tmp.seek(0)
            s3.put_object(
                Bucket=s3_settings.bucket, Key=key, Body=tmp, ContentType="application/zip"
            )
            await _job_write(
                tenant_id,
                "finish_export",
                job_id=job_id,
                row_counts=row_counts,
                manifest=dict(manifest, **{"file": key, "size": file_size, "sha256": file_sha256}),
                storage_key=key,
                result_data=None,
                result_name=None,
                file_size=file_size,
                file_sha256=file_sha256,
            )
            return await compliance_tables.get_export(
                connection, tenant_id=tenant_id, job_id=job_id
            )
        except ExportCancelled:
            raise
        except Exception as exc:
            await _job_write(tenant_id, "fail_export", job_id=job_id, error=str(exc))
            raise


def _temp_size(tmp: Any) -> int:
    """Size of a seekable temp file without loading it."""
    tmp.seek(0, io.SEEK_END)
    size = tmp.tell()
    tmp.seek(0)
    return size


def _temp_sha256(tmp: Any) -> str:
    """SHA-256 of a seekable temp file, streamed in chunks."""
    digest = hashlib.sha256()
    tmp.seek(0)
    while True:
        chunk = tmp.read(65536)
        if not chunk:
            break
        digest.update(chunk)
    tmp.seek(0)
    return digest.hexdigest()


def _require_storage(s3_settings: Any) -> None:
    """Fail closed when no file backend is configured (exports need S3)."""
    if not s3_settings.endpoint_url or not s3_settings.bucket:
        raise errors.IntegrationError(
            "Export storage is not configured (S3_ENDPOINT_URL/S3_BUCKET are empty):"
            " finished exports have nowhere to go."
        )


async def _write_attachments(
    zf: Any,
    engine: Any,
    skipped: list[dict[str, Any]],
    *,
    s3: Any,
    s3_settings: Any,
) -> dict[str, Any]:
    """Stream finalized attachment blobs into the ZIP (bounded memory).

    The metadata file carries everything except ``storage_key``
    (server-side addressing never leaves the tenant); blobs stream
    S3 to ZIP in 64 KiB chunks, never loaded whole. Missing objects are
    recorded in the manifest and skipped, never fatal; oversized ones
    are skipped by policy.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    settings = s3_settings
    count = 0
    blob_bytes = 0
    blob_digests: dict[str, str] = {}
    meta_arcname = "attachments.ndjson"
    with zf.open(meta_arcname, "w", force_zip64=True) as raw:
        writer = _HashWriter(raw)
        last: UUID | None = None
        while True:
            page = await connection.fetch(
                "SELECT id, parent_entity, parent_id, filename, content_type,"
                " size_bytes, checksum_sha256, created_at"
                " FROM core.attachment"
                " WHERE tenant_id = $1 AND status = 'attached'"
                " AND ($2::uuid IS NULL OR id > $2::uuid)"
                " ORDER BY id LIMIT 200",
                tenant_id,
                last,
            )
            if not page:
                break
            for row in page:
                writer.write(_row_to_json(row))
                count += 1
            last = page[-1]["id"]
        meta_digest = writer.hexdigest()
    if count:
        client = s3
        rows = await connection.fetch(
            "SELECT id, parent_entity, parent_id, filename, size_bytes, storage_key"
            " FROM core.attachment"
            " WHERE tenant_id = $1 AND status = 'attached'"
            " ORDER BY created_at, id",
            tenant_id,
        )
        for row in rows:
            size = int(row["size_bytes"] or 0)
            if size > MAX_ATTACHMENT_BYTES:
                skipped.append(
                    {"id": str(row["id"]), "reason": str(size) + " bytes exceed the export cap"}
                )
                continue
            arcname = _zip_name(
                "attachments", "files", str(row["id"]) + "_" + str(row["filename"] or "file")
            )
            try:
                response = client.get_object(Bucket=settings.bucket, Key=row["storage_key"])
                body = response["Body"]
                digest = hashlib.sha256()
                with zf.open(arcname, "w", force_zip64=True) as dest:
                    while True:
                        chunk = body.read(_STREAM_CHUNK)
                        if not chunk:
                            break
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8")
                        digest.update(chunk)
                        dest.write(chunk)
                blob_digests[str(row["id"])] = digest.hexdigest()
                blob_bytes += size
            except Exception as exc:
                skipped.append(
                    {"id": str(row["id"]), "reason": "unreadable in storage: " + str(exc)}
                )
    return {
        "rows": count,
        "sha256": meta_digest,
        "file": meta_arcname,
        "blob_bytes": blob_bytes,
        "blob_sha256": blob_digests,
    }


async def _link_targets(connection: Any, tenant_id: UUID, entity_key: str) -> list:
    """Entities with a ``link`` field targeting ``entity_key`` (one hop).

    Read from the entity ``definition`` JSON of the tenant's enabled
    modules (kernel included) -- the metadata link graph, never guessed.
    Child tables are covered separately through their parent's ``table``
    fields, so ``table``-typed fields are excluded here.
    """
    rows = await connection.fetch(
        "SELECT e.key, e.definition FROM meta.entity AS e"
        " WHERE e.is_active"
        " AND (e.module = 'core' OR e.module IN ("
        "   SELECT module FROM meta.tenant_module"
        "   WHERE tenant_id = $1 AND state = 'enabled'))",
        tenant_id,
    )
    targets: list = []
    for row in rows:
        if str(row["key"]) == entity_key:
            continue
        try:
            raw = row["definition"]
            definition = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
        fields = definition.get("fields", [])
        if not isinstance(fields, list):
            continue
        for field in fields:
            if not isinstance(field, dict):
                continue
            if field.get("type") == "link" and field.get("target") == entity_key:
                targets.append({"entity": str(row["key"]), "field": str(field.get("name"))})
    targets.sort(key=lambda item: (item["entity"], item["field"]))
    return targets


async def run_subject_export(
    engine: Any,
    job_id: UUID,
    *,
    entity_key: str,
    document_id: UUID,
) -> dict[str, Any]:
    """Export one record with its children and incoming links (issue #71).

    The root document loads through the single read path, so a hidden or
    foreign-tenant id reads as 404 and field permissions apply; rows that
    link to it page through the list endpoint with the caller's grants,
    record rules and field levels. Child rows ride with the document (raw
    SQL under RLS, like the full export). The JSON fits on the job row
    (bounded); larger histories belong to a full export.
    """
    from erp_api.resource.read import list_documents, read_document
    from erp_core.metadata.compiler import get_compiled_entity, sql_column_map

    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    try:
        job = await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if job["kind"] != "subject":
        raise errors.ValidationError(
            "Export " + str(job_id) + " is not a data-subject export",
            field_errors=[{"field": "kind", "message": "expected a subject export"}],
        )
    if job["status"] not in ("queued", "running", "failed"):
        raise errors.ValidationError(
            "Export " + str(job_id) + " already finished (status " + str(job["status"]) + ")",
            field_errors=[{"field": "job", "message": "this export already finished"}],
        )
    await _job_write(tenant_id, "start_export", job_id=job_id, total_entities=1)
    try:
        if await _cancel_requested(tenant_id, job_id=job_id, kind="export"):
            await _job_write(tenant_id, "cancel_export", job_id=job_id)
            raise ExportCancelled(str(job_id))
        document = await read_document(engine, entity_key, document_id)
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=tenant_id, entity_key=entity_key
        )
        children_map = sql_column_map(compiled)["children"]
        children: dict[str, Any] = {}
        for field_name, child_key in children_map.items():
            child_compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=tenant_id, entity_key=str(child_key)
            )
            schema, _, table = child_compiled.table.partition(".")
            rows = await connection.fetch(
                "SELECT * FROM "
                + _qi(schema)
                + "."
                + _qi(table)
                + " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = $3"
                + " AND deleted_at IS NULL ORDER BY idx, id",
                tenant_id,
                document_id,
                field_name,
            )
            children[str(child_key)] = [
                {key: _jsonable(value) for key, value in dict(child).items()} for child in rows
            ]
        linked: dict[str, Any] = {}
        for target in await _link_targets(connection, tenant_id, entity_key):
            items: list[Any] = []
            cursor: str | None = None
            while True:
                page = await list_documents(
                    engine,
                    target["entity"],
                    filters=json.dumps(
                        {"field": target["field"], "op": "=", "value": str(document_id)}
                    ),
                    fields=None,
                    order_by=None,
                    limit=200,
                    cursor=cursor,
                )
                items.extend(page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            linked[target["entity"] + "#" + target["field"]] = items
        payload = {
            "format": "justerp-subject-export",
            "format_version": 1,
            "subject": {"entity": entity_key, "id": str(document_id)},
            "exported_at": datetime.now(UTC).isoformat(),
            "justerp_version": platform_version(),
            "document": {key: _jsonable(value) for key, value in document.items()},
            "children": children,
            "linked": linked,
        }
        blob = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
        if len(blob) > SUBJECT_INLINE_MAX_BYTES:
            raise errors.ValidationError(
                "Subject export is "
                + str(len(blob))
                + " bytes (cap "
                + str(SUBJECT_INLINE_MAX_BYTES)
                + "): run a full tenant export instead",
                field_errors=[{"field": "scope", "message": "subject history is too large"}],
            )
        row_counts = {entity_key: 1}
        for key, items in children.items():
            row_counts[key] = len(items)
        for key, items in linked.items():
            row_counts[key] = len(items)
        name = _sanitize_segment("subject-" + entity_key + "-" + str(document_id) + ".json")
        manifest = {
            "format": "justerp-subject-export",
            "format_version": 1,
            "tenant": str(tenant_id),
            "created_at": datetime.now(UTC).isoformat(),
            "justerp_version": platform_version(),
            "subject": {"entity": entity_key, "id": str(document_id)},
            "row_counts": row_counts,
            "sha256": hashlib.sha256(blob).hexdigest(),
        }
        await _job_write(
            tenant_id,
            "finish_export",
            job_id=job_id,
            row_counts=row_counts,
            manifest=manifest,
            storage_key=None,
            result_data=blob,
            result_name=name,
            file_size=len(blob),
            file_sha256=manifest["sha256"],
        )
        return await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except ExportCancelled:
        raise
    except Exception as exc:
        await _job_write(tenant_id, "fail_export", job_id=job_id, error=str(exc))
        raise
