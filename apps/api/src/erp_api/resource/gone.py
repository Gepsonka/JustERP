"""Link defaults whose record is gone (issue #554)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity

from erp_api.resource.common import _split_table


async def drop_gone_link_defaults(
    engine: EngineHandle, compiled: CompiledEntity, documents: Sequence[dict[str, Any]]
) -> frozenset[str]:
    """Empty each link of new documents that holds a default with no record behind it.

    Such a default no longer fits, like a choice that was removed, and must not
    block what does not name it: a form sends it along. Returns the fields that
    were emptied somewhere.
    """
    dropped: set[str] = set()
    for field in compiled.fields:
        if field.type != "link" or not field.target or not field.default:
            continue
        holding = [
            values for values in documents if str(values.get(field.name)) == str(field.default)
        ]
        if holding and not await _exists(engine, field.target, field.default):
            for values in holding:
                values[field.name] = None
            dropped.add(field.name)
    return frozenset(dropped)


async def _exists(engine: EngineHandle, entity_key: str, record: object) -> bool:
    try:
        record_id = UUID(str(record))
        target, _etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
    except (ValueError, errors.NotFound):
        return False
    schema, table = _split_table(target.table)
    found = await engine.tx.connection.fetchval(
        f'SELECT 1 FROM "{schema}"."{table}"'  # noqa: S608 checked identifiers
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        record_id,
        engine.tenant_id,
    )
    return found is not None
