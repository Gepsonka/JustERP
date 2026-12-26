"""Who may take a report away as a file (issue #492).

Reading a report on the screen needs what reading its records needs. A file
needs the ``export`` right on every record type the report shows, or it would
be the way around the export of a list. The right counts when the file is
ordered, when the worker writes it and when it is fetched.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.permissions import can, forbidden
from erp_core.sdk import EngineHandle, ensure_any_grant, permission_bundle
from erp_core.sdk.query import read_spec, record_clause, sees_every_row

from erp_reporting import builder, query_reports
from erp_reporting.sources import ReportSource, resolve_source

__all__ = ["may_export", "may_still_see", "require_export", "row_access"]


async def _shown_types(engine: EngineHandle, source: ReportSource) -> list[str]:
    """The record types whose data the report shows, its own first."""
    if source.query is not None:
        return list(dict.fromkeys([source.entity_key, *source.query.reads]))
    read, _ = await read_spec(engine.tx, engine.tenant_id, source.entity_key)
    links = {name.partition(".")[0] for name in source.definition.get("fields", []) if "." in name}
    targets = [
        field.target
        for field in read.entity.fields
        if field.name in links and field.target is not None
    ]
    return list(dict.fromkeys([source.entity_key, *targets]))


async def require_export(engine: EngineHandle, source: ReportSource) -> None:
    """Require ``export`` on every record type the report shows (403 otherwise).

    A role that may export only its own records does not count: a report has
    no such limit to apply.
    """
    for entity_key in await _shown_types(engine, source):
        bundle = await permission_bundle(engine, entity_key)
        await ensure_any_grant(bundle, engine=engine, entity_key=entity_key, right="export")
        if not can(
            bundle,
            roles=engine.roles,
            user_id=str(engine.user_id),
            entity_key=entity_key,
            right="export",
        ):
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


async def row_access(engine: EngineHandle, source: ReportSource) -> dict[str, str]:
    """The rule by which the caller sees rows of each record type, as text to compare."""
    rules: dict[str, str] = {}
    for entity_key in await _shown_types(engine, source):
        read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
        clause, values = await record_clause(
            engine,
            await permission_bundle(engine, entity_key),
            read.spec,
            entity_key,
            "read",
            offset=0,
        )
        rules[entity_key] = json.dumps([clause, values], default=str)
    return rules


async def may_still_see(engine: EngineHandle, run: Mapping[str, Any]) -> bool:
    """Whether the caller may still have the finished file of ``run``.

    They must be able to order it again, and see the rows of every record
    type by the rule it was written with, or without any rule. The records
    themselves are not compared: a report adds them up and keeps no list.
    """
    try:
        source = await resolve_source(
            engine,
            report_id=UUID(str(run["report_id"])) if run["report_id"] is not None else None,
            query_name=run["query_name"],
            entity_key=str(run["entity_key"]),
            definition=json.loads(run["definition"]),
        )
        await require_export(engine, source)
        if source.query is not None:
            await query_reports.require_runnable(engine, source.query)
        else:
            # One row is enough to have the fields and grants checked.
            probe = {**source.definition, "limit": 1}
            await builder.run_builder(engine, source.entity_key, probe)
        written_with = json.loads(run["row_access"])
        for entity_key, rule in (await row_access(engine, source)).items():
            if rule != written_with.get(entity_key) and not await sees_every_row(
                engine, entity_key
            ):
                return False
    except errors.DomainError:  # The report, a field or a right is gone.
        return False
    return True
