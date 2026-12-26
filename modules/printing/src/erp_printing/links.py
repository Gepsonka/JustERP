"""The titles of linked records on a print (issue #526).

A document holds the id of a linked record, and an id says nothing to a
customer. A print therefore gets the titles of the records its links point to,
as far as the person who prints may read them: templates look them up with
``titles[doc.customer]``.

A file outlives the right to read a customer, so a print also records which
link fields it showed titles for (:attr:`LinkTitles.shown`), and
:mod:`erp_printing.access` asks again before the file is fetched. No title and no
id is recorded, only the field, a digest of the links that had no title, and a
check of the titles, so that a renamed customer makes a new file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from erp_core.sdk import EngineHandle
from erp_core.sdk.query import link_labels, read_spec

__all__ = ["LinkTitles", "link_titles", "titles_still_readable"]

#: Between a link field, its digest and its check; no field name has it.
_MARK: Final = "@"
#: Enough to notice a new title, too little to confirm a guessed one: what is
#: recorded stays after a person is anonymized.
_CHECK_LENGTH: Final = 4


@dataclass(frozen=True, slots=True)
class LinkTitles:
    """What the links of some documents point to, for one reader."""

    #: Title by record id; a record the reader may not read is not in it.
    by_id: Mapping[str, str]
    #: Every link field in use, with a digest of the records without a title;
    #: empty when each has one. A field of a table row is ``table.field``.
    hidden: Mapping[str, str]
    #: The fields at least one title was found for, with a check of their titles.
    titled: Mapping[str, str]

    @property
    def fields(self) -> list[str]:
        """The link fields that hold something."""
        return sorted(self.hidden)

    @property
    def shown(self) -> list[str]:
        """What to record of a print that shows these titles."""
        return sorted(
            _MARK.join((name, self.hidden[name], check)) for name, check in self.titled.items()
        )


async def link_titles(
    engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
) -> LinkTitles:
    """The titles of all records that ``documents`` and their table rows link to."""
    linked: dict[str, set[str]] = {}
    targets: dict[str, str] = {}
    for name, target, values in await _link_values(engine, entity_key, documents):
        if values:
            linked[name], targets[name] = values, target
    by_id: dict[str, str] = {}
    for target in sorted(set(targets.values())):
        ids = set().union(*(linked[name] for name in linked if targets[name] == target))
        by_id |= await link_labels(engine, target_key=target, keys=sorted(ids))
    return LinkTitles(
        by_id=by_id,
        hidden={name: _digest(ids - by_id.keys()) for name, ids in linked.items()},
        titled={
            name: _digest({f"{key} {by_id[key]}" for key in ids & by_id.keys()})[:_CHECK_LENGTH]
            for name, ids in linked.items()
            if ids & by_id.keys()
        },
    )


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


def _digest(ids: set[str]) -> str:
    return hashlib.sha256(" ".join(sorted(ids)).encode()).hexdigest()[:16] if ids else ""


async def titles_still_readable(
    engine: EngineHandle,
    entity_key: str,
    documents: Sequence[Mapping[str, Any]],
    shown: Iterable[str],
) -> bool:
    """Whether the reader may still read every record whose title a file shows.

    What had no title when the file was made may still have none.
    """
    recorded = dict(item.split(_MARK)[:2] for item in shown if _MARK in item)
    if not recorded:
        return True
    now = await link_titles(engine, entity_key, documents)
    return all(now.hidden.get(name, "") in ("", then) for name, then in recorded.items())
