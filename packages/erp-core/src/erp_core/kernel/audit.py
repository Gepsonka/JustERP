"""The audit trail as kernel write hooks (issue #357, ``ARCHITECTURE.md`` §19).

Every write to an audited table leaves one ``audit.change_log`` row per
changed row, in the writer's transaction: a kernel after-write hook
(``module=None``) on each audited table, so it holds on every path that
writes through :mod:`erp_core.data.writes` (typed writes, bulk writes,
child rows, :func:`~erp_core.data.raw_write`). It replaces the
``audit.log_change`` trigger and keeps its row shape:

- ``action`` is ``insert``, ``update`` or ``delete`` (an upsert logs an
  ``insert`` or an ``update`` per row, as the row trigger did);
- ``diff`` is the whole row for an insert or a delete, and for an update
  ``{column: {"old": ..., "new": ...}}`` over the columns whose value
  changed, ignoring the bookkeeping columns ``modified_at``, ``modified_by``
  and ``version``; an update that changed nothing else logs nothing. Values
  are rendered as ``to_jsonb`` renders them (``json``/``jsonb`` columns
  nested, numbers exact, timestamps in ISO form, ``bytea`` as hex text);
- ``tenant_id`` and ``document_id`` come from the row (``document_id`` is
  ``NULL`` for a row without a single ``id``); rows that carry no tenant
  (global catalogue rows) are not audited;
- ``actor`` is the user of the transaction (:func:`audit_actor`, set by
  :func:`erp_core.db.engine_transaction_for` and its job twin) and
  ``request_id`` the API request (:func:`audit_request`, set by the API's
  request-id middleware). Both are Python context, never SQL session state.

One ``INSERT`` writes the audit rows of a whole statement batch, so a bulk
write stays set-based.

**Which tables.** The kernel tables listed in :data:`KERNEL_AUDITED_TABLES`
(registered when :mod:`erp_core.tables` is imported), every entity table of
the metadata catalogue (``meta.entity``: loaded once per process by
:func:`ensure_entity_audit`, which the engine transactions call, and
registered as metadata sync and the compiler meet entities, so a module
installed at runtime is audited at once), and the extra tables a module
declares with :func:`audit_table` (the printing module's history tables).

**Append-only.** A kernel before-write hook on ``audit.change_log`` refuses
deletes and every update except an anonymization scrub
(:func:`audit_scrub`), which may rewrite ``diff`` and nothing else; it
replaces the ``audit.reject_unsafe_change_log_update`` trigger with the
same messages. Inserting stamps the request id on rows written without
one. Partition maintenance is DDL, not a row write (see
``erp_worker.maintenance``).

**Foreign-key cascades.** Postgres deletes or nulls the rows an ``ON DELETE
CASCADE`` / ``SET NULL`` foreign key names past the write layer. The
kernel reads those foreign keys from the catalogue (with the entity
tables) and hooks the delete of each parent whose key cascades into an
audited table: before the delete it reads the dependent rows (one locked
query per dependent table and batch) and logs them as ``delete`` rows, or
``update`` rows of the nulled columns, following cascades through
unaudited tables too. Deleting a tenant (``core.tenant``) is not audited:
the whole tenant goes.

Writes that bypass the write layer otherwise (``COPY``, SQL run outside
the engine) are not audited.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.data import (
    RowChange,
    Table,
    TenantConnection,
    WriteEvent,
    insert_many,
    write_hooks,
)
from erp_core.data.writes.rowstore import SqlStore, store_for
from erp_core.tables import CHANGE_LOG

__all__ = [
    "AUDIT_TABLE",
    "KERNEL_AUDITED_TABLES",
    "AuditCatalog",
    "CascadeKey",
    "apply_audit_catalog",
    "audit_actor",
    "audit_request",
    "audit_scrub",
    "audit_table",
    "audited_tables",
    "cascades_into_audited",
    "current_actor",
    "current_request_id",
    "ensure_entity_audit",
    "forget_column_types",
    "load_audit_catalog",
    "register_kernel_audit",
    "reset_entity_audit",
]

logger = logging.getLogger(__name__)

#: The audit trail itself (§19); never audited, append-only.
AUDIT_TABLE: Final = "audit.change_log"

#: Kernel tables audited outside the entity catalogue, with the keys their
#: diffs leave out (``core.tenant_asset`` stores up to 256 KiB of bytes).
#: ``meta.permission`` and ``meta.record_rule`` hold global rows too: only
#: their tenant rows are audited.
KERNEL_AUDITED_TABLES: Final[Mapping[str, frozenset[str]]] = {
    "core.role": frozenset(),
    "core.user_role": frozenset(),
    "core.user_permission": frozenset(),
    "core.role_profile": frozenset(),
    "core.role_profile_role": frozenset(),
    "core.user_role_profile": frozenset(),
    "core.module_profile": frozenset(),
    "core.user_module_profile": frozenset(),
    "core.doc_share": frozenset(),
    "core.tenant_member": frozenset(),
    "core.invitation": frozenset(),
    "core.tenant_asset": frozenset({"data"}),
    "meta.customization": frozenset(),
    "meta.permission": frozenset(),
    "meta.record_rule": frozenset(),
}

#: Columns an update may change without leaving an audit row.
_BOOKKEEPING: Final = frozenset({"modified_at", "modified_by", "version"})

_JSON_TYPES: Final = ("json", "jsonb")

# ---------------------------------------------------------------------------
# Who and which request: Python context, never SQL session state
# ---------------------------------------------------------------------------
_actor: ContextVar[UUID | None] = ContextVar("erp_audit_actor", default=None)
_request_id: ContextVar[str | None] = ContextVar("erp_audit_request_id", default=None)
_scrubbing: ContextVar[bool] = ContextVar("erp_audit_scrubbing", default=False)


def current_actor() -> UUID | None:
    """The user audit rows written now are attributed to (``None``: no user)."""
    return _actor.get()


def current_request_id() -> str | None:
    """The API request audit rows written now belong to (``None`` outside one)."""
    return _request_id.get()


def _actor_id(actor: UUID | str | None) -> UUID | None:
    if actor is None or actor == "":
        return None
    try:
        return actor if isinstance(actor, UUID) else UUID(str(actor))
    except ValueError:
        return None  # not a user id (a service subject): nothing to attribute


@contextmanager
def audit_actor(actor: UUID | str | None) -> Iterator[None]:
    """Attribute the audit rows written inside the block to ``actor``.

    The engine transactions set it for their user (``None`` or a value that
    is not a UUID records no actor, as an unset ``app.user_id`` did).
    """
    token = _actor.set(_actor_id(actor))
    try:
        yield
    finally:
        _reset(_actor, token, default=None)


@contextmanager
def audit_request(request_id: str | None) -> Iterator[None]:
    """Stamp the audit rows written inside the block with ``request_id``."""
    token = _request_id.set(request_id or None)
    try:
        yield
    finally:
        _reset(_request_id, token, default=None)


@contextmanager
def audit_scrub() -> Iterator[None]:
    """Allow rewriting ``audit.change_log.diff`` inside the block.

    Only the anonymization scrub uses it: it replaces superseded personal
    values in old diffs. Everything else about an audit row stays
    immutable, and nothing may delete one.
    """
    token = _scrubbing.set(True)
    try:
        yield
    finally:
        _reset(_scrubbing, token, default=False)


def _reset[T](var: ContextVar[T], token: Any, *, default: T) -> None:
    """Undo a context set; a block left in another context restores the default."""
    try:
        var.reset(token)
    except ValueError:
        var.set(default)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
_audited: dict[str, frozenset[str]] = {}
#: Whether :func:`ensure_entity_audit` read the catalogue in this process.
_loaded: dict[str, bool] = {"entities": False}


def audit_table(table: str | Table, *, redact: Iterable[str] = ()) -> None:
    """Audit every write to ``table`` (``schema.table``); idempotent.

    ``redact`` names columns left out of the diffs (large or binary
    values); it is fixed by the first registration. A table registered
    again keeps one hook, and asking for another redaction then is refused,
    so no caller can hide columns of a table someone else audits.
    """
    name = table if isinstance(table, str) else table.name
    if name == AUDIT_TABLE:
        raise ValueError("the audit log itself is not audited")
    known = _audited.get(name)
    wanted = frozenset(redact)
    if known is not None:
        if wanted and wanted != known:
            raise ValueError(f"{name} is audited already; its redaction cannot change")
        return
    _audited[name] = wanted
    write_hooks.register(name, _write_audit, when="after")
    _watch_cascades_into(name)


def audited_tables() -> frozenset[str]:
    """The tables this process audits so far."""
    return frozenset(_audited)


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
    for table in list(_audited):
        _watch_cascades_into(table)
    _loaded["entities"] = True


def reset_entity_audit() -> None:
    """Read the catalogue again on the next :func:`ensure_entity_audit`.

    Metadata changes (``meta_changed``) and module syncs call it, so the
    tables and foreign keys of a module installed at runtime are audited.
    Registered hooks stay; the cascades in effect stay until the reload.
    """
    _loaded["entities"] = False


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
    if _loaded["entities"] or not isinstance(store_for(connection), SqlStore):
        return
    loop = asyncio.get_running_loop()
    lock = _load_locks.setdefault(loop, asyncio.Lock())
    async with lock:
        if _loaded["entities"]:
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


def _watch_cascades_into(child: str) -> None:
    """Hook the delete of every parent whose cascades reach ``child`` (or any audited table)."""
    del child  # a new audited table can make any parent's cascade chain relevant
    for parent in _cascades:
        if parent in _UNAUDITED_PARENTS or parent in _cascade_watched:
            continue
        if _reaches_audited(parent, frozenset({parent})):
            _cascade_watched.add(parent)
            write_hooks.register(parent, _audit_cascades, when="before")


def _reaches_audited(table: str, seen: frozenset[str]) -> bool:
    """Whether a delete of ``table`` cascades (at any depth) into an audited table."""
    for key in _cascades.get(table, []):
        if key.child in _audited:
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
        if key.child in _audited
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
        if key.child in _audited:
            changes = [
                RowChange(row, None)
                if key.set_null is None
                else RowChange(row, {**row, **dict.fromkeys(key.set_null)})
                for row in dependents
            ]
            await _log_changes(connection, key.child, changes)
        if key.set_null is None and key.child not in seen:
            await _audit_deleted(connection, key.child, dependents, tenant_id, seen | {key.child})


async def _dependents(
    connection: Any, key: CascadeKey, values: list[list[str]], tenant_id: UUID | None
) -> list[dict[str, Any]]:
    """The child rows referencing ``values`` (one statement), locked like the cascade."""
    columns = ", ".join(f"{_quote_ident(column)}::text" for column in key.child_columns)
    picks = ", ".join(f"v ->> {index}" for index in range(len(key.child_columns)))
    table = ".".join(_quote_ident(part) for part in key.child.split(".", 1))
    args: list[Any] = [json.dumps(values)]
    scope = ""
    await _json_columns(connection, key.child, ())  # caches the child's columns
    if tenant_id is not None and "tenant_id" in _column_types[key.child][0]:
        args.append(tenant_id)
        scope = " AND tenant_id = $2"
    lock = "FOR UPDATE" if key.set_null is None else "FOR NO KEY UPDATE"
    sql = (
        f"SELECT * FROM {table} WHERE ({columns}) IN"  # noqa: S608 identifiers quoted from the catalogue, values bound
        f" (SELECT {picks} FROM jsonb_array_elements($1::jsonb) AS v){scope} {lock}"
    )
    return [dict(row) for row in await connection.fetch(sql, *args)]


# ---------------------------------------------------------------------------
# The audit hook
# ---------------------------------------------------------------------------
async def _write_audit(event: WriteEvent) -> None:
    """Write one audit row per changed row of ``event`` (one INSERT per tenant)."""
    await _log_changes(event.connection, event.table, event.changes)


async def _log_changes(connection: Any, table: str, changes: Sequence[RowChange]) -> None:
    """The audit rows of ``changes`` to ``table``: one INSERT per tenant."""
    redact = _audited.get(table, frozenset())
    json_columns = await _json_columns(connection, table, changes)
    by_tenant: dict[UUID, list[dict[str, Any]]] = {}
    actor = _actor.get()
    for change in changes:
        audit = _audit_row(table, change, json_columns, redact)
        if audit is None:
            continue
        tenant, row = audit
        row["actor"] = actor
        by_tenant.setdefault(tenant, []).append(row)
    for tenant, rows in by_tenant.items():
        await insert_many(connection, CHANGE_LOG, rows, tenant_id=tenant)


def _audit_row(
    table: str,
    change: RowChange,
    json_columns: frozenset[str],
    redact: frozenset[str],
) -> tuple[UUID, dict[str, Any]] | None:
    """The audit row for one change and its tenant (``None``: nothing to log)."""
    row = change.new if change.new is not None else change.old
    if row is None:
        return None
    tenant = _uuid(row.get("tenant_id"))
    if tenant is None:
        return None  # a global catalogue row: nothing attributable
    if change.old is None:
        action = "insert"
        diff: dict[str, Any] = _rendered(row, json_columns, redact)
    elif change.new is None:
        action = "delete"
        diff = _rendered(row, json_columns, redact)
    else:
        action = "update"
        diff = _update_diff(change.old, change.new, json_columns, redact)
        if not diff:
            return None
    return tenant, {
        "entity": table,
        "document_id": _uuid(row.get("id")),
        "action": action,
        "diff": _dumps(diff),
    }


def _update_diff(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    json_columns: frozenset[str],
    redact: frozenset[str],
) -> dict[str, Any]:
    """``{column: {"old", "new"}}`` over the changed non-bookkeeping columns."""
    diff: dict[str, Any] = {}
    for column, value in new.items():
        if column in _BOOKKEEPING or column in redact:
            continue
        before = old.get(column)
        is_json = column in json_columns
        if _same(before, value, is_json=is_json):
            continue
        diff[column] = {
            "old": _column_value(before, is_json=is_json),
            "new": _column_value(value, is_json=is_json),
        }
    return diff


def _same(before: Any, after: Any, *, is_json: bool) -> bool:
    """``IS NOT DISTINCT FROM`` on the jsonb renderings of two stored values."""
    if is_json and isinstance(before, str) and isinstance(after, str):
        return bool(_parse(before) == _parse(after))
    return bool(before == after)


def _parse(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def _rendered(
    row: Mapping[str, Any], json_columns: frozenset[str], redact: frozenset[str]
) -> dict[str, Any]:
    return {
        column: _column_value(value, is_json=column in json_columns)
        for column, value in row.items()
        if column not in redact
    }


def _uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Rendering values as to_jsonb does
# ---------------------------------------------------------------------------
class _RawJson:
    """Already-serialized JSON (a stored json/jsonb value, an exact number)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


