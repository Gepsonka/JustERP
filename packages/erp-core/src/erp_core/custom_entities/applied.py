"""The entities a company made and applied, as the rest of the engine reads them.

Shipped entities are in ``meta.entity``, which has no company. These belong to
one, so every question here names it, and whoever reads only ``meta.entity``
finds none of them.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Final
from uuid import UUID

from erp_core.custom_entities.copies import Copy
from erp_core.custom_entities.names import NAMESPACE, is_custom
from erp_core.data.writes import SharedEntity
from erp_core.kernel.schema.records import RECORD_TABLE, ROW_TABLE
from erp_core.weighted_cache import WeightedCache

__all__ = [
    "CustomEntity",
    "applied_entities",
    "applied_entity",
    "applied_entity_of",
    "entity_facts",
    "parents_of",
]


@dataclass(frozen=True, slots=True)
class EntityFacts:
    """What a place needs that only names an entity."""

    label: str
    is_submittable: bool


@dataclass(frozen=True)
class CustomEntity:
    """One applied entity of one company."""

    tenant_id: UUID
    id: UUID
    key: str
    version: int
    #: Names this content: another definition never has the same.
    revision: UUID
    #: The entity as :class:`~erp_core.definitions.EntityDefinition` data. Do not change it.
    definition: Mapping[str, Any]
    #: What roles may do: ``{"role": …, "permlevel": 0, "rights": […], "if_owner": …}``.
    permissions: tuple[Mapping[str, Any], ...]
    copies: tuple[Copy, ...]

    @property
    def is_child(self) -> bool:
        """Whether its records are rows of another entity's documents."""
        return bool(self.definition.get("is_child", False))

    @property
    def label(self) -> str:
        """What users call it."""
        return str(self.definition["label"])

    @property
    def is_submittable(self) -> bool:
        """Whether its records are drafts until somebody submits them."""
        return bool(self.definition.get("submittable", False))

    @property
    def table(self) -> str:
        """Which shared table has its records."""
        return ROW_TABLE if self.is_child else RECORD_TABLE

    @property
    def shared(self) -> SharedEntity:
        """What names it to the write layer."""
        return SharedEntity(self.id, self.key, self.revision)

    @property
    def series(self) -> str | None:
        """How its records are numbered; ``None`` for rows."""
        naming = self.definition.get("naming")
        return None if naming is None else str(naming["series"])

    @property
    def fields(self) -> list[Mapping[str, Any]]:
        """Its fields as data."""
        return list(self.definition["fields"])

    @property
    def listed(self) -> dict[str, Any]:
        """The columns of ``meta.entity`` that lists of entities read."""
        return {
            "key": self.key,
            "module": NAMESPACE,
            "label": self.label,
            "table_name": self.table,
            "is_child": self.is_child,
            "is_submittable": self.is_submittable,
            "is_singleton": False,
        }

    @cached_property
    def child_fields(self) -> dict[str, str]:
        """The entity of the rows under each ``table`` field."""
        return {
            str(field["name"]): str(field["target"])
            for field in self.fields
            if field["type"] == "table"
        }

    @cached_property
    def stamp(self) -> str:
        """Changes whenever the compiled entity does: content, or a copy that is complete."""
        ready = ",".join(copy.column for copy in self.copies if copy.is_complete)
        return f"{self.revision}:{ready}"


_ENTITIES_SQL: Final = """
SELECT e.id, e.key, v.version, v.id AS revision,
       (SELECT coalesce(jsonb_agg(jsonb_build_array(
                   c.column_name, c.fieldname, c.value_type, c.is_complete)
                   ORDER BY c.column_name), '[]'::jsonb)
          FROM meta.custom_entity_copy c
         WHERE c.tenant_id = $1 AND c.entity_id = e.id) AS copies
  FROM meta.custom_entity e
  JOIN meta.custom_entity_version v
    ON v.tenant_id = e.tenant_id AND v.entity_id = e.id AND v.version = e.applied_version
 WHERE e.tenant_id = $1
"""

