"""One order of locks for a request that creates several documents (issue #502).

Every create locks the rows its document depends on and then, for a gap-free
series, the counter, and holds both until the commit. A request with several
documents would take the second document's rows while it holds the first one's
number, and wait for somebody who holds those rows and waits for the number.
So it takes all locks before its first document, in the order in which a single
create takes them: the source rows of all documents, then their counters.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Any

from erp_core import errors, naming
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.permissions import can

from erp_api.models import WriteSpec, get_write_spec
from erp_api.resource.children import _prepare_child_rows
from erp_api.resource.compiled import _bundle_for, user_permission_link_defaults
from erp_api.resource.emptying import emptied_fields, empty_values
from erp_api.resource.errors import validate_write_values
from erp_api.resource.write import RequestHookContext

__all__ = ["lock_new_documents"]


async def lock_new_documents(
    engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
) -> None:
    """Take every lock that creating ``documents`` will need, all at once.

    Refuses nothing: a document that cannot be created is left out here and
    refused with its own message when its turn comes.
    """
    if len(documents) <= 1:
        return
    compiled, etag = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    if not can(
        await _bundle_for(engine, entity_key),
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right="create",
        for_create=True,
    ):
        return
    spec = get_write_spec(str(engine.tenant_id), entity_key, compiled, etag)
    if engine.registries.hooks.hooks_for(entity_key, "lock_sources"):
        await _lock_sources(engine, entity_key, spec, documents)
    await _lock_counters(engine, compiled, spec, documents)


async def _lock_sources(
    engine: EngineHandle,
    entity_key: str,
    spec: WriteSpec,
    documents: Sequence[Mapping[str, Any]],
) -> None:
    """Let the hooks lock what the rows of all documents refer to."""
    new_rows: dict[str, list[Mapping[str, Any]]] = {name: [] for name in spec.child_targets}
    for document in documents:
        raw = {
            name: value for name, value in document.items() if name in spec.writable_child_targets
        }
        with suppress(errors.DomainError):
            prepared = await _prepare_child_rows(
                engine, entity_key=entity_key, parent_spec=spec, raw=raw, partial=False
            )
            for name, (_, rows) in prepared.items():
                new_rows[name].extend(values for _, values in rows)
    ctx = RequestHookContext(tenant_id=engine.tenant_id, user_id=engine.user_id, engine=engine)
    ctx.new_rows = new_rows
    await engine.registries.hooks.dispatch(entity_key, "lock_sources", None, ctx)


async def _lock_counters(
    engine: EngineHandle,
    compiled: CompiledEntity,
    spec: WriteSpec,
    documents: Sequence[Mapping[str, Any]],
) -> None:
    """Lock the counters that the documents number from, if the series is gap-free."""
    rule = compiled.naming if isinstance(compiled.naming, dict) else {}
    series = rule.get("series")
    if not rule.get("gap_free", False) or not isinstance(series, str):
        return
    if not naming.parse_series(series).field_names:
        keys = {naming.counter_key(series)}
    else:
        defaults = await engine.permissions.for_user_permissions(
            engine.tx.connection, tenant_id=engine.tenant_id, user_id=engine.user_id
        )
        keys = set()
        for document in documents:
            header = {
                name: value
                for name, value in document.items()
                if name not in spec.writable_child_targets
            }
            with suppress(errors.DomainError):
                values = validate_write_values(compiled.key, spec, header)
                values |= empty_values(spec, emptied_fields(spec, header))
                if defaults:
                    user_permission_link_defaults(compiled, values, rows=defaults)
                keys.add(naming.counter_key(series, fields=values))
    await naming.lock_counters(engine.tx.connection, tenant_id=engine.tenant_id, series_keys=keys)