def _column_value(value: Any, *, is_json: bool) -> Any:
    """A stored column value as ``to_jsonb`` renders it (json/jsonb arrive as text)."""
    if is_json and isinstance(value, str):
        return _RawJson(value)
    return _jsonable(value)


def _jsonable(value: Any) -> Any:
    """``value`` as ``to_jsonb`` renders it, ready for :func:`_dumps`."""
    if value is None or isinstance(value, bool | int | str):
        return value
    for kind, render in _RENDERERS:
        if isinstance(value, kind):
            return render(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return [_jsonable(item) for item in value]
    return str(value)


def _float(value: float) -> Any:
    if math.isfinite(value):
        return value
    if math.isnan(value):
        return "NaN"
    return "Infinity" if value > 0 else "-Infinity"


def _decimal(value: Decimal) -> Any:
    """A numeric as exact JSON number text, keeping its scale (``10.50``)."""
    return _RawJson(format(value, "f")) if value.is_finite() else str(value)


def _bytes(value: bytes | bytearray | memoryview) -> str:
    return "\\x" + bytes(value).hex()


def _iso(value: datetime) -> str:
    """ISO 8601 as Postgres prints it: trailing zero fractions trimmed."""
    text = value.isoformat()
    if value.microsecond:
        head, dot, rest = text.partition(".")
        digits = rest[:6].rstrip("0")
        text = f"{head}{dot}{digits}{rest[6:]}"
    return text


#: Scalar renderers in match order (``datetime`` before its base ``date``).
_RENDERERS: Final[tuple[tuple[type | tuple[type, ...], Callable[[Any], Any]], ...]] = (
    (float, _float),
    (Decimal, _decimal),
    (datetime, _iso),
    ((date, time), lambda value: value.isoformat()),
    ((timedelta, UUID), str),
    ((bytes, bytearray, memoryview), _bytes),
)


def _dumps(value: Any) -> str:
    """Serialize a :func:`_jsonable` tree (raw parts are spliced verbatim)."""
    if isinstance(value, _RawJson):
        return value.text
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(f"{json.dumps(key)}: {_dumps(item)}" for key, item in value.items())
            + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_dumps(item) for item in value) + "]"
    return json.dumps(value)


