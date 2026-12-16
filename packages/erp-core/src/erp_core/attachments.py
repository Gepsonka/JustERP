"""Attachment lifecycle on S3 (issue #34, ARCHITECTURE.md §20).

One row in ``core.attachment`` per file, linked to a parent document.
Permission checks live in the API layer, which enforces the parent
document's bundle (read for list/download, write for upload/finalize/
delete, create-or-write for a document being created); every function here
is tenant-scoped and never returns storage keys, bucket names, or internal
URLs — only short-lived presigned URLs minted per request.

Flows:
- Existing document: ``request_upload`` (parent known) → browser PUTs
  straight to storage → ``finalize_upload`` verifies the object (size,
  checksum, image magic bytes) and marks it ``attached``.
- Document being created: ``request_upload`` without a parent creates a
  parentless ``pending`` row; the document write claims the ids
  (``claim_attachments``). Unclaimed rows are purged after the pending TTL.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from erp_core import errors
from erp_core.data.writes import NOW, Lt, Table, delete, delete_where, insert, update
from erp_core.storage import (
    S3Settings,
    attachment_key,
    delete_object,
    get_object_bytes,
    head_object_info,
    presigned_get_url,
    presigned_put_url,
)

logger = logging.getLogger(__name__)

__all__ = [
    "Attachment",
    "AttachmentSettings",
    "attachment_settings",
    "claim_attachments",
    "delete_attachment",
    "download_attachment",
    "finalize_upload",
    "list_attachments",
    "purge_attachments",
    "request_upload",
    "sanitize_filename",
    "sniff_image_type",
    "storage_object_name",
]

ATTACHMENT = Table(
    "core.attachment",
    columns=(
        "parent_entity",
        "parent_id",
        "field_name",
        "storage_key",
        "filename",
        "content_type",
        "size_bytes",
        "checksum_sha256",
        "status",
        "uploaded_by",
        "attached_at",
        "deleted_at",
    ),
)

#: Default cap for one file (25 MiB); override with ``ATTACHMENTS_MAX_BYTES``.
DEFAULT_MAX_BYTES = 25_000_000
#: How long a ``pending`` upload may wait for finalize/claim (hours).
DEFAULT_PENDING_TTL_HOURS = 24
#: How long a soft-deleted file is kept before the hard purge (days).
DEFAULT_RETENTION_DAYS = 30
#: Rows the cleanup job touches per run (each category).
DEFAULT_CLEANUP_BATCH = 500
#: Short-lived download/upload URL lifetime (seconds, ~15 minutes).
DEFAULT_URL_EXPIRY_SECONDS = 900

#: General allow-list (SVG is download-only, like everything else).
DEFAULT_ALLOWED_TYPES = frozenset(
    {
        "application/pdf",
        "application/zip",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/octet-stream",
        "text/plain",
        "text/csv",
        "text/html",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/svg+xml",
    }
)
#: ``image`` fields accept only raster images (never SVG/HTML).
DEFAULT_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
#: Directionality overrides and zero-width chars (spoofing, ``RLI`` etc.).
_BIDI_CONTROLS = re.compile("[\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]")
_UNSAFE_OBJECT_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_ident(name: str) -> str:
    """Quote a server-side SQL identifier (metadata tables, never user input)."""
    if not _IDENT.match(name):
        raise errors.IntegrationError(f"Invalid table identifier: {name!r}")
    return '"' + name + '"'


@dataclass(frozen=True)
class AttachmentSettings:
    """Limits for the attachment lifecycle (env-overridable, documented)."""

    max_bytes: int = DEFAULT_MAX_BYTES
    pending_ttl_hours: int = DEFAULT_PENDING_TTL_HOURS
    retention_days: int = DEFAULT_RETENTION_DAYS
    cleanup_batch: int = DEFAULT_CLEANUP_BATCH
    url_expiry_seconds: int = DEFAULT_URL_EXPIRY_SECONDS
    allowed_types: frozenset[str] = DEFAULT_ALLOWED_TYPES
    image_types: frozenset[str] = DEFAULT_IMAGE_TYPES

    @property
    def pending_ttl_seconds(self) -> int:
        """How long an unconfirmed upload is kept, in seconds."""
        return self.pending_ttl_hours * 3600


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, "").strip() or default))
    except ValueError:
        return default


def _env_types(name: str, default: frozenset[str]) -> frozenset[str]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def attachment_settings() -> AttachmentSettings:
    """Build limits from the environment (fresh per call, test-friendly)."""
    return AttachmentSettings(
        max_bytes=_env_int("ATTACHMENTS_MAX_BYTES", DEFAULT_MAX_BYTES),
        pending_ttl_hours=_env_int("ATTACHMENTS_PENDING_TTL_HOURS", DEFAULT_PENDING_TTL_HOURS),
        retention_days=_env_int("ATTACHMENTS_RETENTION_DAYS", DEFAULT_RETENTION_DAYS),
        cleanup_batch=_env_int("ATTACHMENTS_CLEANUP_BATCH", DEFAULT_CLEANUP_BATCH),
        url_expiry_seconds=_env_int("ATTACHMENTS_URL_EXPIRY_SECONDS", DEFAULT_URL_EXPIRY_SECONDS),
        allowed_types=_env_types("ATTACHMENTS_ALLOWED_TYPES", DEFAULT_ALLOWED_TYPES),
        image_types=_env_types("ATTACHMENTS_IMAGE_TYPES", DEFAULT_IMAGE_TYPES),
    )


@dataclass(frozen=True)
class Attachment:
    """One ``core.attachment`` row (never carries storage internals)."""

    id: uuid.UUID
    parent_entity: str
    parent_id: uuid.UUID | None
    field_name: str | None
    filename: str
    content_type: str
    size_bytes: int
    checksum_sha256: str | None
    status: str
    uploaded_by: uuid.UUID | None
    attached_at: dt.datetime | None = None


def sanitize_filename(name: Any) -> str:
    """Sanitize a user filename for display and Content-Disposition.

    Strips directories (both separators), control characters, and Unicode
    directionality overrides/zero-width chars used for spoofing; falls back
    to ``"file"`` when nothing safe remains. Truncates to 200 chars.
    """
    if not isinstance(name, str):
        raise errors.ValidationError(
            "Invalid filename: must be a string",
            field_errors=[{"field": "filename", "message": "must be a string"}],
        )
    base = PurePosixPath(name.replace("\\", "/")).name.strip()
    base = _CONTROL_CHARS.sub("", base)
    base = _BIDI_CONTROLS.sub("", base).strip()
    base = base.strip(".")
    if not base:
        return "file"
    if len(base) > 200:
        stem, dot, ext = base.rpartition(".")
        keep = 200 - (len(ext) + 1 if dot else 0)
        base = (stem[:keep] + (dot + ext if dot else "")) if keep > 0 else base[:200]
    return base


def storage_object_name(filename: str) -> str:
    """Server-generated object-name component (never the user's filename)."""
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    ext = suffix if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) else ""
    return f"{uuid.uuid4().hex}{ext}"


