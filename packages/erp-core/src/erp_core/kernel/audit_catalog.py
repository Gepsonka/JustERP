"""Entity tables and foreign-key cascades from the catalogue (issue #357).

The database decides what :mod:`erp_core.kernel.audit` audits beyond the
kernel tables: every entity and child table in ``meta.entity``, and the
rows ``ON DELETE CASCADE`` / ``SET NULL`` foreign keys delete or null past
the write layer. :func:`load_audit_catalog` reads both (pure);
:func:`apply_audit_catalog` installs the result in one synchronous step;
:func:`ensure_entity_audit` does both once per process (a lock, then a
re-check) until :func:`reset_entity_audit`.

**Cascades.** The kernel hooks the delete of every parent table whose
cascade chain reaches an audited table (``core.tenant`` excepted: deleting
a tenant removes the whole tenant and is not audited). Before the delete it
reads the dependent rows, one locked query per dependent table and batch,
and logs them as ``delete`` rows, or ``update`` rows of the nulled columns,
following the chain through unaudited tables (deleting an identity user
deletes ``core."user"``, which deletes the memberships). It writes in the
delete's transaction and savepoint: a refused delete leaves no audit row.
"""

from __future__ import annotations

import asyncio
import json
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.data import RowChange, TenantConnection, WriteEvent, write_hooks
from erp_core.data.writes.rowstore import SqlStore, store_for
from erp_core.kernel.audit import audit_table, audited_tables, log_changes, on_new_audited_table
from erp_core.kernel.audit_render import column_names, json_columns, quote_ident

__all__ = [
    "AuditCatalog",
    "CascadeKey",
    "apply_audit_catalog",
    "cascades_into_audited",
    "ensure_entity_audit",
    "load_audit_catalog",
    "reset_entity_audit",
]


class _State:
    """Whether the catalogue is installed in this process (reset to reload)."""

    loaded = False


_state = _State()


@dataclass(frozen=True, slots=True)
class AuditCatalog:
    """What the database says to audit: entity tables and cascading foreign keys."""

    entity_tables: frozenset[str]
    #: Cascading foreign keys by parent table, deduplicated, in catalogue order.
    cascades: Mapping[str, tuple[CascadeKey, ...]]


async def load_audit_catalog(connection: Any) -> AuditCatalog:
    """Read the audit catalogue; pure (changes nothing in this process).

    ``meta.entity`` lists every entity and child table, kernel and module,
    active or not; ``pg_constraint`` every ``ON DELETE CASCADE`` / ``SET
    NULL`` foreign key. :func:`apply_audit_catalog` installs the result.
    """
    rows = await connection.fetch("SELECT table_name FROM meta.entity")
    entity_tables = frozenset(str(row["table_name"]) for row in rows)
    cascades: dict[str, list[CascadeKey]] = {}
    for row in await connection.fetch(_CASCADES_SQL):
        child_columns = tuple(row["child_columns"])
        key = CascadeKey(
            parent=str(row["parent"]),
            child=str(row["child"]),
            parent_columns=tuple(row["parent_columns"]),
            child_columns=child_columns,
            set_null=None if row["action"] == "c" else (tuple(row["set_columns"]) or child_columns),
        )
        keys = cascades.setdefault(key.parent, [])
        if key not in keys:
            keys.append(key)
    return AuditCatalog(
        entity_tables=entity_tables,
        cascades={parent: tuple(keys) for parent, keys in cascades.items()},
    )


def apply_audit_catalog(catalog: AuditCatalog) -> None:
    """Install ``catalog``: audit its tables, swap in its cascades (no await: atomic)."""
    _cascades.clear()
    _cascades.update(catalog.cascades)
    for table in sorted(catalog.entity_tables):
        audit_table(table)
    _watch_cascades()
    _state.loaded = True


def reset_entity_audit() -> None:
    """Read the catalogue again on the next :func:`ensure_entity_audit`.

    Metadata changes (``meta_changed``) and module syncs call it, so the
    tables and foreign keys of a module installed at runtime are audited.
    Registered hooks stay; the cascades in effect stay until the reload.
    """
    _state.loaded = False


#: One lock per event loop: the first calls of a process load once.
_load_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


async def ensure_entity_audit(connection: Any) -> None:
    """Audit every entity table and cascade of the catalogue (once, until reset).

    Called by the engine transactions on their connection; metadata sync and
    the compiler register what they meet in between. Concurrent first calls
    load once (a lock, then a re-check).
    """
    if _state.loaded or not isinstance(store_for(connection), SqlStore):
        return
    loop = asyncio.get_running_loop()
    lock = _load_locks.setdefault(loop, asyncio.Lock())
    async with lock:
        if _state.loaded:
            return
        apply_audit_catalog(await load_audit_catalog(connection))


# ---------------------------------------------------------------------------
# Foreign-key cascades into audited tables
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CascadeKey:
    """An ``ON DELETE CASCADE`` / ``SET NULL`` foreign key into an audited table.

    Postgres runs these past the write layer, so no hook sees the dependent
    rows; the parent's delete hook audits them instead.
    """

    parent: str
    child: str
    parent_columns: tuple[str, ...]
    child_columns: tuple[str, ...]
    #: ``None`` for a cascading delete; the nulled columns for ``SET NULL``.
    set_null: tuple[str, ...] | None


#: Every cascading foreign key of the database, by parent table.
_cascades: dict[str, tuple[CascadeKey, ...]] = {}
_cascade_watched: set[str] = set()