# ---------------------------------------------------------------------------
# Column types (only json/jsonb matter: asyncpg returns them as text)
# ---------------------------------------------------------------------------
_column_types: dict[str, tuple[frozenset[str], frozenset[str]]] = {}


def forget_column_types(table: str | None = None) -> None:
    """Drop the cached column types (of ``table``, or of all): after DDL."""
    if table is None:
        _column_types.clear()
    else:
        _column_types.pop(table, None)


async def _json_columns(
    connection: Any, table: str, changes: Sequence[RowChange]
) -> frozenset[str]:
    """The json/jsonb columns of ``table`` (read once; again when a column is new)."""
    if not isinstance(store_for(connection), SqlStore):
        return frozenset()  # the in-memory double stores Python values
    seen = {
        column for change in changes for row in (change.old, change.new) if row for column in row
    }
    cached = _column_types.get(table)
    if cached is None or not seen <= cached[0]:
        rows = await connection.fetch(
            "SELECT a.attname, format_type(a.atttypid, NULL) AS type_name"
            " FROM pg_catalog.pg_attribute a"
            " WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped",
            ".".join(_quote_ident(part) for part in table.split(".", 1)),
        )
        names = frozenset(str(row["attname"]) for row in rows)
        json_names = frozenset(
            str(row["attname"]) for row in rows if str(row["type_name"]) in _JSON_TYPES
        )
        cached = (names, json_names)
        _column_types[table] = cached
    return cached[1]


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# The audit log is append-only
# ---------------------------------------------------------------------------
def _append_only(message: str) -> errors.ImmutableDocument:
    return errors.ImmutableDocument(message)