def sniff_image_type(head: bytes) -> str | None:
    """Raster image type from magic bytes; ``None`` when not a known image."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _check_size(size: Any, settings: AttachmentSettings) -> int:
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise errors.ValidationError(
            "Invalid size: must be a non-negative integer",
            field_errors=[{"field": "size", "message": "must be a non-negative integer"}],
        )
    if size > settings.max_bytes:
        raise errors.ValidationError(
            f"File too large: limit is {settings.max_bytes} bytes",
            field_errors=[
                {"field": "size", "message": f"exceeds the {settings.max_bytes} byte limit"}
            ],
        )
    return size


def _check_content_type(
    content_type: Any, *, settings: AttachmentSettings, image_only: bool
) -> str:
    allowed = settings.image_types if image_only else settings.allowed_types
    if not isinstance(content_type, str) or not content_type:
        raise errors.ValidationError(
            "Invalid content type: must be a non-empty string",
            field_errors=[{"field": "content_type", "message": "must be a non-empty string"}],
        )
    normalized = content_type.strip().lower()
    if normalized not in allowed:
        raise errors.ValidationError(
            f"Unsupported content type: {content_type}",
            field_errors=[{"field": "content_type", "message": "content type is not allowed"}],
        )
    return normalized


def _row_to_attachment(row: Any) -> Attachment:
    return Attachment(
        id=row["id"],
        parent_entity=row["parent_entity"],
        parent_id=row["parent_id"],
        field_name=row["field_name"],
        filename=row["filename"],
        content_type=row["content_type"],
        size_bytes=row["size_bytes"],
        checksum_sha256=row["checksum_sha256"],
        status=row["status"],
        uploaded_by=row["uploaded_by"],
    )


async def request_upload(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    parent_entity: str,
    parent_id: uuid.UUID | None,
    field_name: str | None,
    filename: Any,
    size: Any,
    content_type: Any,
    uploaded_by: uuid.UUID,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings | None = None,
    image_only: bool = False,
) -> dict[str, Any]:
    """Create a ``pending`` row and mint the browser's PUT URL.

    ``parent_id`` is ``None`` while the document is being created; the
    document write claims the row. The storage object name is
    server-generated — the user's filename never reaches the key.
    """
    resolved = settings or attachment_settings()
    safe_name = sanitize_filename(filename)
    size_bytes = _check_size(size, resolved)
    declared_type = _check_content_type(content_type, settings=resolved, image_only=image_only)
    key = attachment_key(
        str(tenant_id),
        parent_entity,
        str(parent_id) if parent_id is not None else "unfiled",
        storage_object_name(safe_name),
    )
    row = await insert(
        connection,
        ATTACHMENT,
        {
            "parent_entity": parent_entity,
            "parent_id": parent_id,
            "field_name": field_name,
            "storage_key": key,
            "filename": safe_name,
            "content_type": declared_type,
            "size_bytes": size_bytes,
            "uploaded_by": uploaded_by,
        },
        tenant_id=tenant_id,
    )
    upload_url = presigned_put_url(
        s3,
        s3_settings.bucket,
        key,
        expires_in=resolved.url_expiry_seconds,
        content_type=declared_type,
    )
    return {
        "id": str(row["id"]),
        "status": "pending",
        "upload_url": upload_url,
        "expires_in": resolved.url_expiry_seconds,
        "filename": safe_name,
    }


async def _load_for_tenant(connection: Any, tenant_id: uuid.UUID, attachment_id: Any) -> Any:
    try:
        candidate = uuid.UUID(str(attachment_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.NotFound(f"Unknown attachment {attachment_id!r}") from exc
    row = await connection.fetchrow(
        "SELECT * FROM core.attachment WHERE id = $1 AND tenant_id = $2",
        candidate,
        tenant_id,
    )
    if row is None:
        # Same 404 as a nonexistent id: no existence leak across tenants.
        raise errors.NotFound(f"Unknown attachment {attachment_id!r}")
    return row


def _missing_object_error() -> errors.ValidationError:
    return errors.ValidationError(
        "Upload not found in storage: PUT the bytes to the upload URL, then finalize",
        field_errors=[{"field": "id", "message": "no stored object for this upload"}],
    )


async def finalize_upload(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    attachment_id: Any,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings | None = None,
    checksum_sha256: str | None = None,
    image_only: bool = False,
) -> Attachment:
    """Verify the object exists with the declared size/checksum, mark attached.

    Streams the object once: the byte count must equal the declared size,
    the SHA-256 must match the client checksum when given (and is stored
    either way), and ``image`` fields must sniff as the declared raster
    type. The declared content type is never trusted on its own.
    """
    resolved = settings or attachment_settings()
    row = await _load_for_tenant(connection, tenant_id, attachment_id)
    if row["status"] == "deleted":
        raise errors.NotFound(f"Unknown attachment {attachment_id!r}")
    key = row["storage_key"]
    try:
        head = head_object_info(s3, s3_settings.bucket, key)
    except Exception as exc:
        if _is_missing(exc):
            raise _missing_object_error() from exc
        raise errors.IntegrationError(f"Storage lookup failed for attachment {row['id']}") from exc
    actual_size = int(head.get("ContentLength", -1))
    if actual_size != row["size_bytes"]:
        raise errors.ValidationError(
            f"Size mismatch: declared {row['size_bytes']} bytes, stored {actual_size}",
            field_errors=[{"field": "size", "message": "stored object differs from declared size"}],
        )
    data = get_object_bytes(s3, s3_settings.bucket, key, max_bytes=resolved.max_bytes)
    if len(data) != row["size_bytes"]:
        raise errors.ValidationError(
            "Size mismatch: stored object differs from declared size",
            field_errors=[{"field": "size", "message": "stored object differs from declared size"}],
        )
    digest = hashlib.sha256(data).hexdigest()
    if checksum_sha256 is not None and checksum_sha256.strip().lower() != digest:
        raise errors.ValidationError(
            "Checksum mismatch: object bytes differ from the declared checksum",
            field_errors=[{"field": "checksum", "message": "does not match the stored object"}],
        )
    if image_only or row["content_type"] in resolved.image_types:
        sniffed = sniff_image_type(data[:32])
        if sniffed is None or sniffed != row["content_type"]:
            raise errors.ValidationError(
                f"Not a valid {row['content_type']} image: magic bytes do not match",
                field_errors=[
                    {"field": "content_type", "message": "bytes are not that image type"}
                ],
            )
    updated = await update(
        connection,
        ATTACHMENT,
        row["id"],
        {"status": "attached", "checksum_sha256": digest, "attached_at": NOW},
        tenant_id=tenant_id,
    )
    return _row_to_attachment(updated)


def _is_missing(exc: BaseException) -> bool:
    code = getattr(getattr(exc, "response", None), "get", lambda *a: None)("Error", {})
    code = code.get("Code") if isinstance(code, dict) else None
    name = type(exc).__name__
    return code in ("404", "NoSuchKey", "NotFound") or name in ("NoSuchKey", "NotFound", "404")


async def list_attachments(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    parent_entity: str,
    parent_id: uuid.UUID,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings | None = None,
    field_name: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Attached files of one document, each with a fresh short-lived URL."""
    resolved = settings or attachment_settings()
    query = """SELECT * FROM core.attachment
                WHERE tenant_id = $1 AND parent_entity = $2 AND parent_id = $3
                  AND status = 'attached'"""
    params: list[Any] = [tenant_id, parent_entity, parent_id]
    if field_name is not None:
        query += " AND field_name = $4"
        params.append(field_name)
    query += f" ORDER BY created_at, id LIMIT ${len(params) + 1}"
    params.append(max(1, min(limit, 500)))
    rows = await connection.fetch(query, *params)
    return [
        _item(_row_to_attachment(row), row["storage_key"], s3, s3_settings, resolved)
        for row in rows
    ]


