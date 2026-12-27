"""Lines of another document that the rows of a document name (issue #501).

A link may not target a child entity, so a field that names a line says so in
the metadata: ``line_of: { document: sales_order, entity: sales.SalesOrderLine }``.
Every save checks it, drafts included. The line must belong to the document
that the ``document`` field of the row's own document names, and the caller
must be able to read it. While that field is empty, being able to read the line
is enough.

Every refusal reads the same: whether a line is missing, belongs to another
document or tenant, or is hidden from the caller is not told.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import LineOf

from erp_api.models import WriteSpec
from erp_api.resource.children import _child_request, _load_child_rows
from erp_api.resource.common import _row_to_document
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _record_clause,
)

__all__ = ["check_line_links"]

type ChildRows = Sequence[tuple[UUID | None, Mapping[str, Any]]]

_NOT_A_LINE: Final = "not_a_linked_line"


@dataclass(frozen=True, slots=True)
class _Document:
    """The document being saved: what the write sends, and what is stored of it."""

    values: Mapping[str, Any]
    stored: Mapping[str, Any]

    def linked(self, name: str) -> UUID | None:
        """The document that the field ``name`` links once the write is through."""
        return _as_id(self.values.get(name, self.stored.get(name)))

    def moves(self, name: str) -> bool:
        """Whether the write links another document than the stored one."""
        return self.linked(name) not in (None, _as_id(self.stored.get(name)))


async def check_line_links(
    engine: EngineHandle,
    *,
    spec: WriteSpec,
    values: Mapping[str, Any],
    children: Mapping[str, tuple[CompiledRequest, ChildRows]],
    current: Mapping[str, Any] | None = None,
) -> None:
    """Refuse rows whose ``line_of`` fields name no line of the linked document.

    ``values`` and ``children`` are validated. ``current`` is the stored
    document of an update: what it already links is not checked again, so
    somebody who may not read the other document can still edit this one. When
    the update links another document, every row is checked, also those that
    the client did not send.
    """
    document = _Document(values, current or {})
    for table_field, child_key in spec.child_targets.items():
        child = await _child_request(engine, child_key)
        fields = {item.name: item.line_of for item in child.entity.fields if item.line_of}
        moved = any(document.moves(line_of.document) for line_of in fields.values())
        if not fields or (table_field not in children and not moved):
            continue
        stored = await _stored_rows(engine, child, table_field, current)
        rows: ChildRows = (
            children[table_field][1]
            if table_field in children
            else [(row_id, {}) for row_id in stored]
        )
        for name, line_of in fields.items():
            linked = document.linked(line_of.document)
            named = _named_lines(name, rows, stored, every=document.moves(line_of.document))
            readable = await _readable_lines(engine, line_of, set(named.values()))
            wrong = [
                index
                for index, line in named.items()
                if line not in readable or linked not in (None, readable[line])
            ]
            if wrong:
                raise _not_a_line(table_field, name, wrong)


async def _stored_rows(
    engine: EngineHandle,
    child: CompiledRequest,
    table_field: str,
    current: Mapping[str, Any] | None,
) -> dict[UUID, dict[str, Any]]:
    """The rows of ``table_field`` as they are stored, in their order."""
    if current is None:
        return {}
    rows = await _load_child_rows(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        bundle=child,
        parent_ids=[UUID(str(current["id"]))],
        parent_field=table_field,
    )
    return {row["id"]: _row_to_document(row, child.spec) for row in rows}


def _named_lines(
    name: str,
    rows: ChildRows,
    stored: Mapping[UUID, Mapping[str, Any]],
    *,
    every: bool,
) -> dict[int, UUID]:
    """The line each row names in ``name``, by row; only new ones unless ``every``."""
    named: dict[int, UUID] = {}
    for index, (row_id, values) in enumerate(rows):
        before = _as_id(stored.get(row_id, {}).get(name)) if row_id is not None else None
        line = _as_id(values[name]) if name in values else before
        if line is not None and (every or line != before):
            named[index] = line
    return named


async def _readable_lines(
    engine: EngineHandle, line_of: LineOf, wanted: set[UUID]
) -> dict[UUID, UUID]:
    """The document of each wanted line that the caller may read.

    Nothing when the module that owns the lines is not installed.
    """
    if not wanted:
        return {}
    try:
        lines, _ = await _read_spec(engine.tx, engine.tenant_id, line_of.entity)
    except errors.NotFound:
        return {}
    grants = await _bundle_for(engine, line_of.entity)
    try:
        await _ensure_any_grant(grants, engine=engine, entity_key=line_of.entity, right="read")
    except errors.PermissionDenied:
        return {}
    clause, params = await _record_clause(
        engine, grants, lines.spec, line_of.entity, "read", offset=2
    )
    rows = await engine.tx.connection.fetch(
        f"SELECT id, parent_id FROM {_qualified(lines)}"  # noqa: S608 identifiers from metadata, values bound
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL"
        + (f" AND {clause}" if clause is not None else ""),
        engine.tenant_id,
        sorted(wanted),
        *params,
    )
    return {row["id"]: row["parent_id"] for row in rows}


def _not_a_line(table_field: str, name: str, rows: Sequence[int]) -> errors.ValidationError:
    message = "not a line of the linked document, or you may not see it"
    return errors.ValidationError(
        f"{table_field}[{rows[0]}].{name} is {message}",
        field_errors=[
            {"field": f"{table_field}[{index}].{name}", "code": _NOT_A_LINE, "message": message}
            for index in rows
        ],
        code=_NOT_A_LINE,
    )


def _as_id(value: Any) -> UUID | None:
    return None if value is None else UUID(str(value))
