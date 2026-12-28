"""Copies of personal data that other modules keep in their records (issue #527).

An invoice stores the name and address of its customer, without a link that the
metadata knows. A module with such records offers the service
``personal_copies.<module>`` (:class:`PersonalCopies`): where a person's copies
are, and which records the law makes the company keep as they were issued. This
module never names the others; it asks those that the tenant has enabled.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, Protocol
from uuid import UUID

from erp_core.sdk import documents_of

from erp_compliance import rows

__all__ = [
    "Kept",
    "PersonalCopies",
    "copy_links",
    "identifying_fields",
    "issued_records",
    "kept_records",
    "modules_off",
    "named",
    "today",
    "with_rows",
]

COPIES_PREFIX: Final = "personal_copies."

#: How many kept records the preview and the result name; they count all.
NAMED: Final = 100


@dataclass(frozen=True, slots=True)
class Kept:
    """A record that has to stay as it was issued, up to and including ``until``."""

    name: str
    until: date
    reason: str

    def as_json(self, record_id: UUID) -> dict[str, str]:
        """For the preview and the result of a run; the name is the record's number."""
        return {
            "id": str(record_id),
            "name": self.name,
            "until": self.until.isoformat(),
            "reason": self.reason,
        }


class PersonalCopies(Protocol):
    """What a module offers as ``personal_copies.<module>``."""

    #: By record type of the person: the types with copies, and the field that
    #: holds the id of the person's record there.
    links: Mapping[str, Collection[tuple[str, str]]]
    #: By record type with copies: the text fields that tell whose copy it is, such
    #: as the name. Not the city: many people share it.
    identifying: Mapping[str, Collection[str]]
    #: Message key that says why issued records are kept.
    reason: str

    async def issued(
        self, connection: Any, *, tenant_id: UUID, entity: str, ids: Collection[UUID]
    ) -> Mapping[UUID, tuple[str, date]]:
        """Number and last day to keep of the issued records among ``ids``; no drafts."""


def today() -> date:
    """The day that decides whether a record is still kept."""
    return datetime.now(UTC).date()


async def _states(engine: Any) -> dict[str, str]:
    """State of each module that offers copies, where the tenant has ever had it."""
    offered = [
        name.removeprefix(COPIES_PREFIX) for name in engine.services.names(prefix=COPIES_PREFIX)
    ]
    rows = await engine.tx.connection.fetch(
        "SELECT module, state FROM meta.tenant_module"
        " WHERE tenant_id = $1 AND module = ANY($2::text[]) ORDER BY module",
        engine.tenant_id,
        offered,
    )
    return {str(row["module"]): str(row["state"]) for row in rows}


async def _providers(engine: Any) -> list[PersonalCopies]:
    return [
        engine.services.get(COPIES_PREFIX + module)
        for module, state in (await _states(engine)).items()
        if state == "enabled"
    ]


async def modules_off(engine: Any) -> list[str]:
    """Modules whose records a run can't reach: switched off after having been in use."""
    return [module for module, state in (await _states(engine)).items() if state != "enabled"]


async def copy_links(engine: Any, entity_key: str) -> list[tuple[str, str]]:
    """Record types and fields that hold the id of an ``entity_key`` record."""
    return [
        link for provider in await _providers(engine) for link in provider.links.get(entity_key, ())
    ]


async def identifying_fields(engine: Any, entity_key: str) -> set[str]:
    """The fields of a copy that tell whose it is."""
    return {
        field
        for provider in await _providers(engine)
        for field in provider.identifying.get(entity_key, ())
    }


async def issued_records(
    engine: Any, resolved: Mapping[str, Collection[UUID]]
) -> dict[str, dict[UUID, Kept]]:
    """The issued records among ``resolved``, also those whose time is over.

    A row without its document counts as issued with the document. Those of the
    documents among ``resolved`` belong to them, see :func:`with_rows`.
    """
    found = await _issued(engine, resolved)
    documents = await documents_of(
        engine.tx.connection, tenant_id=engine.tenant_id, records=resolved
    )
    others = {entity: ids - set(resolved.get(entity, ())) for entity, ids in documents.items()}
    for entity, records in (await _issued(engine, others)).items():
        for child, row_ids in (await rows.rows_of(engine, entity, records)).items():
            for row_id in row_ids.keys() & set(resolved.get(child, ())):
                found.setdefault(child, {})[row_id] = records[row_ids[row_id]]
    return found


async def with_rows(
    engine: Any, records: Mapping[str, Mapping[UUID, Kept]]
) -> dict[str, dict[UUID, Kept]]:
    """``records`` and the rows of the documents among them, which stay with them."""
    found = {entity: dict(kept) for entity, kept in records.items()}
    for entity, kept in records.items():
        for child, row_ids in (await rows.rows_of(engine, entity, kept)).items():
            found.setdefault(child, {}).update(
                {row_id: kept[document_id] for row_id, document_id in row_ids.items()}
            )
    return found


async def _issued(
    engine: Any, resolved: Mapping[str, Collection[UUID]]
) -> dict[str, dict[UUID, Kept]]:
    """What the modules say is issued among ``resolved``."""
    providers = await _providers(engine)
    found: dict[str, dict[UUID, Kept]] = {}
    for entity, ids in resolved.items():
        for provider in providers:
            issued = await provider.issued(
                engine.tx.connection, tenant_id=engine.tenant_id, entity=entity, ids=ids
            )
            for record_id, (name, until) in issued.items():
                found.setdefault(entity, {})[record_id] = Kept(name, until, provider.reason)
    return found


async def kept_records(
    engine: Any, resolved: Mapping[str, Collection[UUID]]
) -> dict[str, dict[UUID, Kept]]:
    """The records among ``resolved`` that a run has to leave as they were issued."""
    now = today()
    return {
        entity: {record_id: kept for record_id, kept in records.items() if kept.until >= now}
        for entity, records in (await issued_records(engine, resolved)).items()
    }


def named(kept: Mapping[UUID, Kept]) -> list[dict[str, str]]:
    """The first of the kept records, by number."""
    by_name = sorted(kept.items(), key=lambda item: (item[1].name, item[0]))
    return [record.as_json(record_id) for record_id, record in by_name[:NAMED]]
