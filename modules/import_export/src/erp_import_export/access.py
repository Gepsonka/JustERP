"""Who may import, export, and see a transfer job (issue #492).

Exporting needs the ``export`` right on the record type, importing the right
that saving the row by hand needs. A job belongs to the person who made it:
everybody else but a Tenant Admin reads its id as missing.

A finished file outlives the moment it was made, so the rights are checked
again when it is fetched, on every record and every field it shows.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.permissions import writable_fields
from erp_core.sdk import (
    EngineHandle,
    ensure_any_grant,
    field_levels,
    permission_bundle,
    reject_singleton_resource,
)
from erp_core.sdk.files import (
    export_scope,
    linked_types,
    row_rule,
    searched_fields,
    still_sees,
)
from erp_core.sdk.query import (
    compile_list_filter,
    qualified,
    read_spec,
    readable_names,
    record_clause,
    resolve_sort,
)

from erp_import_export import tables

if TYPE_CHECKING:
    from erp_core.permissions import PermissionBundle

__all__ = [
    "EXPORTABLE_STANDARD",
    "exportable_columns",
    "importable_fields",
    "may_still_see",
    "moment_columns",
    "require_export",
    "require_import",
    "shown_by_export",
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


async def visible_job(
    engine: EngineHandle,
    job_id: UUID,
    *,
    kind: str,
    entity_key: str | None = None,
    own_only: bool = False,
) -> dict[str, Any]:
    """The caller's own job (any job for a Tenant Admin, unless ``own_only``), else 404.

    ``entity_key`` is the record type the caller looks for it under, if they name one.

    Another tenant's id, another person's and one that does not exist answer
    the same, so nobody learns which jobs there are.
    """
    job = await tables.get_job(engine.tx.connection, tenant_id=engine.tenant_id, job_id=job_id)
    if (
        job is None
        or job["kind"] != kind
        or entity_key not in (None, job["entity_key"])
        or (
            job["requested_by"] != str(engine.user_id)
            and (own_only or _TENANT_ADMIN_ROLE not in engine.roles)
        )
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
    scope = await export_scope(engine, entity_key)
    # Rows of a document have no owner; ``own`` says that their list already
    # stops at the caller's documents.
    if scope == "all" or (await permission_bundle(engine, entity_key)).is_child:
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


async def moment_columns(engine: EngineHandle, entity_key: str) -> set[str]:
    """The columns that hold a point in time."""
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    declared = {field.name for field in read.entity.fields if field.type == "datetime"}
    return declared | {"created_at", "modified_at"}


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
async def shown_by_export(
    engine: EngineHandle,
    entity_key: str,
    *,
    fields: Sequence[str],
    ids: Iterable[str],
    filters: str | None,
    order_by: str | None,
) -> dict[str, Any]:
    """What an export shows, to be kept with its file for :func:`may_still_see`.

    ``searched`` has the rules of the linked record types that the filters and
    the sort look at: which records are in the file tells about them.
    """
    searched = searched_fields(json.loads(filters) if filters else None, order_by)
    return {
        "fields": list(fields),
        "ids": list(ids),
        "own_only": await require_export(engine, entity_key) is not None,
        "rule": await row_rule(engine, entity_key),
        "searched": {
            target: await row_rule(engine, target)
            for target in await linked_types(engine, entity_key, searched)
        },
    }


async def may_still_see(
    engine: EngineHandle, job: Mapping[str, Any], shown: Mapping[str, Any]
) -> bool:
    """Whether the caller may see everything the finished file of ``job`` shows.

    ``shown`` was recorded with the file. A record that is hidden by now makes
    the file unavailable, whoever asks; a deleted one doesn't, nobody lost a
    right to it.
    """
    entity_key = str(job["entity_key"])
    fields = {str(name) for name in shown.get("fields", [])}
    try:
        if job["kind"] == "import":
            await require_import(engine, entity_key, right=str(shown.get("right", "create")))
            allowed = {field["name"] for field in await importable_fields(engine, entity_key)}
            return fields <= allowed
        own_only = await require_export(engine, entity_key) is not None
        if not fields <= set((await exportable_columns(engine, entity_key))[1]):
            return False
        if not await _may_still_search(engine, entity_key, job["params"], shown["searched"]):
            return False
        return await _records_open(engine, entity_key, shown, own_only=own_only)
    except errors.DomainError:  # No right any more, or the record type is gone.
        return False


async def _may_still_search(
    engine: EngineHandle, entity_key: str, params: Mapping[str, Any], rules: Mapping[str, Any]
) -> bool:
    """Whether the caller could still filter and sort the list as the export did.

    A field that is hidden by now raises, as it does for the list itself.
    """
    grants = await permission_bundle(engine, entity_key)
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    await compile_list_filter(engine, bundle=read, grants=grants, filters=params.get("filters"))
    await resolve_sort(engine, bundle=read, grants=grants, order_by=params.get("order_by"))
    for target, rule in rules.items():
        if not await still_sees(engine, target, rule):
            return False
    return True


async def _records_open(
    engine: EngineHandle, entity_key: str, shown: Mapping[str, Any], *, own_only: bool
) -> bool:
    """Whether the caller's rules hide none of the records in an export.

    Nothing is left to judge of a record deleted for good, or of a row whose
    document was deleted. They count as open while the caller's rules open all
    that they opened for the file; otherwise every record must still be there.
    """
    bundle = await permission_bundle(engine, entity_key)
    await ensure_any_grant(bundle, engine=engine, entity_key=entity_key, right="read")
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    clause, values = await record_clause(
        engine, bundle, read.spec, entity_key, "read", offset=3, table_alias="shown"
    )
    readable = '($3::uuid IS NULL OR "shown".owner_id = $3)' + (f" AND {clause}" if clause else "")
    alive = await _with_a_live_document(engine, bundle) or "TRUE"
    ids = [UUID(str(item)) for item in shown["ids"]]
    found = await engine.tx.connection.fetchrow(
        f"SELECT count(*) FILTER (WHERE {readable}) AS readable,"  # noqa: S608 identifiers from metadata, values bound
        f" count(*) FILTER (WHERE ({readable}) IS NOT TRUE AND ({alive})) AS hidden"
        f' FROM {qualified(read)} AS "shown"'
        ' WHERE "shown".tenant_id = $1 AND "shown".id = ANY($2::uuid[])',
        engine.tenant_id,
        ids,
        engine.user_id if own_only else None,
        *values,
    )
    if found["hidden"]:
        return False
    if found["readable"] == len(ids):
        return True
    if await still_sees(engine, entity_key, shown["rule"]):
        return not own_only or bool(shown["own_only"])
    return False


async def _with_a_live_document(
    engine: EngineHandle, bundle: PermissionBundle, row: str = "shown", path: tuple[str, ...] = ()
) -> str | None:
    """The condition that the document of ``row`` isn't deleted; ``None`` for other records."""
    if not bundle.is_child:
        return None
    alive: list[str] = []
    alias = f"document{len(path)}"
    for parent_key in bundle.parents:
        if parent_key in path:
            continue
        try:
            parent, _ = await read_spec(engine.tx, engine.tenant_id, parent_key)
        except errors.NotFound:
            continue  # The type is switched off, and nobody sees its documents.
        # The document may be the row of another document itself.
        above = await _with_a_live_document(
            engine, await permission_bundle(engine, parent_key), alias, (*path, parent_key)
        )
        alive.append(
            f'EXISTS (SELECT 1 FROM {qualified(parent)} AS "{alias}"'  # noqa: S608 identifiers from metadata
            f' WHERE "{alias}".tenant_id = $1 AND "{alias}".id = "{row}".parent_id'
            f' AND "{alias}".deleted_at IS NULL' + (f" AND ({above})" if above else "") + ")"
        )
    return " OR ".join(alive) or None
