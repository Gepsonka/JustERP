"""Document attachments on RustFS/S3 (issue #34, ``ARCHITECTURE.md`` §20).

``core.attachment`` rows link files to parent documents. Permissions are
inherited from the parent and enforced on every call: upload needs write
(or create, for a document being created) on the parent, finalize needs
the parent visible under the write filter, list and download need read,
delete needs write. Another tenant's attachment id reads as 404, the same
as a nonexistent one. The API never returns storage keys, bucket names or
internal URLs — only short-lived presigned URLs minted per request.

Flows
- Existing document: ``request_upload`` (parent known) → the browser PUTs
  straight to storage → ``finalize_upload`` verifies the object (size,
  checksum, image magic bytes) and marks it ``attached``.
- Document being created: ``request_upload`` with a null parent creates a
  parentless ``pending`` row; the document write claims the ids
  (``claim_attachment_fields``). Unclaimed rows are purged by the cleanup
  job after the pending TTL.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Any
from uuid import UUID

from erp_core import attachments, errors
from erp_core.attachments import attachment_settings
from erp_core.engine import EngineHandle
from erp_core.permissions import forbidden, forbidden_document, require_module_allowed
from erp_core.storage import (
    S3Settings,
    get_s3_client,
    presigned_get_url,
    s3_settings_from_env,
)
from fastapi import Depends

from erp_api.resource.common import _check_entity_key
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _read_spec,
    action_allowed,
    document_matches,
)

_ATTACHMENT_LIMIT_DEFAULT = 100
_ATTACHMENT_LIMIT_MAX = 200

_FILENAME_MAX = 200


# ---------------------------------------------------------------------------
# S3 store (overridable in tests)
# ---------------------------------------------------------------------------
def attachment_store() -> tuple[Any, S3Settings]:
    """Live S3 client plus settings from the environment (§20)."""
    settings = s3_settings_from_env()
    if not settings.endpoint_url or not settings.bucket:
        raise errors.IntegrationError(
            "Attachments are not configured: set S3_ENDPOINT_URL and S3_BUCKET"
        )
    return get_s3_client(settings), settings


AttachmentStore = Annotated[tuple[Any, S3Settings], Depends(attachment_store)]


# ---------------------------------------------------------------------------
# Parent-document visibility (mirrors reads)
# ---------------------------------------------------------------------------
async def _assert_file_target(
    engine: EngineHandle, entity_key: str, parent_id: Any, attachment_id: UUID, *, right: str
) -> CompiledRequest:
    """:func:`_assert_attachment_target` for a caller who named only the file.

    A file of a document they cannot read answers like one that does not
    exist, so an id never tells that something hidden is there.
    """
    target = UUID(str(parent_id))
    try:
        await _assert_attachment_target(engine, entity_key, target, right="read")
    except (errors.NotFound, errors.PermissionDenied):
        raise errors.NotFound(f"Unknown attachment {attachment_id}") from None
    return await _assert_attachment_target(engine, entity_key, target, right=right)


async def _assert_attachment_target(
    engine: EngineHandle, entity_key: str, document_id: UUID, *, right: str
) -> CompiledRequest:
    """Check the caller may read the parent document, and change it for ``"write"``.

    A hidden document is a 404, whatever the caller may do with others. To
    change the files of a visible one they need ``write`` on this document
    (403): the rules set for it, owner-only grants included, and not merely
    a share for reading. A row of a child type is judged by its document.
    """
    _check_entity_key(entity_key)
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    # ``document_id`` lets a document share (#92) open the attachments of the shared document.
    await _ensure_any_grant(
        grants, engine=engine, entity_key=entity_key, right=right, document_id=document_id
    )
    if not await document_matches(engine, grants, bundle, document_id, "read"):
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
    if right != "read" and not (
        await document_matches(engine, grants, bundle, document_id, right)
        and await action_allowed(engine, grants, bundle, document_id, right)
    ):
        raise forbidden_document(entity_key, right)
    return bundle


async def _ensure_create_or_write(engine: EngineHandle, entity_key: str) -> None:
    """403 unless some caller role grants ``write`` or ``create``.

    Uploads for a document being created have no row to evaluate record
    rules against yet, so the check is grant-level only; the ids are bound
    to the parent (and its write filter) by the document write itself.
    """
    _check_entity_key(entity_key)
    grants = await _bundle_for(engine, entity_key)
    # A Module Profile blocking the entity's module denies first, whatever the roles allow (#92).
    await require_module_allowed(
        engine.tx,
        engine.permissions,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
    )
    if not any(row.rights & {"write", "create"} for row in grants.for_roles(engine.roles)):
        raise forbidden(entity_key, "write")


def _attachment_field_type(bundle: CompiledRequest, field_name: str | None) -> str | None:
    """Attachment field type for ``field_name`` (``None`` when unscoped)."""
    if field_name is None:
        return None
    for item in bundle.entity.fields:
        if item.name == field_name:
            if item.type in ("attachment", "image"):
                return item.type
            raise errors.ValidationError(
                f"Invalid field_name {field_name!r}: not an attachment field",
                field_errors=[{"field": "field_name", "message": "not an attachment field"}],
            )
    raise errors.ValidationError(
        f"Invalid field_name {field_name!r}: unknown field",
        field_errors=[{"field": "field_name", "message": "unknown field"}],
    )


# ---------------------------------------------------------------------------
# Upload / finalize / list / download / delete
# ---------------------------------------------------------------------------
async def request_attachment_upload(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID | None,
    values: dict[str, Any],
    *,
    store: tuple[Any, S3Settings],
) -> dict[str, Any]:
    """Create a ``pending`` row and return a presigned PUT for the browser.

    ``document_id`` is ``None`` for a document being created (the ids are
    claimed by the write); otherwise the caller needs write on the parent.
    """
    bundle: CompiledRequest | None = None
    if document_id is None:
        await _ensure_create_or_write(engine, entity_key)
        bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    else:
        bundle = await _assert_attachment_target(engine, entity_key, document_id, right="write")
    assert bundle is not None
    if not isinstance(values, dict):
        raise errors.ValidationError(
            "Invalid upload: expected an object with filename, size and content_type",
            field_errors=[{"field": "filename", "message": "expected an object"}],
        )
    filename = values.get("filename")
    size = values.get("size")
    content_type = values.get("content_type")
    field_name = values.get("field_name")
    if field_name is not None and not isinstance(field_name, str):
        raise errors.ValidationError(
            "Invalid field_name: must be a string or null",
            field_errors=[{"field": "field_name", "message": "must be a string or null"}],
        )
    if isinstance(field_name, str) and len(field_name) > _FILENAME_MAX:
        raise errors.ValidationError(
            "Invalid field_name: must be at most 200 characters",
            field_errors=[{"field": "field_name", "message": "must be at most 200 characters"}],
        )
    field_type = _attachment_field_type(bundle, field_name)
    if not isinstance(filename, str) or not filename.strip():
        raise errors.ValidationError(
            "Invalid filename: must be a non-empty string",
            field_errors=[{"field": "filename", "message": "must be a non-empty string"}],
        )
    if isinstance(size, bool) or not isinstance(size, int):
        raise errors.ValidationError(
            "Invalid size: must be an integer number of bytes",
            field_errors=[{"field": "size", "message": "must be an integer"}],
        )
    if not isinstance(content_type, str) or not content_type.strip():
        raise errors.ValidationError(
            "Invalid content_type: must be a non-empty MIME type",
            field_errors=[{"field": "content_type", "message": "must be a non-empty string"}],
        )
    s3, s3_settings = store
    return await attachments.request_upload(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        parent_entity=entity_key,
        parent_id=document_id,
        field_name=field_name,
        filename=filename,
        size=size,
        content_type=content_type.strip().lower(),
        uploaded_by=engine.user_id,
        image_only=field_type == "image",
        s3=s3,
        s3_settings=s3_settings,
        settings=attachment_settings(),
    )


async def finalize_attachment_upload(
    engine: EngineHandle,
    entity_key: str,
    attachment_id: UUID,
    values: dict[str, Any],
    *,
    store: tuple[Any, S3Settings],
) -> dict[str, Any]:
    """Verify the stored object and mark the row ``attached``.

    The parent (when already known) must still be visible under the write
    filter; parentless rows need a create-or-write grant on their entity.
    A row from another entity reads as 404, like a missing one.
    """
    checksum = values.get("checksum_sha256") if isinstance(values, dict) else None
    if checksum is not None and not isinstance(checksum, str):
        raise errors.ValidationError(
            "Invalid checksum_sha256: must be a hex string or null",
            field_errors=[{"field": "checksum_sha256", "message": "must be a hex string"}],
        )
    stored = await engine.tx.connection.fetchrow(
        "SELECT parent_entity, parent_id FROM core.attachment WHERE id = $1 AND tenant_id = $2",
        attachment_id,
        engine.tenant_id,
    )
    if stored is None or str(stored["parent_entity"]) != entity_key:
        raise errors.NotFound(f"Unknown attachment {attachment_id}")
    parent_id = stored["parent_id"]
    if parent_id is None:
        try:
            await _ensure_create_or_write(engine, entity_key)
        except errors.PermissionDenied:
            raise errors.NotFound(f"Unknown attachment {attachment_id}") from None
        bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    else:
        bundle = await _assert_file_target(
            engine, entity_key, parent_id, attachment_id, right="write"
        )
    s3, s3_settings = store
    field_type = _attachment_field_type(
        bundle,
        await engine.tx.connection.fetchval(
            "SELECT field_name FROM core.attachment WHERE id = $1 AND tenant_id = $2",
            attachment_id,
            engine.tenant_id,
        ),
    )
    done = await attachments.finalize_upload(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        attachment_id=attachment_id,
        s3=s3,
        s3_settings=s3_settings,
        settings=attachment_settings(),
        checksum_sha256=checksum,
        image_only=field_type == "image",
    )
    return _attachment_item(done, entity_key=entity_key)


def _attachment_item(attachment: attachments.Attachment, *, entity_key: str) -> dict[str, Any]:
    """Serialize one attachment row (never storage internals)."""
    return {
        "id": str(attachment.id),
        "entity": entity_key,
        "parent_id": str(attachment.parent_id) if attachment.parent_id is not None else None,
        "field_name": attachment.field_name,
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size_bytes,
        "checksum_sha256": attachment.checksum_sha256,
        "status": attachment.status,
        "uploaded_by": str(attachment.uploaded_by) if attachment.uploaded_by is not None else None,
        "attached_at": attachment.attached_at.isoformat()
        if attachment.attached_at is not None
        else None,
    }


async def list_attachments(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    store: tuple[Any, S3Settings],
    field_name: str | None = None,
    limit: int = _ATTACHMENT_LIMIT_DEFAULT,
) -> dict[str, Any]:
    """List a document's attached files, newest first (read on the parent)."""
    if not 1 <= limit <= _ATTACHMENT_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_ATTACHMENT_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 200"}],
        )
    if field_name is not None and not isinstance(field_name, str):
        raise errors.ValidationError(
            "Invalid field_name: must be a string or null",
            field_errors=[{"field": "field_name", "message": "must be a string or null"}],
        )
    await _assert_attachment_target(engine, entity_key, document_id, right="read")
    s3, s3_settings = store
    rows = await engine.tx.connection.fetch(
        "SELECT id, parent_entity, parent_id, field_name, storage_key, filename,"
        " content_type, size_bytes, checksum_sha256, status, uploaded_by, attached_at"
        " FROM core.attachment"
        " WHERE tenant_id = $1 AND parent_entity = $2 AND parent_id = $3"
        " AND status = 'attached'"
        + (" AND field_name = $4" if field_name is not None else "")
        + " ORDER BY created_at DESC, id DESC"
        + f" LIMIT {limit + 1}",
        *(
            [engine.tenant_id, entity_key, document_id]
            + ([field_name] if field_name is not None else [])
        ),
    )
    resolved = attachment_settings()
    items = []
    for row in rows[:limit]:
        # storage_key stays server-side: it mints the URL but never
        # enters the Attachment item returned to the client.
        payload = dict(row)
        payload.pop("storage_key")
        attachment = attachments.Attachment(**payload)
        item = _attachment_item(attachment, entity_key=entity_key)
        item["download_url"] = presigned_get_url(
            s3,
            s3_settings.bucket,
            row["storage_key"],
            expires_in=resolved.url_expiry_seconds,
            content_type=attachment.content_type,
            download_filename=attachment.filename,
        )
        items.append(item)
    return {"items": items}


