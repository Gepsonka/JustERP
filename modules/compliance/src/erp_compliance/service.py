"""Tenant data export: full-tenant ZIP and data-subject JSON (issue #71, §19).

The full export is the GDPR access path and the hosted offboarding path,
so correctness and isolation matter more than speed. Entity tables come
from the metadata of the modules enabled for the tenant (strict
enablement), plus an explicit list of non-entity tenant tables (identity,
RBAC, module enablement, tenant customizations, notification and print
logs, transfer jobs); everything deliberately left out is named in the
manifest under ``excluded`` with its reason. Reads run inside the
request-scoped tenant transaction (tenant-guarded) in keyset-paged chunks and stream
into a ZIP in S3 (bounded memory: rows and attachment blobs are never
loaded whole); progress and cancellation are reported through the side
channel between files, because the request transaction itself stays
invisible to pollers until it commits.

``meta`` customizations also join the export in the config-as-code format
when that module is enabled, through ``ctx.features`` with
``fallback="skip"`` — otherwise they are left out, never guessed.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tempfile
import zipfile
from collections.abc import AsyncIterator
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import Any, BinaryIO, Final
from uuid import UUID

from erp_core import errors
from erp_core.db import EngineConnection
from erp_core.modules.features import is_skipped
from erp_core.sdk import live_custom_fields

from erp_compliance import common, copies, limits
from erp_compliance import tables as compliance_tables

__all__ = [
    "EXCLUDED_TABLES",
    "EXTRA_TABLES",
    "ExportCancelled",
    "installed_module_versions",
    "list_export_entities",
    "run_full_export",
    "run_subject_export",
]


class ExportCancelled(RuntimeError):
    """The tenant cancelled the export between chunks (status persisted)."""


#: Non-entity tenant tables in the export (schema, table). Existence is
#: checked per database (a missing table means its module was never
#: installed); rows are always tenant-scoped. Tables without an ``id``
#: column stream in one bounded query instead of keyset pages.
EXTRA_TABLES: tuple[tuple[str, str], ...] = (
    ("meta", "customization"),
    ("meta", "deleted_custom_field"),
    ("meta", "tenant_module"),
    ("core", "role"),
    ("core", "user_role"),
    ("core", "tenant_member"),
    ("core", "user_permission"),
    ("core", "doc_share"),
    ("core", "naming_counter"),
    ("core", "service_account"),
    ("core", "invitation"),
    ("notifications", "notification"),
    ("notifications", "notification_email"),
    ("printing", "print_format"),
    ("printing", "print_job"),
    ("labels", "print_job"),
    ("import_export", "transfer_job"),
    ("webhooks", "delivery_log"),
)

#: Deliberately NOT exported (tenant data that must never leave this way,
#: or transient platform state). Pinned in the manifest, the README, the
#: operator docs and a test.
EXCLUDED_TABLES: tuple[tuple[str, str, str], ...] = (
    ("identity", "user", "credential store: the auth sidecar owns identities and secrets"),
    ("core", "service_account_secret", "sign-in secrets of service accounts (hashes)"),
    (
        "webhooks",
        "webhook_subscription",
        "may carry signing secrets in its custom payload",
    ),
    ("core", "record", "records of entities made in the app: not covered yet"),
    ("core", "record_row", "rows of entities made in the app: not covered yet"),
    (
        "core",
        "idempotency_key",
        "answers kept 7 days for repeated requests: copies of records that are in the export",
    ),
    ("events", "outbox", "transient queue, not tenant data at rest"),
    ("events", "schedule_state", "transient worker state"),
    ("core", "platform_job", "platform-global operator surface, not tenant data"),
    ("meta", "installed_module", "platform-global module registry, not tenant data"),
)


_MADE_IN_THE_APP: Final = "made in the app: its records are not exported yet"


async def list_export_entities(
    connection: EngineConnection, tenant_id: UUID
) -> list[dict[str, Any]]:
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


async def installed_module_versions(connection: EngineConnection) -> dict[str, str]:
    """Installed module versions for the manifest (code versions at install)."""
    rows = await connection.fetch(
        "SELECT name, version FROM meta.installed_module WHERE state = 'installed'"
    )
    return {str(row["name"]): str(row["version"]) for row in rows}


async def table_exists(connection: EngineConnection, schema: str, table: str) -> bool:
    """Whether a table exists (extra tables ride on module installation)."""
    return bool(
        await connection.fetchval("SELECT to_regclass($1) IS NOT NULL", schema + "." + table)
    )


async def _cancel(connection: EngineConnection, tenant_id: UUID, *, job_id: UUID) -> None:
    """Mark the job cancelled through the side channel."""
    await common.write_job(tenant_id, "cancel_export", job_id=job_id)


async def _iter_entity_rows(
    connection: EngineConnection, schema: str, table: str, tenant_id: UUID
) -> AsyncIterator[list[dict[str, Any]]]:
    """Yield pages of one tenant table, keyset-ordered on id."""
    last: UUID | None = None
    while True:
        rows = await connection.fetch(
            "SELECT * FROM "
            + common.qi(schema)
            + "."
            + common.qi(table)
            + " WHERE tenant_id = $1 AND ($2::uuid IS NULL OR id > $2::uuid)"
            + " ORDER BY id LIMIT $3",
            tenant_id,
            last,
            limits.EXPORT_CHUNK_ROWS,
        )
        if not rows:
            return
        yield [dict(row) for row in rows]
        last = rows[-1]["id"]


async def _single_page(
    connection: EngineConnection, schema: str, table: str, tenant_id: UUID
) -> AsyncIterator[list[dict[str, Any]]]:
    """One page for id-less tables (no loop variable to capture)."""
    yield await _fetch_small_table(connection, schema, table, tenant_id)


async def _fetch_small_table(
    connection: EngineConnection, schema: str, table: str, tenant_id: UUID
) -> list[dict[str, Any]]:
    """Read a small id-less table in one bounded query (roles, counters)."""
    rows = await connection.fetch(
        "SELECT * FROM "
        + common.qi(schema)
        + "."
        + common.qi(table)
        + " WHERE tenant_id = $1 LIMIT $2",
        tenant_id,
        limits.EXTRA_TABLE_PAGE_ROWS,
    )
    return [dict(row) for row in rows]


async def _write_ndjson_file(
    zf: zipfile.ZipFile,
    arcname: str,
    rows_pages: AsyncIterator[list[dict[str, Any]]],
    types: dict[str, str],
) -> dict[str, Any]:
    """Stream pages of rows into one ZIP entry; return rows/deleted/sha256."""
    total = 0
    deleted = 0
    with zf.open(arcname, "w", force_zip64=True) as raw:
        writer = common.HashWriter(raw)
        async for rows in rows_pages:
            for row in rows:
                mapping = dict(row)
                writer.write(common.row_to_json(mapping, types))
                total += 1
                if mapping.get("deleted_at") is not None:
                    deleted += 1
        digest = writer.hexdigest()
    return {"rows": total, "deleted": deleted, "sha256": digest, "file": arcname}


def _export_readme(excluded: list[dict[str, str]]) -> str:
    """Human-readable format description shipped as ``README.txt``."""
    lines = [
        "JustERP tenant export (issue #71, ARCHITECTURE.md section 19)",
        "=====================================================",
        "One ZIP per export. Every `*.ndjson` file holds one JSON object per",
        "line with the row's columns as stored: numerics encode as strings",
        "(exact, never float), arrays stay JSON arrays, `json`/`jsonb`",
        "columns embed as parsed JSON, UUIDs and timestamps as text,",
        "binary as base64. Soft-deleted rows are included and marked by",
        "their `deleted_at` value, never dropped.",
        "",
        "- entities/<Entity>.ndjson ... one file per entity table of the modules",
        "  enabled for the tenant at export time (kernel entities plus enabled",
        "  modules; parents and child tables each get their own file),",
        "  keyset-ordered by id.",
        "- tables/<schema>.<table>.ndjson ... non-entity tenant tables:",
        "  tenant customizations, module enablement, roles and memberships,",
        "  counters, invitations, notifications, print logs, transfer jobs,",
        "  webhook deliveries.",
        "- audit/change_log.ndjson ... the tenant's audit trail rows",
        "  (tenant, entity, document, action, JSON diff, actor, timestamp).",
        "- attachments.ndjson ... metadata of finalized attachments (no storage",
        "  keys: the blobs live under attachments/files/ and the keys that",
        "  address them in storage are never exported).",
        "- attachments/files/<id>_<filename> ... the stored blobs, streamed",
        "  byte-identical (SHA-256 in the manifest proves it).",
        "- meta/config-as-code.json ... tenant customizations in the",
        "  config-as-code format, only when the config_as_code module is",
        "  enabled for the tenant; otherwise absent (see manifest",
        "  config_as_code.included).",
        "- manifest.json ... tenant, created_at, JustERP version, module list",
        "  and versions, per-table row counts and the SHA-256 of every file,",
        "  plus the `excluded` list below. Verify with: sha256sum of each",
        "  extracted file against its entry.",
        "",
        "Deliberately NOT exported:",
    ]
    for entry in excluded:
        lines.append("- " + entry["table"] + ": " + entry["reason"])
    lines += [
        "",
        "The export file is deleted after the retention window (default 7 days);",
        "download links are short-lived (15 minutes) and optionally one-time-use",
        "(a replayed one-time link answers 409; the file itself stays until",
        "retention deletes it, so an already-issued URL keeps working).",
    ]
    return "\n".join(lines) + "\n"


def _excluded_entries() -> list[dict[str, str]]:
    """Manifest/README/docs exclusion list (pinned by test)."""
    return [
        {"table": schema + "." + table, "reason": reason}
        for schema, table, reason in EXCLUDED_TABLES
    ]


async def _config_as_code_payload(
    engine: common.EngineHandle, tenant_id: UUID
) -> tuple[bool, Any, str]:
    """Tenant customizations in config-as-code format, or the skip reason.

    Returns ``(included, payload, reason)``: the payload when the
    ``config.export`` feature is available for the tenant, otherwise the
    degradation reason. The export runs through the feature's provider
    callable (``ctx.features.call``), so this module never imports
    config_as_code (section 9.12).
    """
    if not await engine.features.available("config.export"):
        return False, None, "config_as_code is not enabled for the tenant (skipped)"
    try:
        # A savepoint: a query that fails in the provider must not lose the export.
        async with engine.tx.connection.transaction():
            payload_config: Any = await engine.features.call(
                "config.export", engine.tx.connection, tenant_id=tenant_id
            )
    except Exception as exc:
        return False, None, "config export failed and was skipped: " + str(exc)
    if is_skipped(payload_config):
        return False, None, "config_as_code is not enabled for the tenant (skipped)"
    # is_dataclass narrows to ``DataclassInstance | type[DataclassInstance]``;
    # exclude the class itself so asdict sees only an instance.
    if is_dataclass(payload_config) and not isinstance(payload_config, type):
        payload = asdict(payload_config)
    else:
        payload = dict(payload_config)
    return True, payload, "exported with the tenant's enabled config kinds"


def _is_excluded(entity: dict[str, Any]) -> bool:
    """Whether the entity's table is one the export deliberately leaves out."""
    schema, _, table = str(entity["table_name"]).partition(".")
    return any((schema, table) == (s, t) for s, t, _ in EXCLUDED_TABLES)


