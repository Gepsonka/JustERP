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
)
from erp_core.sdk.query import readable_standard_fields

from erp_printing.documents import read_in_pages
from erp_printing.links import MARK, readable_fields, titles_still_readable

__all__ = ["may_still_see", "require_print", "shown_fields"]

#: The most documents one list query may return.
PAGE: Final = 200
#: What every table row says besides its fields: whose it is, and its place.
_ROW_PLACE: Final = ("parent_id", "parent_field", "idx")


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
        entity, found = await readable_fields(engine, key)
        names |= {f"{prefix}{name}" for name in found | readable_standard_fields()}
        if not prefix:
            todo += [
                (f"{field.name}.", field.target)
                for field in entity.fields
                if field.type == "table" and field.target and field.name in found
            ]
        else:
            names |= {f"{prefix}{name}" for name in _ROW_PLACE}
    return names


async def _read_rows(
    engine: EngineHandle, entity_key: str, ids: Sequence[UUID], columns: Sequence[str]
) -> list[dict[str, Any]]:
    """These columns of the documents the caller may still see."""
    rows: list[dict[str, Any]] = []
    for start in range(0, len(ids), PAGE):
        page = [str(item) for item in ids[start : start + PAGE]]
        found = await list_documents(
            engine,
            entity_key,
            filters=json.dumps({"field": "id", "op": "in", "value": page}),
            fields=",".join(columns),
            limit=PAGE,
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

    ``columns`` are those of a printed list. Asked whenever a finished print is
    polled or fetched, so the documents are only counted, and which fields the
    caller sees follows from their rights. A share opens more fields of its own
    document alone: only when that would make the difference are they read.
    """
    ids = list(dict.fromkeys(document_ids))
    try:
        await require_print(engine, entity_key)
        rows = await _read_rows(engine, entity_key, ids, columns or ("id",))
        if len(rows) < len(ids):
            return False
        titles = [item for item in shown if MARK in item]
        missing = set(shown).difference(titles) - await _readable(engine, entity_key)
        if columns is not None:
            missing.difference_update(shown_fields(rows))
        elif missing:
            async for page in read_in_pages(engine, entity_key, ids):
                missing.difference_update(shown_fields(page))
        return not missing and await titles_still_readable(engine, titles)
    except errors.DomainError:  # hidden, deleted, no right, or the module is off
        return False