async def download_attachment(
    engine: EngineHandle,
    entity_key: str,
    attachment_id: UUID,
    *,
    store: tuple[Any, S3Settings],
) -> dict[str, Any]:
    """Mint a fresh download URL for one file (read on the parent)."""
    stored = await engine.tx.connection.fetchrow(
        "SELECT id, parent_entity, parent_id, field_name, filename,"
        " content_type, size_bytes, checksum_sha256, status, uploaded_by, attached_at"
        " FROM core.attachment WHERE id = $1 AND tenant_id = $2",
        attachment_id,
        engine.tenant_id,
    )
    if stored is None or stored["status"] != "attached":
        # Pending rows have no bytes to fetch; other tenants' ids, other
        # entities and missing ids are indistinguishable (no existence leak).
        raise errors.NotFound(f"Unknown attachment {attachment_id}")
    if str(stored["parent_entity"]) != entity_key:
        raise errors.NotFound(f"Unknown attachment {attachment_id}")
    entity_key = str(stored["parent_entity"])
    await _assert_file_target(engine, entity_key, stored["parent_id"], attachment_id, right="read")
    s3, s3_settings = store
    attachment = await attachments.download_attachment(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        attachment_id=attachment_id,
        s3=s3,
        s3_settings=s3_settings,
        settings=attachment_settings(),
    )
    return {
        **_attachment_item(attachments.Attachment(**dict(stored)), entity_key=entity_key),
        "download_url": attachment["download_url"],
        "expires_in": attachment["expires_in"],
    }