async def _guard_change_log(event: WriteEvent) -> None:
    """Refuse deletes and unsanctioned updates; stamp the request id on inserts."""
    if event.op == "delete":
        raise _append_only("audit.change_log is append-only")
    rewrites = [change for change in event.changes if change.old is not None]
    if rewrites:
        if not _scrubbing.get():
            raise _append_only("audit.change_log may only be updated by the anonymization service")
        if event.raw or set(event.assignments) - {"diff"}:
            raise _append_only("audit.change_log updates may only rewrite the diff")
    request_id = _request_id.get()
    if request_id is not None:
        for change in event.changes:
            if change.old is None and change.new is not None:
                change.new.setdefault("request_id", request_id)


def register_kernel_audit() -> None:
    """Register the kernel audit hooks (idempotent).

    Called by the API and the worker at startup, next to
    :func:`~erp_core.kernel.access_guards.register_kernel_guards`, and when
    this module is imported (:mod:`erp_core.tables` imports it), so scripts
    and tests that write audited tables have them too. Hook order does not
    matter for the guards: a hooked write runs in a savepoint, so a write a
    guard refuses (before or after) leaves no audit row either.
    """
    for name, redact in KERNEL_AUDITED_TABLES.items():
        audit_table(name, redact=redact)
    registered = write_hooks.registrations(AUDIT_TABLE, "before")
    if not any(entry.hook is _guard_change_log for entry in registered):
        write_hooks.register(AUDIT_TABLE, _guard_change_log, when="before")


register_kernel_audit()
