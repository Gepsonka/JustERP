"""The titles of linked records on a print (issue #526).

A document holds the id of a linked record, and an id says nothing to a
customer. A print therefore gets the titles of the records its links point to,
as far as the person who prints may read them: templates look them up with
``titles[doc.customer]``.

A file outlives the right to read a customer, so a print also records which
titles it showed (:attr:`LinkTitles.shown`): the ids of the records, the field
the titles come from, and a check of the titles, so that a renamed customer makes
a new file. :mod:`erp_printing.access` asks for the rights to them again before the
file is fetched, whatever the document links to by then.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from erp_core.sdk import EngineHandle, permission_bundle
from erp_core.sdk.query import link_labels, read_spec, readable_names

__all__ = ["LinkTitles", "link_titles", "readable_fields", "titles_still_readable"]

#: Between the parts of a recorded title; no field and no entity has it.
MARK: Final = "@"


@dataclass(frozen=True, slots=True)
class LinkTitles:
    """What the links of some documents point to, for one reader."""

    #: Title by record id; a record the reader may not read is not in it.
    by_id: Mapping[str, str]
    #: The link fields that hold something; one of a table row is ``table.field``.
    fields: list[str]
    #: What to record of a print that shows these titles, one text for each entity:
    #: ``entity@field@check@ids``.
    shown: list[str]


async def link_titles(
    engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
) -> LinkTitles:
    """The titles of all records that ``documents`` and their table rows link to."""
    fields: list[str] = []
    linked: dict[str, set[str]] = {}
    for name, target, ids in await _link_values(engine, entity_key, documents):
        if ids:
            fields.append(name)
            linked.setdefault(target, set()).update(ids)
    by_id: dict[str, str] = {}
    shown = []
    for target, ids in sorted(linked.items()):
        titles = await link_labels(engine, target_key=target, keys=sorted(ids))
        if titles:
            by_id |= titles
            source = await _title_field(engine, target)
            shown.append(MARK.join((target, source, _check(titles), " ".join(sorted(titles)))))
    return LinkTitles(by_id, fields, shown)


async def readable_fields(engine: EngineHandle, entity_key: str) -> tuple[Any, set[str]]:
    """The entity and the names of its fields that the caller may read."""
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    names = readable_names(
        await permission_bundle(engine, entity_key),
        engine=engine,
        entity_key=entity_key,
        spec=read.spec,
        compiled=read.entity,
    )
    return read.entity, set(names)


async def _title_field(engine: EngineHandle, entity_key: str) -> str:
    """The field ``link_labels`` takes the titles from, for this reader."""
    entity, readable = await readable_fields(engine, entity_key)
    for name in (entity.title_field, *entity.search_fields):
        if name == "name" or name in readable:
            return str(name)
    return "name"


async def _link_values(
    engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
) -> list[tuple[str, str, set[str]]]:
    """Each link field with its target and the ids it holds."""
    found = []
    read, _ = await read_spec(engine.tx, engine.tenant_id, entity_key)
    for field in read.entity.fields:
        if field.type == "link" and field.target:
            found.append((field.name, field.target, _ids(documents, field.name)))
        elif field.type == "table" and field.target:
            rows = [row for document in documents for row in document.get(field.name) or ()]
            if rows:
                found += [
                    (f"{field.name}.{name}", target, ids)
                    for name, target, ids in await _link_values(engine, field.target, rows)
                ]
    return found


def _ids(documents: Iterable[Mapping[str, Any]], name: str) -> set[str]:
    return {str(document[name]) for document in documents if document.get(name)}


def _check(titles: Mapping[str, str]) -> str:
    text = "\n".join(f"{key} {title}" for key, title in sorted(titles.items()))
    # Enough to notice a new title, too little to confirm a guessed one: a record
    # of a print stays after a person is anonymized.
    return hashlib.sha256(text.encode()).hexdigest()[:4]


async def titles_still_readable(engine: EngineHandle, shown: Iterable[str]) -> bool:
    """Whether the reader may still read every title in :attr:`LinkTitles.shown`."""
    for item in shown:
        target, source, _checked, ids = item.split(MARK)
        keys = ids.split(" ")
        if len(await link_labels(engine, target_key=target, keys=keys)) < len(keys):
            return False
        if source != "name" and source not in (await readable_fields(engine, target))[1]:
            return False
    return True