async def delete_attachment(engine: EngineHandle, entity_key: str, attachment_id: UUID) -> None:
    """Soft-delete one file; the parent must be writable (204 on success)."""
    stored = await engine.tx.connection.fetchrow(
        "SELECT parent_entity, parent_id FROM core.attachment"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        attachment_id,
        engine.tenant_id,
    )
    if stored is None or stored["parent_id"] is None:
        raise errors.NotFound(f"Unknown attachment {attachment_id}")
    if str(stored["parent_entity"]) != entity_key:
        raise errors.NotFound(f"Unknown attachment {attachment_id}")
    entity_key = str(stored["parent_entity"])
    await _assert_file_target(engine, entity_key, stored["parent_id"], attachment_id, right="write")
    await attachments.delete_attachment(
        engine.tx.connection, tenant_id=engine.tenant_id, attachment_id=attachment_id
    )


# ---------------------------------------------------------------------------
# Document-write integration (virtual attachment/image fields)
# ---------------------------------------------------------------------------
def parse_attachment_claims(
    values: dict[str, Any], attachment_fields: set[str], field_types: dict[str, str]
) -> dict[str, list[str]]:
    """Split validated attachment values into ``{field: [ids]}`` (400 on shape).

    Runs before the document row is written, so a malformed attachment id
    fails the request without touching the database.
    """
    claims: dict[str, list[str]] = {}
    for field_name in attachment_fields:
        if field_name not in values or values[field_name] is None:
            continue
        raw = values[field_name]
        field_type = field_types.get(field_name)
        ids = [raw] if field_type == "image" and isinstance(raw, str) else raw
        if not isinstance(ids, list) or not ids:
            raise errors.ValidationError(
                f"Invalid {field_name}: expected a "
                + ("single attachment id" if field_type == "image" else "list of ids"),
                field_errors=[{"field": field_name, "message": "invalid attachment reference"}],
            )
        if field_type == "image" and len(ids) != 1:
            raise errors.ValidationError(
                f"Invalid {field_name}: an image field holds one file",
                field_errors=[{"field": field_name, "message": "holds one file"}],
            )
        for candidate in ids:
            try:
                UUID(str(candidate))
            except (ValueError, TypeError, AttributeError) as exc:
                raise errors.ValidationError(
                    f"Invalid {field_name}: {candidate!r} is not an attachment id",
                    field_errors=[{"field": field_name, "message": "not an attachment id"}],
                ) from exc
        claims[field_name] = [str(candidate) for candidate in ids]
    return claims