async def _export_entities(
    zf: zipfile.ZipFile,
    engine: common.EngineHandle,
    entities: list[dict[str, Any]],
    files: dict[str, Any],
    row_counts: dict[str, Any],
    progress: _Progress,
) -> None:
    """Stream every enabled entity table (parents and children) into the ZIP."""
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    for entity in entities:
        if await progress.cancelled():
            await progress.cancel()
            raise ExportCancelled(str(progress.job_id))
        schema, _, table = str(entity["table_name"]).partition(".")
        if _is_excluded(entity):
            # Deliberately NOT exported (secrets, transient state): the
            # manifest names the exclusion with its reason instead.
            continue
        arcname = common.zip_name("entities", str(entity["key"]) + ".ndjson")
        types = await common.column_types(connection, schema, table)
        stats = await _write_ndjson_file(
            zf, arcname, _iter_entity_rows(connection, schema, table, tenant_id), types
        )
        stats["table"] = entity["table_name"]
        files[str(entity["key"])] = stats
        row_counts[str(entity["key"])] = {"rows": stats["rows"], "deleted": stats["deleted"]}
        await progress.advanced(row_counts)


async def _iter_audit_rows(
    connection: EngineConnection, tenant_id: UUID
) -> AsyncIterator[list[dict[str, Any]]]:
    """Yield tenant audit pages, skipping deliberately excluded tables.

    ``audit.change_log.entity`` carries ``schema.table`` (see the audit
    trigger), so the same exclusion list that keeps secrets out of the
    entity files keeps them out of the history too.
    """
    excluded = [schema + "." + table for schema, table, _ in EXCLUDED_TABLES]
    last: UUID | None = None
    while True:
        rows = await connection.fetch(
            "SELECT * FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity <> ALL($2::text[])"
            " AND ($3::uuid IS NULL OR id > $3::uuid)"
            " ORDER BY id LIMIT $4",
            tenant_id,
            excluded,
            last,
            limits.EXPORT_CHUNK_ROWS,
        )
        if not rows:
            return
        yield [dict(row) for row in rows]
        last = rows[-1]["id"]