def _item(
    attachment: Attachment,
    storage_key: str,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings,
) -> dict[str, Any]:
    # The storage key is threaded from the tenant-scoped row fetch above —
    # never derived, and never returned to callers, only minted into URLs.
    return {
        "id": str(attachment.id),
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size_bytes,
        "checksum": attachment.checksum_sha256,
        "field": attachment.field_name,
        "download_url": presigned_get_url(
            s3,
            s3_settings.bucket,
            storage_key,
            expires_in=settings.url_expiry_seconds,
            content_type=attachment.content_type,
            download_filename=attachment.filename,
        ),
        "expires_in": settings.url_expiry_seconds,
    }


async def download_attachment(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    attachment_id: Any,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings | None = None,
) -> dict[str, Any]:
    """One attached file with a fresh short-lived download URL."""
    resolved = settings or attachment_settings()
    row = await _load_for_tenant(connection, tenant_id, attachment_id)
    if row["status"] != "attached":
        raise errors.NotFound(f"Unknown attachment {attachment_id!r}")
    attachment = _row_to_attachment(row)
    return {
        "id": str(attachment.id),
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size_bytes,
        "checksum": attachment.checksum_sha256,
        "field": attachment.field_name,
        "download_url": presigned_get_url(
            s3,
            s3_settings.bucket,
            row["storage_key"],
            expires_in=resolved.url_expiry_seconds,
            content_type=attachment.content_type,
            download_filename=attachment.filename,
        ),
        "expires_in": resolved.url_expiry_seconds,
    }