async def claim_attachment_fields(
    engine: EngineHandle,
    *,
    entity_key: str,
    document_id: UUID,
    claims: dict[str, list[str]],
) -> None:
    """Bind pending uploads to their parent after the write (400 on misuse)."""
    for field_name, ids in claims.items():
        await attachments.claim_attachments(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            parent_entity=entity_key,
            parent_id=document_id,
            field_name=field_name,
            attachment_ids=ids,
        )


async def sync_attachment_fields(
    engine: EngineHandle,
    *,
    entity_key: str,
    document_id: UUID,
    claims: dict[str, list[str]],
    attachment_fields: set[str],
    field_types: dict[str, str],
) -> None:
    """PATCH helper: claim new ids, soft-delete ids removed from the field."""
    current: dict[str, set[str]] = {}
    for field_name in attachment_fields:
        rows = await engine.tx.connection.fetch(
            "SELECT id FROM core.attachment WHERE tenant_id = $1 AND parent_entity = $2"
            " AND parent_id = $3 AND field_name = $4 AND status = 'attached'",
            engine.tenant_id,
            entity_key,
            document_id,
            field_name,
        )
        current[field_name] = {str(row["id"]) for row in rows}
    wanted = dict(claims)
    for field_name in attachment_fields:
        if field_name not in wanted:
            continue
        for attachment_id in current.get(field_name, set()) - set(wanted[field_name]):
            await attachments.delete_attachment(
                engine.tx.connection,
                tenant_id=engine.tenant_id,
                attachment_id=UUID(attachment_id),
            )
    await claim_attachment_fields(
        engine, entity_key=entity_key, document_id=document_id, claims=wanted
    )


