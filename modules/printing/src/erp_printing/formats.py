"""What holds for every print format, whoever saves it (issues #425, #454).

Formats are saved by Printing's own API, by the generic record API (which the
"New" form and the MCP tools use) and by the modules that ship some. The rules
are therefore hooks, not code of one route:

- the write hooks number and keep a version of every change to what a format
  prints and leave one default per entity, in the transaction of the change;
- the document hook checks the templates of a format saved as a record. The
  printing API calls the same check.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID, uuid4

import asyncpg
from erp_core import errors
from erp_core.child_process import ChildBusyError
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.sdk import (
    NOW,
    In,
    Increment,
    WriteEvent,
    insert_many,
    update_where,
    write_hooks,
)

from erp_printing.rendering import stopped_problem, waiting_request
from erp_printing.sandbox import (
    PrintTemplateError,
    TemplateStoppedError,
    validate_templates_async,
)
from erp_printing.service import PRINT_FORMAT, PRINT_FORMAT_VERSION, TEMPLATE_PARTS

__all__ = [
    "ONE_DEFAULT",
    "ORIENTATIONS",
    "PAPER_SIZES",
    "PRINT_FORMAT_KEY",
    "VERSIONED",
    "check_format",
    "check_format_document",
    "default_taken",
    "load_version",
    "new_format_name",
    "register_write_hooks",
]

PRINT_FORMAT_KEY: Final = "printing.PrintFormat"
#: The unique index that allows one default per entity.
ONE_DEFAULT: Final = "uq_print_format_one_default"
PAPER_SIZES: Final = ("A3", "A4", "A5", "Letter", "Legal", "Custom")
ORIENTATIONS: Final = ("portrait", "landscape")

#: Everything that decides what a print looks like. A change to one of them is
#: a new version, a version holds all of them, and restoring one sets them all.
VERSIONED: Final = (
    "title",
    *TEMPLATE_PARTS,
    "paper_size",
    "orientation",
    "margin_top_mm",
    "margin_bottom_mm",
    "margin_left_mm",
    "margin_right_mm",
    "custom_width_mm",
    "custom_height_mm",
    "show_page_numbers",
    "show_watermark",
)


def new_format_name() -> str:
    """A name that says nothing: the title may change and be used again."""
    return f"PRINTF-{uuid4().hex}"


async def check_format(
    values: Mapping[str, Any], *, tenant_id: UUID, holds_connection: bool = False
) -> None:
    """Refuse an impossible paper size and templates that do not compile.

    ``values`` may be a part of a format; only what it has is checked. The
    templates only compile (in the killable child), so just syntax errors and
    unknown filters or tests fail here. What the sandbox blocks while a template
    runs, such as an ``include``, a private attribute or a bomb, is accepted
    and fails at render. That takes up to a second, and longer with others
    before it, so call it without a connection where possible.
    """
    paper_size, orientation = values.get("paper_size"), values.get("orientation")
    if paper_size is not None and paper_size not in PAPER_SIZES:
        raise errors.ValidationError(
            f"invalid paper_size {paper_size!r}: expected one of {list(PAPER_SIZES)}"
        )
    if orientation is not None and orientation not in ORIENTATIONS:
        raise errors.ValidationError(
            f"invalid orientation {orientation!r}: expected one of {list(ORIENTATIONS)}"
        )
    if paper_size == "Custom" and (
        values.get("custom_width_mm") is None or values.get("custom_height_mm") is None
    ):
        raise errors.ValidationError(
            "Custom paper needs custom_width_mm and custom_height_mm (50-2000)"
        )
    templates = [str(values[part]) for part in TEMPLATE_PARTS if values.get(part)]
    if not templates:
        return
    try:
        await validate_templates_async(
            *templates, caller=waiting_request(tenant_id, holds_connection=holds_connection)
        )
    except (TemplateStoppedError, ChildBusyError) as exc:
        raise stopped_problem(exc) from exc
    except PrintTemplateError as exc:
        raise errors.ValidationError(f"invalid template: {exc}") from exc


async def check_format_document(doc: dict[str, Any], ctx: Any) -> None:
    """The ``validate`` hook of a format saved through the generic record API."""
    entity_key = str(doc.get("entity_key") or "")
    try:
        await get_compiled_entity(ctx.engine.tx, tenant_id=ctx.tenant_id, entity_key=entity_key)
    except errors.NotFound as exc:
        raise errors.ValidationError(
            f"unknown entity {entity_key!r}",
            field_errors=[{"field": "entity_key", "message": "unknown entity"}],
        ) from exc
    await check_format(doc, tenant_id=ctx.tenant_id, holds_connection=True)


_VERSION_SQL: Final = (
    "SELECT v.format_id AS id, v.entity_key, v.version_number AS template_version,"  # noqa: S608
    f" {', '.join(f'v.{name}' for name in VERSIONED)},"
    " (SELECT e.is_submittable FROM meta.entity AS e WHERE e.key = v.entity_key)"
    " IS NOT FALSE AS is_submittable,"
    " (SELECT e.label FROM meta.entity AS e WHERE e.key = v.entity_key) AS entity_label"
    " FROM printing.print_format_version AS v"
    " WHERE v.tenant_id = $1 AND v.format_id = $2 AND v.version_number = $3"
    " AND v.deleted_at IS NULL"
)


async def load_version(
    connection: Any, *, tenant_id: UUID, format_id: UUID, version: int
) -> dict[str, Any]:
    """One version of a format, in the shape of the format itself.

    :class:`LookupError` when there is none.
    """
    row = await connection.fetchrow(_VERSION_SQL, tenant_id, format_id, version)
    if row is None:
        raise LookupError(f"unknown version {version} of print format {format_id}")
    return dict(row)


async def _guard_and_number(event: WriteEvent) -> None:
    """Before a write: keep shipped formats and entities as they are, count versions."""
    for change in event.changes:
        old, new = change.old, change.new
        if old is None:
            continue
        gone = new is None or (old["deleted_at"] is None and new["deleted_at"] is not None)
        if gone and old["is_system"]:
            raise errors.ConflictError(
                "module print formats cannot be deleted: disable them or save an edited copy"
            )
        if new is None:
            continue
        if new["entity_key"] != old["entity_key"]:
            raise errors.ValidationError(
                "a print format stays with its entity: create one for the other entity",
                field_errors=[{"field": "entity_key", "message": "cannot change"}],
            )
        if any(new[name] != old[name] for name in VERSIONED):
            event.assignments["template_version"] = Increment(1)


async def _keep_versions(event: WriteEvent) -> None:
    """After a write: keep a copy of every format whose version number is new."""
    changed = [
        change.new
        for change in event.changes
        if change.new is not None
        and (change.old is None or change.old["template_version"] != change.new["template_version"])
    ]
    try:
        await insert_many(
            event.connection,
            PRINT_FORMAT_VERSION,
            [
                {
                    # The whole id: UUIDv7 ids start alike.
                    "name": f"PRINTFVER-{row['id']}-v{row['template_version']}",
                    "format_id": row["id"],
                    "version_number": row["template_version"],
                    "entity_key": row["entity_key"],
                    **{name: row[name] for name in VERSIONED},
                }
                for row in changed
            ],
            tenant_id=event.tenant_id,
        )
    except asyncpg.UniqueViolationError as exc:
        # Every change takes its own number, so the row must not be there: the
        # whole save rolls back instead of losing the version.
        numbers = ", ".join(str(row["template_version"]) for row in changed)
        raise errors.ConflictError(
            f"version {numbers} of the print format already exists; reload and save again"
        ) from exc


def default_taken() -> errors.ConflictError:
    """The 409 when two people make a format the default at the same time."""
    return errors.ConflictError(
        "somebody else has just made another print format the default for this entity:"
        " reload and try again",
        code=f"printing.conflict.{ONE_DEFAULT}",
    )


_DEFAULTS_SQL: Final = (
    "SELECT id FROM printing.print_format WHERE tenant_id = $1 AND entity_key = $2"
    " AND is_default AND deleted_at IS NULL AND id IS DISTINCT FROM $3::uuid"
)


async def _keep_one_default(event: WriteEvent) -> None:
    """Before a write: a format saved as the default takes over from the one before.

    The update below runs this hook again, for formats that are no default. The
    unique index :data:`ONE_DEFAULT` has the last word.
    """
    for change in event.changes:
        row = change.new
        if row is None or not row.get("is_default") or row.get("deleted_at") is not None:
            continue
        which = (event.tenant_id, row["entity_key"], row.get("id"))
        before = await event.connection.fetch(_DEFAULTS_SQL, *which)
        if before:
            # By id, and it waits for whoever is changing the default right now.
            await update_where(
                event.connection,
                PRINT_FORMAT,
                {"is_default": False, "modified_at": NOW, "version": Increment(1)},
                {"id": In([item["id"] for item in before])},
                tenant_id=event.tenant_id,
            )
        if await event.connection.fetch(_DEFAULTS_SQL, *which):
            raise default_taken()


def register_write_hooks() -> None:
    """Keep versions and one default on every write to the format table (idempotent).

    For all tenants, enabled or not: Purchasing and Sales ship their formats
    while Printing may still be off, and those need their first version too.
    """
    if not any(
        registration.hook is _guard_and_number
        for registration in write_hooks.registrations(PRINT_FORMAT.name, "before")
    ):
        write_hooks.register(PRINT_FORMAT.name, _guard_and_number, when="before")
        write_hooks.register(PRINT_FORMAT.name, _keep_versions, when="after")
        write_hooks.register(PRINT_FORMAT.name, _keep_one_default, when="before")


register_write_hooks()