async def _export_audit(
    zf: zipfile.ZipFile,
    engine: common.EngineHandle,
    files: dict[str, Any],
    row_counts: dict[str, Any],
    progress: _Progress,
) -> None:
    """Append the tenant's audit trail (section 19).

    Every entry is included except rows for deliberately excluded tables
    (the same secrets-bearing tables the entity loop skips).
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    if await progress.cancelled():
        await progress.cancel()
        raise ExportCancelled(str(progress.job_id))
    types = await common.column_types(connection, "audit", "change_log")
    stats = await _write_ndjson_file(
        zf,
        "audit/change_log.ndjson",
        _iter_audit_rows(connection, tenant_id),
        types,
    )
    stats["table"] = "audit.change_log"
    files["audit.change_log"] = stats
    row_counts["audit.change_log"] = {"rows": stats["rows"], "deleted": 0}
    await progress.advanced(row_counts)


async def _export_extra_tables(
    zf: zipfile.ZipFile,
    engine: common.EngineHandle,
    files: dict[str, Any],
    row_counts: dict[str, Any],
    progress: _Progress,
) -> None:
    """Append the non-entity tenant tables (identity, RBAC, logs, jobs)."""
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    for schema, table in EXTRA_TABLES:
        if not await table_exists(connection, schema, table):
            continue
        if await progress.cancelled():
            await progress.cancel()
            raise ExportCancelled(str(progress.job_id))
        key = schema + "." + table
        arcname = common.zip_name("tables", key + ".ndjson")
        types = await common.column_types(connection, schema, table)
        if "id" in types:
            pages = _iter_entity_rows(connection, schema, table, tenant_id)
        else:
            pages = _single_page(connection, schema, table, tenant_id)
        stats = await _write_ndjson_file(zf, arcname, pages, types)
        stats["table"] = key
        files[key] = stats
        row_counts[key] = {"rows": stats["rows"], "deleted": stats["deleted"]}
        await progress.advanced(row_counts)


async def _export_identity(
    zf: zipfile.ZipFile,
    engine: common.EngineHandle,
    files: dict[str, Any],
    row_counts: dict[str, Any],
    progress: _Progress,
) -> None:
    """Append the tenant row itself and its member users (no credentials)."""
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    if await progress.cancelled():
        await progress.cancel()
        raise ExportCancelled(str(progress.job_id))
    tenant_rows = await connection.fetch("SELECT * FROM core.tenant WHERE id = $1", tenant_id)
    # Explicit user columns: active_tenant_id names another tenant (the
    # member's current one) and must never leave in the file.
    user_rows = await connection.fetch(
        'SELECT u.id, u.display_name, u.created_at FROM core."user" AS u'
        " JOIN core.tenant_member AS m ON m.user_id = u.id"
        " WHERE m.tenant_id = $1",
        tenant_id,
    )
    tenant_types = await common.column_types(connection, "core", "tenant")
    user_types = await common.column_types(connection, "core", "user")

    async def _tenant_page() -> AsyncIterator[list[dict[str, Any]]]:
        yield [dict(row) for row in tenant_rows]

    async def _user_page() -> AsyncIterator[list[dict[str, Any]]]:
        yield [dict(row) for row in user_rows]

    for key, _schema, _table, pages, types in (
        ("core.tenant", "core", "tenant", _tenant_page(), tenant_types),
        ("core.user", "core", "user", _user_page(), user_types),
    ):
        arcname = common.zip_name("tables", key + ".ndjson")
        stats = await _write_ndjson_file(zf, arcname, pages, types)
        stats["table"] = key
        files[key] = stats
        row_counts[key] = {"rows": stats["rows"], "deleted": stats["deleted"]}
        await progress.advanced(row_counts)


class _Progress:
    """Per-run progress over the side channel (visible to pollers)."""

    def __init__(self, tenant_id: UUID, job_id: UUID, total: int) -> None:
        self.tenant_id = tenant_id
        self.job_id = job_id
        self.total = total
        self.done = 0

    async def cancelled(self) -> bool:
        """Whether the tenant cancelled (committed side-channel read)."""
        return await common.cancel_requested(self.tenant_id, job_id=self.job_id, kind="export")

    async def cancel(self) -> None:
        """Persist the cancellation."""
        await common.write_job(self.tenant_id, "cancel_export", job_id=self.job_id)

    async def advanced(self, row_counts: dict[str, Any]) -> None:
        """Record one more finished file."""
        self.done += 1
        async with common.side_connection(self.tenant_id) as conn:
            await compliance_tables.report_export_progress(
                conn,
                tenant_id=self.tenant_id,
                job_id=self.job_id,
                done_entities=self.done,
                row_counts=row_counts,
            )


async def _write_attachments(
    zf: zipfile.ZipFile,
    engine: common.EngineHandle,
    skipped: list[dict[str, Any]],
    progress: _Progress,
    *,
    s3: Any,
    s3_settings: Any,
) -> dict[str, Any]:
    """Stream finalized attachment blobs into the ZIP (bounded memory).

    The metadata file carries everything except ``storage_key``
    (server-side addressing never leaves the tenant); blobs stream
    S3 to ZIP off the event loop, never loaded whole. Missing objects are
    recorded in the manifest and skipped, never fatal; oversized ones
    are skipped by policy. Cancellation is honored between blobs.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    types = await common.column_types(connection, "core", "attachment")
    count = 0
    blob_bytes = 0
    blob_digests: dict[str, str] = {}
    meta_arcname = "attachments.ndjson"
    with zf.open(meta_arcname, "w", force_zip64=True) as raw:
        writer = common.HashWriter(raw)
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
                mapping = dict(row)
                writer.write(common.row_to_json(mapping, types))
                count += 1
            last = page[-1]["id"]
        meta_digest = writer.hexdigest()
    if count and await progress.cancelled():
        await progress.cancel()
        raise ExportCancelled(str(progress.job_id))
    if count:
        rows = await connection.fetch(
            "SELECT id, parent_entity, parent_id, filename, size_bytes, storage_key"
            " FROM core.attachment"
            " WHERE tenant_id = $1 AND status = 'attached'"
            " ORDER BY created_at, id",
            tenant_id,
        )
        for row in rows:
            if await progress.cancelled():
                await progress.cancel()
                raise ExportCancelled(str(progress.job_id))
            size = int(row["size_bytes"] or 0)
            if size > limits.MAX_ATTACHMENT_BYTES:
                skipped.append(
                    {"id": str(row["id"]), "reason": str(size) + " bytes exceed the export cap"}
                )
                continue
            arcname = common.zip_name(
                "attachments", "files", str(row["id"]) + "_" + str(row["filename"] or "file")
            )
            try:
                digest = await common.stream_blob_to_zip(
                    s3, s3_settings.bucket, str(row["storage_key"]), zf, arcname
                )
            except Exception as exc:
                skipped.append(
                    {"id": str(row["id"]), "reason": "unreadable in storage: " + str(exc)}
                )
                continue
            blob_digests[str(row["id"])] = digest
            blob_bytes += size
    return {
        "rows": count,
        "sha256": meta_digest,
        "file": meta_arcname,
        "blob_bytes": blob_bytes,
        "blob_sha256": blob_digests,
    }


