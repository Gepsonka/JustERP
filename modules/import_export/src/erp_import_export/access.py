"""Who may import, export, and see a transfer job (issue #492).

Exporting needs the ``export`` right on the record type, importing the right
that saving the row by hand needs. A job belongs to the person who made it:
everybody else but a Tenant Admin reads its id as missing.

A finished file outlives the moment it was made, so the rights are checked
again when it is fetched, on every record and every field it shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.permissions import can, forbidden, writable_fields
from erp_core.sdk import (
    EngineHandle,
    ensure_any_grant,
    field_levels,
    permission_bundle,
    reject_singleton_resource,
)
from erp_core.sdk.query import qualified, read_spec, readable_names, record_clause

from erp_import_export import tables

__all__ = [
    "EXPORTABLE_STANDARD",
    "exportable_columns",
    "importable_fields",
    "may_still_see",
    "require_export",
    "require_import",
    "visible_job",
]

#: The role that may see and use the jobs of others.
_TENANT_ADMIN_ROLE: Final = "Tenant Admin"

#: Columns every document has that say something to a person. The others
#: (``tenant_id``, ``version``, user ids, ...) are internal and stay inside.
EXPORTABLE_STANDARD: Final = (
    "name",
    "id",
    "docstatus",
    "workflow_state",
    "created_at",
    "modified_at",
)

#: What ties a row to its document, for exports of a child type.
_CHILD_COLUMNS: Final = ("parent_id", "idx")

#: Fields without a value of their own in a list.
_NO_CELL: Final = frozenset({"table", "computed", "attachment", "image"})


async def visible_job(engine: EngineHandle, job_id: UUID, *, kind: str) -> dict[str, Any]:
    """The caller's own job (any job for a Tenant Admin), else 404.

    Another tenant's id, another person's and one that does not exist answer
    the same, so nobody learns which jobs there are.
    """
    job = await tables.get_job(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    if (
        job is None
        or job["kind"] != kind
        or (job["requested_by"] != str(engine.user_id) and _TENANT_ADMIN_ROLE not in engine.roles)
    ):
        raise errors.NotFound(f"Unknown {kind} {job_id}")
    return job


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
async def require_export(engine: EngineHandle, entity_key: str) -> dict[str, Any] | None:
    """Require ``export`` on the record type; return the filter a grant needs.

    Which records the caller reads is the list's answer. The filter is only
    there for a role that may export its own records and no others.
    """
    await reject_singleton_resource(engine, entity_key)
    bundle = await permission_bundle(engine, entity_key)
    await ensure_any_grant(bundle, engine=engine, entity_key=entity_key, right="export")

    def on_all_records(right: str) -> bool:
        return can(
            bundle,
            roles=engine.roles,
            user_id=str(engine.user_id),
            entity_key=entity_key,
            right=right,
        )

    if on_all_records("export"):
        return None
    if bundle.is_child:
        # Rows have no owner to filter by, their document has. Reading only
        # one's own documents limits the list already; reading more cannot be cut down.
        if on_all_records("read"):
            raise forbidden(entity_key, "export")
        return None
    return {"field": "owner_id", "op": "=", "value": str(engine.user_id)}


async def exportable_columns(engine: EngineHandle, entity_key: str) -> tuple[list[str], list[str]]:
    """``(columns a file has unless told otherwise, every column it may have)``."""
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    readable = readable_names(
        await permission_bundle(engine, entity_key),
        engine=engine,
        entity_key=entity_key,
        spec=read.spec,
        compiled=read.entity,
    )
    fields = [
        field.name
        for field in read.entity.fields
        if field.name in readable and field.type not in _NO_CELL
    ]
    links = list(_CHILD_COLUMNS) if read.entity.is_child else []
    usual = list(dict.fromkeys(["name", *links, *fields]))
    return usual, list(dict.fromkeys([*usual, *EXPORTABLE_STANDARD]))


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
async def require_import(engine: EngineHandle, entity_key: str, *, right: str = "create") -> None:
    """Require the right a save needs (``create`` or ``write``) on the record type.

    Each row is judged again by the write path; this only spares somebody
    without the right an answer row by row.
    """
    await reject_singleton_resource(engine, entity_key)
    bundle = await permission_bundle(engine, entity_key)
    await ensure_any_grant(bundle, engine=engine, entity_key=entity_key, right=right)


async def importable_fields(engine: EngineHandle, entity_key: str) -> list[dict[str, Any]]:
    """Fields a spreadsheet column may fill: those the caller may write.

    Computed and read-only fields are never importable; ``table`` rows ride
    with the document API, not with a flat spreadsheet row.
    """
    resolved, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    compiled, spec = resolved.entity, resolved.spec
    writable = writable_fields(
        await permission_bundle(engine, entity_key),
        roles=engine.roles,
        entity_key=entity_key,
        fields=field_levels(compiled),
    )
    return [
        {
            "name": field.name,
            "label": field.label,
            "type": field.type,
            "required": field.required or field.name in spec.required,
            "options": field.options,
        }
        for field in compiled.fields
        if field.name in writable
        and not field.read_only
        and field.type not in ("computed", "table")
    ]


# ---------------------------------------------------------------------------
# Finished files
# ---------------------------------------------------------------------------
async def may_still_see(
    engine: EngineHandle, job: Mapping[str, Any], shown: Mapping[str, Any]
) -> bool:
    """Whether the caller may see everything the finished file of ``job`` shows.

    ``shown`` was recorded with the file: its ``fields``, and for an export
    the ``ids`` of its records. A record that is hidden or deleted by now
    makes the file unavailable, whoever asks.
    """
    entity_key = str(job["entity_key"])
    fields = {str(name) for name in shown.get("fields", [])}
    try:
        if job["kind"] == "import":
            await require_import(engine, entity_key, right=str(shown.get("right", "create")))
            allowed = {field["name"] for field in await importable_fields(engine, entity_key)}
            return fields <= allowed
        own_only = await require_export(engine, entity_key)
        if not fields <= set((await exportable_columns(engine, entity_key))[1]):
            return False
        ids = [UUID(str(item)) for item in shown.get("ids", [])]
        return await _all_readable(engine, entity_key, ids, own_only=own_only is not None)
    except errors.DomainError:  # No right any more, or the record type is gone.
        return False


async def _all_readable(
    engine: EngineHandle, entity_key: str, ids: Sequence[UUID], *, own_only: bool
) -> bool:
    """Whether every one of these records still shows in the caller's list."""
    bundle = await permission_bundle(engine, entity_key)
    await ensure_any_grant(bundle, engine=engine, entity_key=entity_key, right="read")
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    clause, values = await record_clause(engine, bundle, read.spec, entity_key, "read", offset=3)
    readable = await engine.tx.connection.fetchval(
        f"SELECT count(*) FROM {qualified(read)}"  # noqa: S608 identifiers from metadata, values bound
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL"
        " AND ($3::uuid IS NULL OR owner_id = $3)"
        + (f" AND {clause}" if clause is not None else ""),
        engine.tenant_id,
        list(ids),
        engine.user_id if own_only else None,
        *values,
    )
    return int(readable) == len(ids)
