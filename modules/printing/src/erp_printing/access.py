"""Who may fetch a finished file: whoever may still read what it shows (issue #461).

A print pins the document as its requester was allowed to read it. The file
outlives that moment, so the rights are checked again when it is fetched: on
every printed document, and on every field, by the names recorded with the
print.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import (
    EngineHandle,
    ensure_any_grant,
    list_documents,
    permission_bundle,
    read_document,
)
from erp_core.sdk.query import read_spec, readable_names

from erp_printing.links import titles_still_readable

__all__ = ["may_still_see", "require_print", "shown_fields"]

#: The most documents one list query may return.
_PAGE: Final = 200


def shown_fields(documents: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names of the fields in ``documents``; those of table rows as ``table.field``."""
    names: set[str] = set()
    for document in documents:
        for name, value in document.items():
            names.add(name)
            if isinstance(value, list):
                names.update(
                    f"{name}.{key}" for row in value if isinstance(row, dict) for key in row
                )
    return sorted(names)


async def require_print(
    engine: EngineHandle, entity_key: str, *, document_id: UUID | None = None
) -> None:
    """Require the ``print`` right on the document entity (403 without it).

    Read runs first (hidden rows read as 404 through the single read
    path); this gate only checks the caller holds ``print`` at all, so a
    hidden row still reads as 404 and a visible row without the grant
    reads as 403. Tenant Admin keeps the grant through module permissions.
    """
    bundle = await permission_bundle(engine, entity_key)
    await ensure_any_grant(
        bundle, engine=engine, entity_key=entity_key, right="print", document_id=document_id
    )


async def _readable(engine: EngineHandle, entity_key: str) -> set[str]:
    """Every field name the caller may read, in the form of :func:`shown_fields`.

    A document leaves out what is empty (a table without rows, a custom field
    without a value), so the documents alone do not tell.
    """
    names: set[str] = set()
    todo = [("", entity_key)]
    for prefix, key in todo:
        read, _ = await read_spec(engine.tx, engine.tenant_id, key)
        found = readable_names(
            await permission_bundle(engine, key),
            engine=engine,
            entity_key=key,
            spec=read.spec,
            compiled=read.entity,
        )
        names |= {f"{prefix}{name}" for name in found}
        if not prefix:
            todo += [
                (f"{field.name}.", field.target)
                for field in read.entity.fields
                if field.type == "table" and field.target and field.name in found
            ]
    return names


async def _read_rows(
    engine: EngineHandle, entity_key: str, ids: Sequence[UUID], columns: Sequence[str]
) -> list[dict[str, Any]]:
    """The rows of a printed list as the caller may see them now."""
    rows: list[dict[str, Any]] = []
    for start in range(0, len(ids), _PAGE):
        page = [str(item) for item in ids[start : start + _PAGE]]
        found = await list_documents(
            engine,
            entity_key,
            filters=json.dumps({"field": "id", "op": "in", "value": page}),
            fields=",".join(columns),
            limit=_PAGE,
        )
        rows.extend(found["items"])
    return rows


async def may_still_see(
    engine: EngineHandle,
    entity_key: str,
    document_ids: Sequence[UUID],
    shown: Sequence[str],
    *,
    columns: Sequence[str] | None = None,
) -> bool:
    """Whether the caller may read and print everything a finished file shows.

    ``columns`` are those of a printed list; its rows are looked up as a list,
    not one by one.
    """
    ids = list(dict.fromkeys(document_ids))
    try:
        await require_print(engine, entity_key)
        if columns is not None:
            documents = await _read_rows(engine, entity_key, ids, columns)
            if len(documents) < len(ids):
                return False
        else:
            documents = [await read_document(engine, entity_key, item) for item in ids]
        fields = {name for name in shown if "@" not in name}
        return fields <= set(shown_fields(documents)) | await _readable(
            engine, entity_key
        ) and await titles_still_readable(engine, entity_key, documents, shown)
    except errors.DomainError:  # hidden, deleted, no right, or the module is off
        return False