def _temp_size(tmp: BinaryIO) -> int:
    """Size of a seekable temp file without loading it."""
    tmp.seek(0, io.SEEK_END)
    size = tmp.tell()
    tmp.seek(0)
    return size


async def _check_size_cap(tmp: Any) -> None:
    """Abort the export when the ZIP outgrows the configured ceiling."""
    size = await asyncio.to_thread(_temp_size, tmp)
    if size > limits.MAX_EXPORT_BYTES:
        raise errors.ValidationError(
            "Export exceeds the size cap of " + str(limits.MAX_EXPORT_BYTES) + " bytes;"
            " narrow the tenant data or raise COMPLIANCE_MAX_EXPORT_BYTES",
            field_errors=[{"field": "export", "message": "export is too large"}],
        )


async def _finalize_zip(
    tmp: Any,
    manifest: dict[str, Any],
    excluded: list[dict[str, str]],
) -> None:
    """Append the manifest and README (manifest hashes every file above)."""
    manifest_blob = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    readme_blob = _export_readme(excluded).encode("utf-8")
    await asyncio.to_thread(_append_final_files, tmp, manifest_blob, readme_blob)


def _append_final_files(tmp: Any, manifest_blob: bytes, readme_blob: bytes) -> None:
    """Blocking ZIP appends (always called in a thread)."""
    with zipfile.ZipFile(tmp, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_blob)
        zf.writestr("README.txt", readme_blob)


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