async def attach_attachment_fields(
    engine: EngineHandle,
    bundle: CompiledRequest,
    documents: Sequence[dict[str, Any]],
    *,
    readable: Mapping[str, set[str]],
) -> None:
    """Embed virtual attachment values into the documents read (§7.2).

    ``attachment`` fields read as id lists, ``image`` fields as one id or
    ``None``; fields above the caller's permlevel stay omitted. ``readable``
    has the fields the caller sees of each document, by its id.
    """
    attachment_fields = set(getattr(bundle.spec, "attachment_fields", set()))
    if not attachment_fields or not documents:
        return
    rows = await engine.tx.connection.fetch(
        "SELECT id, parent_id, field_name FROM core.attachment WHERE tenant_id = $1"
        " AND parent_entity = $2 AND parent_id = ANY($3::uuid[]) AND status = 'attached'"
        " ORDER BY created_at, id",
        engine.tenant_id,
        bundle.entity.key,
        [UUID(str(document["id"])) for document in documents],
    )
    held: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        held.setdefault((str(row["parent_id"]), str(row["field_name"])), []).append(str(row["id"]))
    for document in documents:
        document_id = str(document["id"])
        for field_name in attachment_fields & readable[document_id]:
            ids = held.get((document_id, field_name), [])
            if bundle.spec.field_types.get(field_name) == "image":
                document[field_name] = ids[0] if ids else None
            else:
                document[field_name] = ids