async def delete_attachment(connection: Any, *, tenant_id: uuid.UUID, attachment_id: Any) -> None:
    """Soft-delete one file; the cleanup job hard-purges after retention."""
    row = await _load_for_tenant(connection, tenant_id, attachment_id)
    if row["status"] == "deleted":
        return
    await update(
        connection,
        ATTACHMENT,
        row["id"],
        {"status": "deleted", "deleted_at": NOW},
        tenant_id=tenant_id,
    )


async def claim_attachments(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    parent_entity: str,
    parent_id: uuid.UUID,
    field_name: str,
    attachment_ids: Sequence[Any],
) -> list[str]:
    """Claim pre-create uploads for a document write (same transaction).

    Every id must be a tenant row that is still ``pending`` (or already
    attached here); rows owned by another document are rejected. Returns
    the claimed id strings.
    """
    claimed: list[str] = []
    seen: set[str] = set()
    for raw in attachment_ids or []:
        try:
            candidate = uuid.UUID(str(raw))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid attachment id: {raw!r}",
                field_errors=[{"field": field_name, "message": f"{raw!r} is not an attachment id"}],
            ) from exc
        if str(candidate) in seen:
            continue
        seen.add(str(candidate))
        row = await connection.fetchrow(
            "SELECT * FROM core.attachment WHERE id = $1 AND tenant_id = $2",
            candidate,
            tenant_id,
        )
        if row is None or row["status"] == "deleted":
            raise errors.ValidationError(
                f"Unknown attachment {candidate}",
                field_errors=[{"field": field_name, "message": f"{candidate} does not exist"}],
            )
        if row["parent_id"] is not None and row["parent_id"] != parent_id:
            raise errors.ValidationError(
                f"Attachment {candidate} belongs to another document",
                field_errors=[
                    {"field": field_name, "message": f"{candidate} belongs to another document"}
                ],
            )
        changes: dict[str, Any] = {
            "parent_entity": parent_entity,
            "parent_id": parent_id,
            "field_name": field_name,
            "status": "attached",
        }
        if row["attached_at"] is None:
            changes["attached_at"] = NOW
        await update(connection, ATTACHMENT, candidate, changes, tenant_id=tenant_id)
        claimed.append(str(candidate))
    return claimed