async def _load_job(
    connection: EngineConnection, tenant_id: UUID, job_id: UUID, kind: str
) -> dict[str, Any]:
    """Fetch the job or raise 404; reject wrong kinds and finished runs."""
    try:
        job = await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except compliance_tables.ExportJobNotFound as exc:
        raise errors.NotFound("Unknown export " + str(job_id)) from exc
    if job["kind"] != kind:
        raise errors.ValidationError(
            "Export " + str(job_id) + " is not a " + kind + " export",
            field_errors=[{"field": "kind", "message": "expected a " + kind + " export"}],
        )
    if job["status"] == "cancelled":
        raise ExportCancelled(str(job_id))
    if job["status"] not in ("queued", "running", "failed"):
        raise errors.ValidationError(
            "Export " + str(job_id) + " already finished (status " + str(job["status"]) + ")",
            field_errors=[{"field": "job", "message": "this export already finished"}],
        )
    return job


async def run_full_export(
    engine: common.EngineHandle,
    job_id: UUID,
    *,
    s3: Any,
    s3_settings: Any,
    include_attachments: bool = True,
) -> dict[str, Any]:
    """Run a full-tenant export inline and store the ZIP in S3 (issue #71).

    Created by ``POST /compliance/exports`` and executed by
    ``POST /compliance/exports/{id}/run`` in the request: keyset-paged
    reads inside the tenant-scoped request transaction stream into a ZIP on local
    disk (bounded memory), progress and cancellation flow through the side
    channel between files, and the finished ZIP uploads to the tenant
    prefix. Raises :class:`ExportCancelled` when the tenant cancels (the
    job row already says ``cancelled``); any other failure marks the job
    ``failed`` and re-raises.
    """
    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    await _load_job(connection, tenant_id, job_id, "full")
    if await common.cancel_requested(tenant_id, job_id=job_id, kind="export"):
        await common.write_job(tenant_id, "cancel_export", job_id=job_id)
        raise ExportCancelled(str(job_id))

    entities = await list_export_entities(connection, tenant_id)
    # Excluded tables write no file, so they are not part of the progress.
    total_files = sum(1 for item in entities if not _is_excluded(item)) + 2
    for schema, table in EXTRA_TABLES:
        if await table_exists(connection, schema, table):
            total_files += 1
    total_files += 2  # identity tables (tenant row + member users)
    await common.write_job(tenant_id, "start_export", job_id=job_id, total_entities=total_files)
    progress = _Progress(tenant_id, job_id, total_files)
    row_counts: dict[str, Any] = {}
    files: dict[str, dict[str, Any]] = {}
    skipped_attachments: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryFile(prefix="compliance-export-") as tmp:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                await _export_entities(zf, engine, entities, files, row_counts, progress)
                await _check_size_cap(tmp)
                await _export_audit(zf, engine, files, row_counts, progress)
                await _check_size_cap(tmp)
                await _export_extra_tables(zf, engine, files, row_counts, progress)
                await _check_size_cap(tmp)
                await _export_identity(zf, engine, files, row_counts, progress)
                if include_attachments:
                    stats = await _write_attachments(
                        zf, engine, skipped_attachments, progress, s3=s3, s3_settings=s3_settings
                    )
                else:
                    with zf.open("attachments.ndjson", "w", force_zip64=True):
                        pass
                    stats = {
                        "rows": 0,
                        "sha256": hashlib.sha256(b"").hexdigest(),
                        "file": "attachments.ndjson",
                        "blob_bytes": 0,
                        "blob_sha256": {},
                    }
                    skipped_attachments.append(
                        {"id": "*", "reason": "attachments excluded by request"}
                    )
                stats["table"] = "core.attachment"
                files["core.attachment"] = stats
                row_counts["core.attachment"] = {"rows": stats["rows"], "deleted": 0}
                await progress.advanced(row_counts)
                await _check_size_cap(tmp)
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
                modules = [{"name": "core", "version": common.platform_version()}]
                for module in sorted({str(item["module"]) for item in entities} - {"core"}):
                    modules.append({"name": module, "version": versions.get(module, "unknown")})
                left_out = await common.entities_left_out(engine)
                excluded = [
                    *_excluded_entries(),
                    *({"table": key, "reason": _MADE_IN_THE_APP} for key in left_out),
                ]
                manifest = {
                    "format": "justerp-tenant-export",
                    "format_version": 1,
                    "tenant": str(tenant_id),
                    "created_at": datetime.now(UTC).isoformat(),
                    "justerp_version": common.platform_version(),
                    "modules": modules,
                    "entities": files,
                    "attachments_skipped": skipped_attachments,
                    "config_as_code": {"included": included, "reason": reason},
                    "excluded": excluded,
                    "entities_left_out": left_out,
                    "row_counts": row_counts,
                }
            await _finalize_zip(tmp, manifest, excluded)
            file_size = await asyncio.to_thread(_temp_size, tmp)
            if file_size > limits.MAX_EXPORT_BYTES:
                raise errors.ValidationError(
                    "Export exceeds the size cap: narrow the tenant data",
                    field_errors=[{"field": "export", "message": "export is too large"}],
                )
            file_sha256 = await asyncio.to_thread(_temp_sha256, tmp)
            key = common.export_storage_key(tenant_id, job_id)
            _require_storage(s3_settings)
            await common.upload_fileobj(s3, s3_settings.bucket, key, tmp, "application/zip")
            await common.write_job(
                tenant_id,
                "finish_export",
                job_id=job_id,
                row_counts=row_counts,
                manifest=dict(manifest, file=key, size=file_size, sha256=file_sha256),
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
        await common.write_job(tenant_id, "fail_export", job_id=job_id, error=str(exc))
        raise


async def run_subject_export(
    engine: common.EngineHandle,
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
    SQL scoped by tenant_id, like the full export). Sizes accumulate per section so
    an oversized history aborts before the 10 MB cap is hit.
    """
    from erp_core.sdk import read_document

    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    await _load_job(connection, tenant_id, job_id, "subject")
    await common.write_job(tenant_id, "start_export", job_id=job_id, total_entities=1)
    try:
        if await common.cancel_requested(tenant_id, job_id=job_id, kind="export"):
            await common.write_job(tenant_id, "cancel_export", job_id=job_id)
            raise ExportCancelled(str(job_id))
        document = await read_document(engine, entity_key, document_id)
        compiled = await _subject_compiled(engine, entity_key)
        # The document carries the table fields the caller may see: rows of a
        # hidden one stay out, like the field itself.
        children = await _subject_children(engine, compiled, document_id, visible=set(document))
        linked, skipped_entities = await _subject_linked(engine, entity_key, document_id)
        deleted_values = await _subject_deleted_values(
            engine, entity_key, document_id, children, linked
        )
        row_counts = {entity_key: 1}
        for key, items in children.items():
            row_counts[key] = len(items)
        for key, items in linked.items():
            row_counts[key] = len(items)
        name = common.sanitize_segment("subject-" + entity_key + "-" + str(document_id) + ".json")
        payload = _subject_payload(
            entity_key, document_id, document, children, linked, deleted_values
        )
        manifest = {
            "format": "justerp-subject-export",
            "format_version": 1,
            "tenant": str(tenant_id),
            "created_at": datetime.now(UTC).isoformat(),
            "justerp_version": common.platform_version(),
            "subject": {"entity": entity_key, "id": str(document_id)},
            "row_counts": row_counts,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "skipped_entities": skipped_entities,
            "entities_left_out": await common.entities_left_out(engine),
            "modules_off": await copies.modules_off(engine),
        }
        await _Progress(tenant_id, job_id, 1).advanced(row_counts)
        await common.write_job(
            tenant_id,
            "finish_export",
            job_id=job_id,
            row_counts=row_counts,
            manifest=manifest,
            storage_key=None,
            result_data=payload,
            result_name=name,
            file_size=len(payload),
            file_sha256=manifest["sha256"],
        )
        return await compliance_tables.get_export(connection, tenant_id=tenant_id, job_id=job_id)
    except ExportCancelled:
        raise
    except Exception as exc:
        await common.write_job(tenant_id, "fail_export", job_id=job_id, error=str(exc))
        raise


async def _subject_compiled(engine: common.EngineHandle, entity_key: str) -> Any:
    """Compiled metadata for the subject root (404 for unknown entities)."""
    from erp_core.metadata.compiler import get_compiled_entity

    try:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
    except errors.NotFound as exc:
        raise errors.NotFound("Unknown entity " + entity_key) from exc
    return compiled


async def _subject_children(
    engine: common.EngineHandle, compiled: Any, document_id: UUID, *, visible: set[str]
) -> dict[str, Any]:
    """Child rows of the subject's ``visible`` table fields, keyed by child entity."""
    from erp_core.metadata.compiler import get_compiled_entity, sql_column_map

    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    children: dict[str, Any] = {}
    for field_name, child_key in sql_column_map(compiled)["children"].items():
        if field_name not in visible:
            continue
        child_compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=tenant_id, entity_key=str(child_key)
        )
        schema, _, table = child_compiled.table.partition(".")
        rows = await common.fetch_child_rows(
            connection,
            tenant_id,
            schema=schema,
            table=table,
            parent_id=document_id,
            parent_field=field_name,
        )
        items = [{key: common.jsonable(value, None) for key, value in row.items()} for row in rows]
        children[str(child_key)] = _check_section_size(items)
    return children