#: Deleting a tenant removes the whole tenant: its rows are not audited.
_UNAUDITED_PARENTS: Final = frozenset({"core.tenant"})

_CASCADES_SQL: Final = """
SELECT pn.nspname || '.' || p.relname AS parent,
       cn.nspname || '.' || ch.relname AS child,
       c.confdeltype::text AS action,
       ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(num, pos)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.num
             ORDER BY k.pos) AS parent_columns,
       ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(num, pos)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num
             ORDER BY k.pos) AS child_columns,
       ARRAY(SELECT a.attname::text FROM unnest(c.confdelsetcols) k(num)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num)
         AS set_columns
  FROM pg_catalog.pg_constraint c
  JOIN pg_catalog.pg_class p ON p.oid = c.confrelid
  JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace
  JOIN pg_catalog.pg_class ch ON ch.oid = c.conrelid
  JOIN pg_catalog.pg_namespace cn ON cn.oid = ch.relnamespace
 WHERE c.contype = 'f' AND c.confdeltype IN ('c', 'n')
 ORDER BY 1, 2, c.conname
"""


def _watch_cascades() -> None:
    """Hook the delete of every parent whose cascade chain reaches an audited table.

    Runs when the catalogue is installed and whenever a table starts being
    audited (a new audited table can make any parent's chain relevant).
    """
    for parent in _cascades:
        if parent in _UNAUDITED_PARENTS or parent in _cascade_watched:
            continue
        if _reaches_audited(parent, frozenset({parent})):
            _cascade_watched.add(parent)
            write_hooks.register(parent, _audit_cascades, when="before")


def _on_new_table(table: str) -> None:
    del table  # any parent may now reach an audited table
    _watch_cascades()


def _reaches_audited(table: str, seen: frozenset[str]) -> bool:
    """Whether a delete of ``table`` cascades (at any depth) into an audited table."""
    for key in _cascades.get(table, []):
        if key.child in audited_tables():
            return True
        if (
            key.set_null is None
            and key.child not in seen
            and _reaches_audited(key.child, seen | {key.child})
        ):
            return True
    return False


def cascades_into_audited(parent: str) -> list[CascadeKey]:
    """The cascading foreign keys from ``parent`` whose chain reaches an audited table."""
    if parent in _UNAUDITED_PARENTS:
        return []
    return [
        key
        for key in _cascades.get(parent, [])
        if key.child in audited_tables()
        or (key.set_null is None and _reaches_audited(key.child, frozenset({parent, key.child})))
    ]


async def _audit_cascades(event: WriteEvent) -> None:
    """Before a parent delete: audit the rows its foreign keys will delete or null.

    One locked read per dependent table and batch, then the audit rows of a
    cascaded delete (``delete``) or ``SET NULL`` (``update`` of the nulled
    columns), in the delete's transaction and savepoint: if the delete
    fails, they go with it. Cascades are followed through unaudited tables
    too (deleting an identity user deletes ``core."user"``, which cascades
    into the memberships).
    """
    if event.op != "delete":
        return
    parents = [change.old for change in event.changes if change.old is not None]
    if not parents:
        return
    connection = event.connection
    plain = connection.unscoped if isinstance(connection, TenantConnection) else connection
    await _audit_deleted(plain, event.table, parents, event.tenant_id, frozenset({event.table}))


async def _audit_deleted(
    connection: Any,
    table: str,
    parents: list[dict[str, Any]],
    tenant_id: UUID | None,
    seen: frozenset[str],
) -> None:
    """Audit what deleting ``parents`` of ``table`` cascades into, depth first."""
    for key in cascades_into_audited(table):
        values: list[list[str]] = []
        for row in parents:
            parts = [row.get(column) for column in key.parent_columns]
            if None not in parts:
                values.append([str(part) for part in parts])
        if not values:
            continue
        dependents = await _dependents(connection, key, values, tenant_id)
        if not dependents:
            continue
        if key.child in audited_tables():
            changes = [
                RowChange(row, None)
                if key.set_null is None
                else RowChange(row, {**row, **dict.fromkeys(key.set_null)})
                for row in dependents
            ]
            await log_changes(connection, key.child, changes)
        if key.set_null is None and key.child not in seen:
            await _audit_deleted(connection, key.child, dependents, tenant_id, seen | {key.child})


async def _dependents(
    connection: Any, key: CascadeKey, values: list[list[str]], tenant_id: UUID | None
) -> list[dict[str, Any]]:
    """The child rows referencing ``values`` (one statement), locked like the cascade."""
    columns = ", ".join(f"{quote_ident(column)}::text" for column in key.child_columns)
    picks = ", ".join(f"v ->> {index}" for index in range(len(key.child_columns)))
    table = ".".join(quote_ident(part) for part in key.child.split(".", 1))
    args: list[Any] = [json.dumps(values)]
    scope = ""
    await json_columns(connection, key.child, ())  # caches the child's columns
    if tenant_id is not None and "tenant_id" in column_names(key.child):
        args.append(tenant_id)
        scope = " AND tenant_id = $2"
    lock = "FOR UPDATE" if key.set_null is None else "FOR NO KEY UPDATE"
    sql = (
        f"SELECT * FROM {table} WHERE ({columns}) IN"  # noqa: S608 identifiers quoted from the catalogue, values bound
        f" (SELECT {picks} FROM jsonb_array_elements($1::jsonb) AS v){scope} {lock}"
    )
    return [dict(row) for row in await connection.fetch(sql, *args)]


on_new_audited_table(_on_new_table)