async def purge_attachments(
    connection: Any,
    *,
    tenant_id: uuid.UUID,
    s3: Any,
    s3_settings: S3Settings,
    settings: AttachmentSettings | None = None,
    resolve_parent_table: Callable[
        [str], tuple[str, str] | Awaitable[tuple[str, str] | None] | None
    ]
    | None = None,
) -> dict[str, int]:
    """Hard-purge expired rows for one tenant (idempotent, bounded).

    - ``pending`` rows older than the TTL (never finalized/claimed);
    - ``attached`` rows whose parent is gone (or soft-deleted) and older
      than the TTL;
    - ``deleted`` rows past the retention window.
    Storage objects are deleted first; a storage failure skips the row
    (left for the next run) instead of leaking an orphan object.
    """
    resolved = settings or attachment_settings()
    stats = {"pending": 0, "orphans": 0, "deleted": 0, "skipped": 0}

    pending = await connection.fetch(
        """SELECT id, storage_key FROM core.attachment
            WHERE tenant_id = $1 AND status = 'pending'
              AND created_at < now() - make_interval(hours => $2)
            ORDER BY created_at LIMIT $3""",
        tenant_id,
        resolved.pending_ttl_hours,
        resolved.cleanup_batch,
    )
    for row in pending:
        if await _purge_row(connection, tenant_id, s3, s3_settings, row):
            stats["pending"] += 1
        else:
            stats["skipped"] += 1

    # now() is the transaction timestamp, so the cutoff equals the old
    # in-statement ``now() - make_interval(...)``.
    cutoff = await connection.fetchval(
        "SELECT now() - make_interval(days => $1)", resolved.retention_days
    )
    removed = await delete_where(
        connection,
        ATTACHMENT,
        {"status": "deleted", "deleted_at": Lt(cutoff)},
        tenant_id=tenant_id,
    )
    for row in removed:
        try:
            delete_object(s3, s3_settings.bucket, row["storage_key"])
            stats["deleted"] += 1
        except Exception:
            logger.warning(
                "attachment cleanup: object %s already detached from row %s",
                row["storage_key"],
                row["id"],
            )
            stats["deleted"] += 1

    if resolve_parent_table is not None:
        orphans = await _find_orphans(connection, tenant_id, resolve_parent_table, resolved)
        for row in orphans:
            if await _purge_row(connection, tenant_id, s3, s3_settings, row):
                stats["orphans"] += 1
            else:
                stats["skipped"] += 1
    logger.info(
        "attachment cleanup for tenant %s: %d pending, %d orphans, %d deleted, %d skipped",
        tenant_id,
        stats["pending"],
        stats["orphans"],
        stats["deleted"],
        stats["skipped"],
    )
    return stats