async def _subject_linked(
    engine: common.EngineHandle, entity_key: str, document_id: UUID
) -> tuple[dict[str, Any], list[str]]:
    """Rows that link to the subject, permission-checked as the caller.

    Entities the caller may not read contribute nothing: they are
    skipped (and named in the manifest) instead of failing the export.
    """
    import json as _json

    linked: dict[str, Any] = {}
    skipped: list[str] = []
    for target in await common.link_targets(engine, entity_key):
        try:
            items: list[Any] = []
            async for page in common.paged_list(
                engine,
                target.entity,
                filters=_json.dumps({"field": target.field, "op": "=", "value": str(document_id)}),
                fields=None,
            ):
                items.extend(page)
        except (errors.NotFound, errors.PermissionDenied):
            skipped.append(target.entity)
            continue
        linked[target.entity + "#" + target.field] = _check_section_size(items)
    return linked, skipped


async def _subject_deleted_values(
    engine: common.EngineHandle,
    entity_key: str,
    document_id: UUID,
    children: dict[str, Any],
    linked: dict[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """What the exported records still hold of deleted custom fields.

    No document shows these values, but they are stored: by entity, record id
    and field name.
    """
    records: dict[str, set[UUID]] = {entity_key: {document_id}}
    for key, items in (children | linked).items():
        entity = key.partition("#")[0]
        records.setdefault(entity, set()).update(UUID(str(item["id"])) for item in items)
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for entity, ids in records.items():
        schema, _, table = (await _subject_compiled(engine, entity)).table.partition(".")
        live = await live_custom_fields(
            engine.tx.connection, tenant_id=engine.tenant_id, entity_key=entity
        )
        rows = await engine.tx.connection.fetch(
            "SELECT id, custom FROM "
            + common.qi(schema)
            + "."
            + common.qi(table)
            + " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id",
            engine.tenant_id,
            list(ids),
        )
        for row in rows:
            values = common.deleted_field_values(common.parse_custom(row["custom"]), live)
            if values:
                found.setdefault(entity, {})[str(row["id"])] = values
    return found


def _check_section_size(items: list[Any]) -> list[Any]:
    """Abort an oversized subject history before the inline cap is hit."""
    blob = (json.dumps(items, sort_keys=True, default=str) + "\n").encode("utf-8")
    if len(blob) > limits.SUBJECT_INLINE_MAX_BYTES:
        raise errors.ValidationError(
            "Subject export is "
            + str(len(blob))
            + " bytes (cap "
            + str(limits.SUBJECT_INLINE_MAX_BYTES)
            + "): run a full tenant export instead",
            field_errors=[{"field": "scope", "message": "subject history is too large"}],
        )
    return items


def _subject_payload(
    entity_key: str,
    document_id: UUID,
    document: dict[str, Any],
    children: dict[str, Any],
    linked: dict[str, Any],
    deleted_values: dict[str, Any],
) -> bytes:
    """Assemble, size-check and encode the subject JSON."""
    payload = {
        "format": "justerp-subject-export",
        "format_version": 1,
        "subject": {"entity": entity_key, "id": str(document_id)},
        "exported_at": datetime.now(UTC).isoformat(),
        "justerp_version": common.platform_version(),
        "document": {key: common.jsonable(value, None) for key, value in document.items()},
        "children": children,
        "linked": linked,
        "deleted_fields": deleted_values,
    }
    blob = (json.dumps(payload, sort_keys=True, indent=2, default=str) + "\n").encode("utf-8")
    if len(blob) > limits.SUBJECT_INLINE_MAX_BYTES:
        raise errors.ValidationError(
            "Subject export is "
            + str(len(blob))
            + " bytes (cap "
            + str(limits.SUBJECT_INLINE_MAX_BYTES)
            + "): run a full tenant export instead",
            field_errors=[{"field": "scope", "message": "subject history is too large"}],
        )
    return blob
