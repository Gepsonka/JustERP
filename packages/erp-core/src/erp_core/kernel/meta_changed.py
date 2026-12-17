"""``meta_changed`` after commit, from the metadata tables' write hooks (issue #361).

The compiled-metadata cache lives in every API replica and in the worker
(``ARCHITECTURE.md`` §7.5). A write to one of the tables that feed
compilation used to fire the ``meta.notify_meta_changed`` trigger; it is a
kernel after-write hook now, on the same tables, publishing on the same
channel with the same payload through :func:`erp_core.data.publish.publish`
(sent after the transaction commits, never for a rolled-back one)::

    {"tenant_id": <uuid or null>, "entity_key": <key or null>, "module": <name or null>}

Scope rules (unchanged): the global catalogue tables carry their entity key
(``meta.entity``, ``meta.field``, ``meta.view``, ``meta.permission``,
``meta.record_rule``, ``meta.workflow``), ``meta.patch`` the entity its
target names, ``meta.customization`` its tenant plus the entity its target
names (longest-prefix match: ``"<entity>"`` or ``"<entity>.<view>"``),
``meta.tenant_module`` its tenant with no entity (enablement reshapes every
entity's patch set) and ``meta.installed_module`` its module (the listener
evicts everything). A null field matches everything.

Foreign-key cascades never reach the write layer, so they publish nothing:
deleting a ``core.tenant`` row (its customizations and ``tenant_module``
rows go with it) or a ``core.user`` row (``customization.created_by``
becomes null). That is acceptable: no cached document of a deleted tenant
is ever served again, and ``created_by`` does not feed compilation.

One message per transaction: the payloads of a batch, and of every batch in
the transaction, are merged into the narrowest one that covers them all
(:func:`merge_scopes`): a field the scopes disagree on becomes null, so the
merged eviction is a superset of each original one.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any, Final

from erp_core.data.publish import publish, register_coalescer
from erp_core.data.write_hooks import RowChange, WriteEvent, write_hooks

__all__ = [
    "META_CHANGED_CHANNEL",
    "META_CHANGED_TABLES",
    "merge_scopes",
    "publish_meta_changed",
    "register_meta_changed_hooks",
]

#: The channel the compiled-metadata cache listens on.
META_CHANGED_CHANNEL: Final = "meta_changed"

#: Tables whose rows carry the entity key in ``entity_key``.
_ENTITY_KEYED: Final = frozenset(
    {"meta.field", "meta.view", "meta.permission", "meta.record_rule", "meta.workflow"}
)

#: Every table whose writes change compilation.
META_CHANGED_TABLES: Final = (
    "meta.entity",
    *sorted(_ENTITY_KEYED),
    "meta.patch",
    "meta.customization",
    "meta.tenant_module",
    "meta.installed_module",
)

_FIELDS: Final = ("tenant_id", "entity_key", "module")

#: Longest-prefix entity per target, one query per batch.
_ENTITY_FOR_TARGETS: Final = (
    "SELECT t.target, ("
    "SELECT e.key FROM meta.entity e"
    " WHERE e.key = t.target OR t.target LIKE e.key || '.%'"
    " ORDER BY length(e.key) DESC LIMIT 1) AS entity_key"
    " FROM unnest($1::text[]) AS t(target)"
)

type Scope = tuple[str | None, str | None, str | None]


def _payload(scope: Scope) -> str:
    return json.dumps(dict(zip(_FIELDS, scope, strict=True)), separators=(", ", ": "))


def _scope(payload: str) -> Scope:
    data = json.loads(payload)
    return (data.get("tenant_id"), data.get("entity_key"), data.get("module"))


def _merge(scopes: Iterable[Scope]) -> Scope:
    distinct = list(dict.fromkeys(scopes))
    if not distinct:
        raise ValueError("nothing to merge")
    if len(distinct) == 1:
        return distinct[0]
    # A module scope without an entity evicts everything (the listener's
    # rule); merging it must not narrow that to one tenant.
    if any(module is not None and entity is None for _, entity, module in distinct):
        return (None, None, None)
    first, *rest = distinct
    merged = list(first)
    for scope in rest:
        merged = [
            mine if mine == theirs else None for mine, theirs in zip(merged, scope, strict=True)
        ]
    return (merged[0], merged[1], merged[2])


def merge_scopes(payloads: Sequence[str]) -> str:
    """Merge ``meta_changed`` payloads into one that covers them all.

    Fields the payloads agree on stay; the others become null, which the
    listener reads as "every tenant", "every entity" or "no module" (with
    no entity: evict everything). A module payload without an entity
    already means "evict everything", so merging one with anything else
    gives the all-null payload.
    """
    return _payload(_merge(_scope(payload) for payload in payloads))


async def publish_meta_changed(
    connection: Any,
    *,
    tenant_id: str | None = None,
    entity_key: str | None = None,
    module: str | None = None,
) -> None:
    """Publish one ``meta_changed`` after the transaction on ``connection`` commits."""
    await publish(connection, META_CHANGED_CHANNEL, _payload((tenant_id, entity_key, module)))


def _rows(changes: Sequence[RowChange]) -> list[dict[str, Any]]:
    """The row each change is about: the new one, the old one for a delete."""
    return [change.new if change.new is not None else change.old or {} for change in changes]


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


async def _entities_for_targets(connection: Any, targets: set[str]) -> dict[str, str | None]:
    if not targets:
        return {}
    rows = await connection.fetch(_ENTITY_FOR_TARGETS, sorted(targets))
    return {str(row["target"]): _text(row["entity_key"]) for row in rows}


async def _scopes(event: WriteEvent) -> list[Scope]:
    rows = _rows(event.changes)
    table = event.table
    if table == "meta.entity":
        return [(None, _text(row.get("key")), None) for row in rows]
    if table in _ENTITY_KEYED:
        return [(None, _text(row.get("entity_key")), None) for row in rows]
    if table == "meta.tenant_module":
        return [(_text(row.get("tenant_id")), None, None) for row in rows]
    if table == "meta.installed_module":
        return [(None, None, _text(row.get("name"))) for row in rows]
    # meta.patch and meta.customization name their entity through a target.
    targets = {str(row["target"]) for row in rows if row.get("target")}
    entity_of = await _entities_for_targets(event.connection, targets)
    tenant_scoped = table == "meta.customization"
    return [
        (
            _text(row.get("tenant_id")) if tenant_scoped else None,
            entity_of.get(str(row.get("target"))) if row.get("target") else None,
            None,
        )
        for row in rows
    ]


async def publish_on_meta_write(event: WriteEvent) -> None:
    """After-write hook: one ``meta_changed`` for the batch, sent after commit."""
    if not event.changes:
        return
    merged = _merge(await _scopes(event))
    await publish(event.connection, META_CHANGED_CHANNEL, _payload(merged))


def register_meta_changed_hooks() -> None:
    """Register the hook on every table in :data:`META_CHANGED_TABLES` (idempotent).

    Called when this module is imported (:mod:`erp_core.tables` imports it),
    so every process that writes these tables publishes.
    """
    register_coalescer(META_CHANGED_CHANNEL, merge_scopes)
    for table in META_CHANGED_TABLES:
        registered = write_hooks.registrations(table, "after")
        if not any(entry.hook is publish_on_meta_write for entry in registered):
            write_hooks.register(table, publish_on_meta_write, when="after")


register_meta_changed_hooks()