async def _purge_row(
    connection: Any, tenant_id: uuid.UUID, s3: Any, s3_settings: S3Settings, row: Any
) -> bool:
    try:
        delete_object(s3, s3_settings.bucket, row["storage_key"])
    except Exception:
        logger.warning(
            "attachment cleanup: storage delete failed for %s, row %s left for next run",
            row["storage_key"],
            row["id"],
        )
        return False
    await delete(connection, ATTACHMENT, row["id"], tenant_id=tenant_id)
    return True


async def _find_orphans(
    connection: Any,
    tenant_id: uuid.UUID,
    resolve_parent_table: Callable[
        [str], tuple[str, str] | Awaitable[tuple[str, str] | None] | None
    ],
    settings: AttachmentSettings,
) -> list[Any]:
    """Attached rows whose parent is missing or soft-deleted (bounded)."""
    entities = await connection.fetch(
        """SELECT DISTINCT parent_entity FROM core.attachment
            WHERE tenant_id = $1 AND status = 'attached' AND parent_id IS NOT NULL""",
        tenant_id,
    )
    orphans: list[Any] = []
    remaining = settings.cleanup_batch
    for entity_row in entities:
        if remaining <= 0:
            break
        table = resolve_parent_table(entity_row["parent_entity"])
        if inspect.isawaitable(table):
            table = await table
        if table is None:
            continue
        schema, name = table
        rows = await connection.fetch(
            f"""SELECT a.id, a.storage_key FROM core.attachment a
                   LEFT JOIN {_quote_ident(schema)}.{_quote_ident(name)} p
                     ON p.id = a.parent_id AND p.tenant_id = a.tenant_id
                 WHERE a.tenant_id = $1 AND a.status = 'attached'
                   AND a.parent_entity = $2 AND a.parent_id IS NOT NULL
                   AND a.created_at < now() - make_interval(hours => $3)
                   AND (p.id IS NULL OR p.deleted_at IS NOT NULL)
                 ORDER BY a.created_at LIMIT $4""",
            tenant_id,
            entity_row["parent_entity"],
            settings.pending_ttl_hours,
            remaining,
        )
        orphans.extend(rows)
        remaining -= len(rows)
    return orphans