type _Content = tuple[Mapping[str, Any], tuple[Mapping[str, Any], ...]]

#: Definition and permissions by revision, which never change. Weighed in characters.
_contents: WeightedCache[UUID, _Content] = WeightedCache(16_000_000)


async def applied_entities(
    connection: Any, *, tenant_id: UUID, keys: Collection[str] | None = None
) -> dict[str, CustomEntity]:
    """The applied entities of a company by key: all, or those of ``keys`` it has."""
    if keys is None:
        rows = await connection.fetch(f"{_ENTITIES_SQL} ORDER BY e.key", tenant_id)
    elif wanted := sorted(key for key in keys if is_custom(key)):
        rows = await connection.fetch(
            f"{_ENTITIES_SQL} AND e.key = ANY($2::text[]) ORDER BY e.key", tenant_id, wanted
        )
    else:
        return {}
    return {entity.key: entity for entity in await _with_contents(connection, tenant_id, rows)}


async def applied_entity(connection: Any, *, tenant_id: UUID, key: str) -> CustomEntity | None:
    """The applied entity ``key`` of a company, if it has one."""
    return (await applied_entities(connection, tenant_id=tenant_id, keys=[key])).get(key)


async def entity_facts(
    connection: Any, *, tenant_id: UUID, keys: Collection[str]
) -> dict[str, EntityFacts]:
    """Name and kind of the entities ``keys``, shipped or made; unknown ones are left out."""
    made = await applied_entities(connection, tenant_id=tenant_id, keys=keys)
    found = {key: EntityFacts(entity.label, entity.is_submittable) for key, entity in made.items()}
    if shipped := sorted(key for key in keys if not is_custom(key)):
        for row in await connection.fetch(
            "SELECT key, label, is_submittable FROM meta.entity WHERE key = ANY($1::text[])",
            shipped,
        ):
            found[row["key"]] = EntityFacts(str(row["label"]), bool(row["is_submittable"]))
    return found


async def applied_entity_of(
    connection: Any, *, tenant_id: UUID, entity_id: UUID
) -> CustomEntity | None:
    """The applied entity whose records have ``entity_id``."""
    rows = await connection.fetch(f"{_ENTITIES_SQL} AND e.id = $2", tenant_id, entity_id)
    found = await _with_contents(connection, tenant_id, rows)
    return found[0] if found else None


async def _with_contents(connection: Any, tenant_id: UUID, rows: list[Any]) -> list[CustomEntity]:
    known: dict[UUID, _Content] = {}
    for row in rows:
        if (content := _contents.get(row["revision"])) is not None:
            known[row["revision"]] = content
    missing = [row["revision"] for row in rows if row["revision"] not in known]
    if missing:
        for row in await connection.fetch(
            "SELECT id, definition, permissions,"
            " length(definition::text) + length(permissions::text) AS size"
            " FROM meta.custom_entity_version"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
            tenant_id,
            missing,
        ):
            content = (_json(row["definition"]), tuple(_json(row["permissions"])))
            known[row["id"]] = content
            _contents.put(row["id"], content, int(row["size"]))
    return [
        CustomEntity(
            tenant_id=tenant_id,
            id=row["id"],
            key=str(row["key"]),
            version=int(row["version"]),
            revision=row["revision"],
            definition=known[row["revision"]][0],
            permissions=known[row["revision"]][1],
            copies=tuple(Copy(*copy) for copy in _json(row["copies"])),
        )
        for row in rows
    ]


async def parents_of(
    connection: Any, *, tenant_id: UUID, child: str
) -> dict[tuple[str, str], CustomEntity]:
    """Who has rows of the entity ``child``: the parent by its key and ``table`` field."""
    return {
        (parent.key, field): parent
        for parent in (await applied_entities(connection, tenant_id=tenant_id)).values()
        for field, target in parent.child_fields.items()
        if target == child
    }


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value
