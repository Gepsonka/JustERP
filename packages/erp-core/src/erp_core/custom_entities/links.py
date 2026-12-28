"""Links without a foreign key (ADR 0016).

Those of entities made in the app, because one column holds the links of many
entities, and those a company added to a shipped entity as custom fields. So
whoever deletes a record asks here first whether one of them points to it.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.custom_entities.applied import CustomEntity, applied_entities
from erp_core.custom_entities.source import record_source
from erp_core.schema.sql import quote_identifier

__all__ = ["linking_entity"]


async def linking_entity(
    connection: Any, *, tenant_id: UUID, entity_key: str, record_id: UUID
) -> str | None:
    """An entity with a record that links to this one without a foreign key, if there is any.

    Records in the trash count too: they can come back. A record's own rows don't:
    they go with it.
    """
    for entity in (await applied_entities(connection, tenant_id=tenant_id)).values():
        fields = [
            str(field["name"])
            for field in entity.fields
            if field["type"] == "link" and field["target"] == entity_key
        ]
        if fields and await _links(connection, entity, fields, record_id):
            return entity.key
    return await _linked_by_custom_field(connection, tenant_id, entity_key, record_id)


async def _linked_by_custom_field(
    connection: Any, tenant_id: UUID, entity_key: str, record_id: UUID
) -> str | None:
    rows = await connection.fetch(
        "SELECT e.key, e.table_name, e.is_child, c.payload ->> 'name' AS field"
        " FROM meta.customization c JOIN meta.entity e ON e.key = c.target"
        " WHERE c.tenant_id = $1 AND c.kind = 'custom_field'"
        " AND c.payload ->> 'type' = 'link' AND c.payload ->> 'target' = $2",
        tenant_id,
        entity_key,
    )
    for row in rows:
        table = ".".join(quote_identifier(part) for part in str(row["table_name"]).split("."))
        found = await connection.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM {table}"  # noqa: S608 the catalog's own table
            f" WHERE tenant_id = $1 AND {_owner(is_child=row['is_child'])} <> $2"
            " AND custom ->> $3 = $4)",
            tenant_id,
            record_id,
            str(row["field"]),
            str(record_id),
        )
        if found:
            return str(row["key"])
    return None


def _owner(*, is_child: bool) -> str:
    """The column with the id of the record that a row is or belongs to."""
    return "parent_id" if is_child else "id"


async def _links(connection: Any, entity: CustomEntity, fields: list[str], record_id: UUID) -> bool:
    condition = " OR ".join(f'"{name}" = $2' for name in fields)
    found = await connection.fetchval(
        f"SELECT EXISTS (SELECT 1 FROM {record_source(entity).sql()}"  # noqa: S608 the kernel's source and checked field names
        f" WHERE tenant_id = $1 AND {_owner(is_child=entity.is_child)} <> $2 AND ({condition}))",
        entity.tenant_id,
        record_id,
    )
    return bool(found)
