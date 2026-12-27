"""Who may take a report away as a file (issue #492).

Reading a report on the screen needs what reading its records needs. A file
needs the ``export`` right on every record type the report shows, or it would
be the way around the export of a list. The right counts when the file is
ordered, when the worker writes it and when it is fetched. A report grouped by
a link shows the names of the linked records, and none of its fields.

A builder report can also filter and sort by fields of linked records it does
not show. That needs no right to export them, but which rows are in the file
tells about them, so losing sight of them closes the file as well.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.permissions import forbidden
from erp_core.sdk import EngineHandle, permission_bundle
from erp_core.sdk.files import (
    export_scope,
    linked_types,
    row_rule,
    searched_fields,
    still_sees,
)
from erp_core.sdk.query import read_spec, resolve_link_column, sees_every_row

from erp_reporting import builder, query_reports
from erp_reporting.sources import ReportSource, open_saved_report

__all__ = ["may_export", "may_still_see", "require_export", "shown_by"]


async def _shown_types(engine: EngineHandle, source: ReportSource) -> list[str]:
    """The record types whose data the report shows, its own first."""
    if source.query is not None:
        return list(dict.fromkeys([source.entity_key, *source.query.reads]))
    group_by = source.definition.get("group_by")
    shown = [f"{group_by}.name"] if group_by else source.definition.get("fields", [])
    targets = await linked_types(engine, source.entity_key, shown)
    return list(dict.fromkeys([source.entity_key, *targets]))


async def _searched_types(engine: EngineHandle, source: ReportSource) -> list[str]:
    """The record types a builder report filters or sorts by, shown or not."""
    if source.query is not None:
        return []  # It names everything it reads.
    grouped = source.definition.get("group_by")  # Then its sort isn't used.
    searched = searched_fields(
        source.definition.get("filters"), None if grouped else source.definition.get("sort")
    )
    return await linked_types(engine, source.entity_key, searched)


async def require_export(engine: EngineHandle, source: ReportSource) -> None:
    """Require ``export`` on every record type the report shows (403 otherwise).

    A role that may export only its own records does not count: a report has
    no such limit to apply.
    """
    await _require_types(engine, await _shown_types(engine, source))


async def _require_types(engine: EngineHandle, entity_keys: Iterable[str]) -> None:
    for entity_key in entity_keys:
        if await export_scope(engine, entity_key) != "all":
            raise forbidden(entity_key, "export")


async def may_export(engine: EngineHandle, source: ReportSource) -> bool:
    """Whether the caller may have the report as a file (for the viewer's buttons).

    Never for a service account: the worker that writes the file knows the roles
    of its requester, and an account has none (ADR 0014).
    """
    if engine.account is not None:
        return False
    try:
        await require_export(engine, source)
    except errors.PermissionDenied:
        return False
    return True


async def _name_path(engine: EngineHandle, source: ReportSource) -> str | None:
    """The field that a report grouped by a link takes the names of its groups from.

    The first one the caller may read of those the engine tries. Without the
    title they get another name, or the number, which is no secret.
    """
    group_by = source.definition.get("group_by")
    if source.query is not None or not group_by:
        return None
    targets = await linked_types(engine, source.entity_key, [f"{group_by}.name"])
    if not targets:
        return None
    target, _ = await read_spec(engine.tx, engine.tenant_id, targets[0])
    for name in (target.entity.title_field, *target.entity.search_fields):
        try:
            if name:
                await _require_link_field(engine, source.entity_key, f"{group_by}.{name}")
                return f"{group_by}.{name}"
        except errors.ValidationError:
            continue
    return None


async def _require_link_field(engine: EngineHandle, entity_key: str, path: str) -> None:
    """Refuse a caller who may not read the field ``path`` leads to."""
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await permission_bundle(engine, entity_key)
    await resolve_link_column(engine, bundle=bundle, grants=grants, name=path)


async def shown_by(engine: EngineHandle, source: ReportSource) -> dict[str, Any]:
    """What a file of ``source`` shows, to be kept with it for :func:`may_still_see`.

    The report itself, because a saved one can be edited afterwards, the record
    types it shows, and for these and the ones it searches by the rule by which
    the caller sees their rows. ``names`` is where the names of linked groups are from.
    """
    types = await _shown_types(engine, source)
    return {
        "entity_key": source.entity_key,
        "query": source.query.key if source.query is not None else None,
        "definition": source.definition,
        "types": types,
        "names": await _name_path(engine, source),
        "rules": {
            entity_key: await row_rule(engine, entity_key)
            for entity_key in dict.fromkeys([*types, *await _searched_types(engine, source)])
        },
    }


async def may_still_see(engine: EngineHandle, run: Mapping[str, Any]) -> bool:
    """Whether the caller may still have the finished file of ``run``.

    They must be able to order what the file shows again, and see the rows of
    every record type it shows or searches at least as far as when it was written.
    The saved report must be open to them too, whatever it shows by now. The
    records themselves are not compared: a report adds them up and keeps no list,
    so one that has changed and left an unchanged rule closes nothing.
    """
    shown = json.loads(run["shown"])
    if not shown:  # Expired and emptied.
        return False
    try:
        if run["report_id"] is not None:
            await open_saved_report(engine, UUID(str(run["report_id"])))
        query = shown["query"] and query_reports.load_query_report(shown["query"])
        source = ReportSource(
            shown["entity_key"], query=query or None, definition=shown["definition"]
        )
        # A query report may read other types since an update of its module.
        types = dict.fromkeys([*shown["types"], *await _shown_types(engine, source)])
        await _require_types(engine, types)
        if source.query is not None:
            await query_reports.require_runnable(engine, source.query)
        else:
            # One row is enough to have the grants and every field checked,
            # the ones of the filters and the sort included.
            probe = {**source.definition, "limit": 1}
            await builder.run_builder(engine, source.entity_key, probe)
            if shown["names"]:
                await _require_link_field(engine, source.entity_key, shown["names"])
        for entity_key in dict.fromkeys([*types, *shown["rules"]]):
            before = shown["rules"].get(entity_key)
            if not (
                await sees_every_row(engine, entity_key)
                if before is None
                else await still_sees(engine, entity_key, before)
            ):
                return False
    except errors.DomainError:  # The report, a field or a right is gone.
        return False
    return True
