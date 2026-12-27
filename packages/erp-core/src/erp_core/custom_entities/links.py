"""Links that records of entities made in the app hold (ADR 0016).

They have no foreign key, because one column holds the links of many entities.
So whoever deletes a record asks here first whether one of them points to it.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.custom_entities.applied import CustomEntity, applied_entities
from erp_core.custom_entities.source import record_source

__all__ = ["linking_entity"]


async def linking_entity(
    connection: Any, *, tenant_id: UUID, entity_key: str, record_id: UUID
) -> str | None:
    """An entity made in the app with a record that links to this one, if there is any.

    Records in the trash count too: they can come back.
    """
    for entity in (await applied_entities(connection, tenant_id=tenant_id)).values():
        fields = [
            str(field["name"])
            for field in entity.fields
            if field["type"] == "link" and field["target"] == entity_key
        ]
        if fields and await _links(connection, entity, fields, record_id):
            return entity.key
    return None


async def _links(connection: Any, entity: CustomEntity, fields: list[str], record_id: UUID) -> bool:
    condition = " OR ".join(f'"{name}" = $2' for name in fields)
    itself = " AND id <> $2" if not entity.is_child else ""
    found = await connection.fetchval(
        f"SELECT EXISTS (SELECT 1 FROM {record_source(entity).sql()}"  # noqa: S608 the kernel's source and checked field names
        f" WHERE tenant_id = $1{itself} AND ({condition}))",
        entity.tenant_id,
        record_id,
    )
    return bool(found)
