"""Document lifecycle, ledger, version and tree rules as kernel write hooks (issue #358).

These rules used to be Postgres triggers on every entity table. They are
kernel write hooks now (``module=None``), so they hold on every path that
writes through :mod:`erp_core.data.writes` once the process loaded them
(see below), in the writer's transaction. They
judge a write before its statement; only a raw update, whose new rows are
known after its statement alone, is judged (and its version bumped) after
it. A refusal raises :class:`DocumentRuleError`, and the write layer's
savepoint undoes the write.

Rules, per kind of entity table:

- **Documents** (every entity table that is neither a child nor a ledger):
  only drafts (``docstatus`` 0) can be deleted; a draft may stay a draft or
  be submitted (1); a submitted document may only change its
  ``allow_on_submit`` fields, ``workflow_state`` and bookkeeping, or be
  cancelled (2), which changes lifecycle state and bookkeeping only; a
  cancelled document is read-only except the soft-delete stamp and
  ``workflow_state``.
- **Approval workflows** (documents whose entity has an active workflow for
  the tenant): ``docstatus`` and ``workflow_state`` change only in the one
  write the engine's transition code declares, and a new row starts as a
  draft in the initial state (:mod:`erp_core.kernel._workflow_moves`, #410).
- **Child rows** (``is_child``): every insert, update and delete needs a
  draft parent, found through the parent entity's ``table`` field that
  targets the child under the row's ``parent_field``. A missing (or other
  tenant's) parent is refused like a foreign-key violation. The parents are
  read in one query per batch and locked ``FOR SHARE``, so a concurrent
  submit waits for the child write (and the other way round).
- **Ledger entries** (``ledger`` declared): append-only, no update or delete.
- **Versions** (documents and child rows): an update that changes content
  (any column besides ``version``, ``modified_at`` and ``modified_by``) and
  does not assign ``version`` itself gets ``version = version + 1`` and
  ``modified_at = now()``, so ETags and ``If-Match`` stay truthful on every
  path. One assignment covers the whole batch: when any row of it changes
  content, every row of it is bumped.
- **Trees** (``tree`` declared): a new or moved parent must be a live row of
  the same tenant, never the row itself or one of its descendants, and the
  moved row's depth plus the height of its subtree stays within
  ``max_depth``. One recursive query per batch walks the ancestors and the
  subtrees with the batch's own parents laid over the stored ones. Tree
  writes of one tenant serialize on its ``core.tenant`` row (``FOR NO KEY
  UPDATE``), so two concurrent re-parentings that together form a cycle
  cannot both commit: the second one sees the first.

Anonymization (section 19, issue #71) stays the only exception to the
immutability of what a document shows: when the transaction-local ``app.anonymize_entity`` setting
names the written entity, a submitted or cancelled row (or the child row of
one) may change exactly its ``personal_data`` columns and custom keys plus
bookkeeping, with ``docstatus`` pinned, and lose the custom keys no field has
any more. The values of custom fields the tenant deleted are no part of the
document: they may be removed from any document or child row
(:mod:`erp_core.metadata.custom_fields`, issue #482).

Which tables are entity tables comes from the catalog (``meta.entity``).
This module registers a catalog loader with
:mod:`erp_core.kernel.catalog_hooks`, whose
:func:`~erp_core.kernel.catalog_hooks.ensure_catalog_hooks` every writing
path awaits first (API and worker startup, engine transactions, module
enablement and its ``on_install`` seeds, the CLI's sample data, the
``config_as_code`` apply); the metadata sync reloads it, and
:func:`erp_core.store.entity_write_table` registers the entity it builds a
table for. Registration is idempotent; a reload drops the rules of tables
that left the catalog. A module table that is no entity asks for rules with
:func:`register_document_rules`.

Order on a table: these before hooks run first (registering them moves
hooks registered earlier behind them, module hooks and other kernel hooks
alike; the access guards of :mod:`erp_core.kernel.access_guards` watch no
entity table), then module before hooks, then a kernel re-check that judges
(and bumps) again whatever those changed, then
the statement, then the after hooks (module guards are after hooks; the
kernel's after registrations, which act on raw updates only, come last).
Among the kernel's: the ledger or lifecycle guard, the tree guard, then the
version bump, which only adds bookkeeping once the guards passed.

Refusals keep the response the resource API gave the trigger errors: a 400
naming the entity, "rejected by the database", with the ``invalid`` code.
The rule's own message (the trigger's) is logged and kept on
:attr:`DocumentRuleError.reason`.

The entities made in the app share two tables (ADR 0016). One hook there finds
the entity that a write is for and holds the rules of its definition; the typed
copies of values are filled in after everything else was judged.

The in-memory double (:mod:`erp_core.testing`) runs none of these rules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID, uuid4

from erp_core import errors
from erp_core.custom_entities.applied import CustomEntity, applied_entity_of, parents_of
from erp_core.custom_entities.copies import fill_copies
from erp_core.custom_entities.names import is_custom
from erp_core.custom_entities.source import record_source
from erp_core.data.write_hooks import (
    HookRegistration,
    RowChange,
    WriteEvent,
    WriteHook,
    write_hooks,
)
from erp_core.data.writes import NOW, Expr, In, Increment, Table, WriteError, update_where
from erp_core.data.writes.rowstore import SqlStore, store_for
from erp_core.kernel._workflow_moves import check_workflow_moves
from erp_core.kernel.catalog_hooks import register_catalog_loader
from erp_core.kernel.schema.records import SHARED_TABLES

if TYPE_CHECKING:
    from erp_core.metadata.compiler import CompiledEntity

__all__ = [
    "BOOKKEEPING",
    "DocumentRuleError",
    "DocumentTable",
    "TreeRule",
    "register_document_rules",
    "register_document_table",
    "registered_document_table",
    "unregister_document_table",
]

logger = logging.getLogger(__name__)

#: Columns every write may stamp; they never count as a content change.
BOOKKEEPING: Final = frozenset({"version", "modified_at", "modified_by"})

#: The anonymization exception's transaction-local setting (section 19).
ANONYMIZE_SETTING: Final = "app.anonymize_entity"

#: Depth cap when a tree block omits ``max_depth`` (as the metadata sync).
_DEFAULT_MAX_DEPTH: Final = 32

_DRAFT, _SUBMITTED, _CANCELLED = 0, 1, 2


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class DocumentRuleError(errors.ValidationError):
    """A document rule refused a write: the 400 the resource API gave the trigger.

    ``reason`` is the rule's own message (the former trigger message, such as
    ``Cannot change sales.sales_order document: it is submitted and
    immutable``). It is logged, not shown: the response names the entity and
    says "rejected by the database", as before.
    """

    def __init__(self, entity_key: str, reason: str) -> None:
        self._say(entity_key, "body", "rejected by the database", code="invalid")
        self.reason = reason

    def _say(self, entity_key: str, field: str, detail: str, *, code: str, **params: Any) -> None:
        super().__init__(
            f"Invalid {entity_key} values: {detail}",
            field_errors=[{"field": field, "message": detail, "code": code}],
            code=code,
            params={"entity": entity_key, **params},
        )


class TreeRuleError(DocumentRuleError):
    """A record cannot have the parent that was chosen. The person can choose another."""

    def __init__(
        self,
        spec: DocumentTable,
        rule: TreeRule,
        reason: str,
        detail: str,
        *,
        code: str,
        **params: Any,
    ) -> None:
        self._say(spec.entity, rule.parent, detail, code=code, **params)
        self.reason = f"Cannot set {spec.table} parent{reason}"
        logger.warning("Data violation on %s (document rule): %s", spec.entity, self.reason)


def _refuse(spec: DocumentTable, reason: str) -> DocumentRuleError:
    logger.warning("Data violation on %s (document rule): %s", spec.entity, reason)
    return DocumentRuleError(spec.entity, reason)


# ---------------------------------------------------------------------------
# Which tables: the catalog
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TreeRule:
    """A tree entity's parent column and depth cap (the entity's ``tree`` block)."""

    parent: str
    max_depth: int = _DEFAULT_MAX_DEPTH


@dataclass(frozen=True, slots=True)
class DocumentTable:
    """One table and the rules that apply to it.

    An entity table (``cataloged``) gets every rule its kind has. A module
    table outside the catalog gets only the rules its module asks for
    (:func:`register_document_rules`): ``lifecycle`` then means only that
    drafts alone are deleted (no ``allow_on_submit`` fields to read), and
    ``versioned`` the version bump. ``made`` is the entity of a company whose
    records are in a shared table.
    """

    table: str
    entity: str
    child: bool = False
    ledger: bool = False
    tree: TreeRule | None = None
    lifecycle: bool = True
    versioned: bool = True
    cataloged: bool = True
    made: CustomEntity | None = None

    @classmethod
    def from_made(cls, entity: CustomEntity) -> DocumentTable:
        """The rules of an entity made in the app."""
        return cls(
            table=entity.table,
            entity=entity.key,
            child=entity.is_child,
            tree=_tree_rule(entity.definition.get("tree")),
            made=entity,
        )

    @classmethod
    def from_compiled(cls, entity: CompiledEntity) -> DocumentTable:
        """The rules of a compiled entity."""
        tree = (
            TreeRule(entity.tree.parent, entity.tree.max_depth) if entity.tree is not None else None
        )
        return cls(
            table=entity.table,
            entity=entity.key,
            child=entity.is_child,
            ledger=entity.ledger is not None,
            tree=tree,
        )

    @classmethod
    def from_catalog(cls, row: Mapping[str, Any]) -> DocumentTable:
        """The rules of one ``meta.entity`` row (``key``, ``table_name``, ...)."""
        tree = _tree_rule(row["tree"])
        return cls(
            table=str(row["table_name"]),
            entity=str(row["key"]),
            child=bool(row["is_child"]),
            ledger=bool(row["ledger"]),
            tree=tree,
        )

    def hooks(self) -> list[WriteHook]:
        """The kernel hooks for this table, in the order they run.

        Each is registered before and after the write: it acts in the phase
        that knows the rows it judges (see :func:`_guard_phase`).
        """
        if self.ledger:
            return [_ledger_guard(self)]
        hooks: list[WriteHook] = []
        if self.child:
            hooks.append(_child_guard(self))
        elif self.lifecycle:
            hooks.append(_lifecycle_guard(self))
            if self.cataloged:
                hooks.append(_workflow_guard(self))
        if self.tree is not None and not self.child:
            hooks.append(_tree_guard(self, self.tree))
        if self.versioned:
            hooks.append(_version_bump(self))
        return hooks


def _tree_rule(value: Any) -> TreeRule | None:
    tree = json.loads(value) if isinstance(value, str) else value
    if not isinstance(tree, Mapping) or not isinstance(tree.get("parent"), str):
        return None
    depth = tree.get("max_depth")
    return TreeRule(
        str(tree["parent"]), int(depth) if isinstance(depth, int) else _DEFAULT_MAX_DEPTH
    )


@dataclass(slots=True)
class _Registered:
    """The hooks this process registered for one table."""

    spec: DocumentTable
    first: list[HookRegistration]  # before: the guards, then the judged mark
    final: HookRegistration  # before: the re-check after every other before hook
    after: list[HookRegistration]  # after: raw updates only


#: What this process registered, per table.
_registered: dict[str, _Registered] = {}

#: The event the first pass judged, with its assignments and new rows then.
_judged: ContextVar[tuple[WriteEvent, Any] | None] = ContextVar(
    "document_rules_judged", default=None
)


def _snapshot(event: WriteEvent) -> tuple[dict[str, Any], list[dict[str, Any] | None]]:
    rows = [dict(change.new) if change.new is not None else None for change in event.changes]
    return dict(event.assignments), rows


def _mark_judged() -> WriteHook:
    async def document_rules_judged(event: WriteEvent) -> None:
        """Remember what the first pass judged (assignments and new rows)."""
        if event.when == "before":
            _judged.set((event, _snapshot(event)))

    return document_rules_judged


def _recheck(guards: Sequence[WriteHook]) -> WriteHook:
    async def document_rules_recheck(event: WriteEvent) -> None:
        """Judge again what a module before hook changed after the first pass."""
        if event.when != "before" or event.op == "delete":
            return
        judged = _judged.get()
        if judged is not None and judged[0] is event and judged[1] == _snapshot(event):
            return
        for guard in guards:
            await guard(event)

    return document_rules_recheck


def _in_order(known: _Registered) -> bool:
    current = list(write_hooks.registrations(known.spec.table, "before"))
    first = len(known.first)
    return (
        [entry.hook for entry in current[:first]] == [entry.hook for entry in known.first]
        and bool(current)
        and current[-1].hook is known.final.hook
    )


def _place(spec: DocumentTable, hooks: Sequence[WriteHook], final: WriteHook) -> _Registered:
    """Register ``hooks`` first and ``final`` last among the table's before hooks."""
    first_hooks = [*hooks, _mark_judged()]
    ours = {id(hook) for hook in (*first_hooks, final)}
    others = [
        entry
        for entry in write_hooks.registrations(spec.table, "before")
        if id(entry.hook) not in ours
    ]
    for entry in others:
        entry.remove()
    first = [write_hooks.register(spec.table, hook, when="before") for hook in first_hooks]
    for entry in others:
        write_hooks.register(entry.table, entry.hook, when="before", module=entry.module)
    last = write_hooks.register(spec.table, final, when="before")
    return _Registered(spec, first, last, [])


def register_document_table(spec: DocumentTable) -> None:
    """Register the kernel hooks of ``spec`` (idempotent; replaces changed rules).

    The guards (and the version bump) go first among the table's before
    hooks, and a re-check goes last: hooks registered in between (module
    hooks) run after the first pass, and whatever they changed is judged
    again before the statement. A second call with the same rules only
    restores that order when hooks registered since broke it.
    """
    known = _registered.get(spec.table)
    if known is not None and known.spec == spec:
        if not _in_order(known):
            for entry in (*known.first, known.final):
                entry.remove()
            hooks = [entry.hook for entry in known.first[:-1]]
            placed = _place(spec, hooks, known.final.hook)
            known.first, known.final = placed.first, placed.final
        return
    if known is not None:
        unregister_document_table(spec.table)
    hooks = spec.hooks()
    placed = _place(spec, hooks, _recheck(hooks))
    placed.after = [write_hooks.register(spec.table, hook, when="after") for hook in hooks]
    _registered[spec.table] = placed


def registered_document_table(table: str) -> DocumentTable | None:
    """The rules this process enforces on ``table`` (``None``: not an entity table here)."""
    known = _registered.get(table)
    return known.spec if known is not None else None


def register_document_rules(
    table: str | Table, *, lifecycle: bool = False, version: bool = False
) -> None:
    """Hold kernel document rules on a module table that is no entity (idempotent).

    Entity tables get their rules from the catalog. A module table outside
    it that carries the standard document columns (``docstatus``,
    ``version``, ``modified_at``) may ask for them explicitly, once, where
    the module declares the table:

    - ``lifecycle``: only drafts (``docstatus`` 0) are deleted;
    - ``version``: an update or upsert that changes content without
      assigning ``version`` gets ``version + 1`` and ``modified_at = now()``
      (the table's writers then declare both columns).

    The rules are kernel hooks: they hold for every tenant, whether or not
    the module is enabled, as the former triggers did.
    """
    name = table if isinstance(table, str) else table.name
    known = _registered.get(name)
    if known is not None and known.spec.cataloged:
        raise ValueError(f"{name} is an entity table: the catalog holds its document rules")
    register_document_table(
        DocumentTable(
            table=name, entity=name, lifecycle=lifecycle, versioned=version, cataloged=False
        )
    )


def _made_guard(table: str) -> WriteHook:
    async def made_entity_guard(event: WriteEvent) -> None:
        """Hold the rules of the entity that a write to a shared table is for."""
        if not _on_postgres(event):
            return
        if event.entity is None or event.tenant_id is None:
            raise WriteError(f"{table} is written for one entity of one tenant")
        made = await applied_entity_of(
            event.connection, tenant_id=event.tenant_id, entity_id=event.entity.id
        )
        if made is None or made.table != table:
            raise WriteError(f"{event.entity.key} has no records in {table}")
        for hook in DocumentTable.from_made(made).hooks():
            await hook(event)

    return made_entity_guard


def _then(*hooks: WriteHook) -> WriteHook:
    async def one_after_the_other(event: WriteEvent) -> None:
        for hook in hooks:
            await hook(event)

    return one_after_the_other


def _register_shared_tables() -> None:
    """The rules of the tables that entities made in the app share.

    The copies come last: a rule that saw them would take a filled copy for a
    change of a submitted document.
    """
    for table in SHARED_TABLES:
        guard = _made_guard(table)
        spec = DocumentTable(table=table, entity=table, cataloged=False)
        _registered[table] = _place(spec, [guard], _then(_recheck([guard]), fill_copies))


_register_shared_tables()


def unregister_document_table(table: str) -> None:
    """Remove the kernel hooks of ``table`` (tests; a no-op when none)."""
    known = _registered.pop(table, None)
    if known is not None:
        for registration in (*known.first, known.final, *known.after):
            registration.remove()


async def _load_catalog(connection: Any) -> Callable[[], None]:
    """The catalog loader (:mod:`erp_core.kernel.catalog_hooks`): every entity table's rules.

    Reads ``meta.entity``; the returned ``apply`` registers what is new or
    changed, removes the rules of tables that left the catalog, and forgets
    the cached column types.
    """
    rows = await connection.fetch(
        "SELECT key, table_name, is_child, definition ? 'ledger' AS ledger,"
        " definition -> 'tree' AS tree FROM meta.entity ORDER BY key"
    )
    specs = [DocumentTable.from_catalog(row) for row in rows]

    def apply() -> None:
        current = {spec.table for spec in specs}
        for table, known in list(_registered.items()):
            if known.spec.cataloged and table not in current:
                unregister_document_table(table)
        for spec in specs:
            register_document_table(spec)
        _json_columns.clear()

    return apply


register_catalog_loader("document_rules", _load_catalog)


# ---------------------------------------------------------------------------
# Rows before and after the statement
# ---------------------------------------------------------------------------
def _on_postgres(event: WriteEvent) -> bool:
    """Whether the write goes to Postgres (the in-memory double runs no rules)."""
    return isinstance(store_for(event.connection), SqlStore)


def _guard_phase(event: WriteEvent) -> bool:
    """Whether a guard judges ``event``: before a write, unless only after knows the rows.

    A typed write shows its new rows before the statement. A raw update
    (:func:`~erp_core.data.raw_write`) shows only the old rows before it,
    so its guards judge the stored rows after it; a raising after hook
    undoes the statement all the same. Raw inserts, upserts and deletes
    show their rows to the before hooks.
    """
    raw_update = event.raw and event.op == "update"
    return event.when == ("after" if raw_update else "before")


def _written(event: WriteEvent, change: RowChange, now: datetime) -> dict[str, Any] | None:
    """The row as the statement stores it (``None`` for a deleted row).

    An update lays the evaluated assignments over the old row; an upsert's
    conflicting row takes the ``DO UPDATE SET`` (evaluated against the
    proposed row); an inserted row is the proposed row. A raw write and an
    after event carry the stored row already.
    """
    if change.new is None:
        return None
    if change.old is None or event.raw or event.when == "after":
        return change.new
    proposed = change.new if event.op == "upsert" else {}
    written = dict(change.old)
    for column, value in event.assignments.items():
        written[column] = (
            value.evaluate(column, change.old, proposed, now) if isinstance(value, Expr) else value
        )
    return written


def _pairs(event: WriteEvent) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """``(old, written)`` for every updated row of an update or upsert."""
    now = datetime.now(UTC)
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for change in event.changes:
        if change.old is None:
            continue
        written = _written(event, change, now)
        if written is not None:
            pairs.append((change.old, written))
    return pairs


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _numeric(value: Any) -> bool:
    return isinstance(value, Decimal | float | int) and not isinstance(value, bool)


def _comparable(stored: Any, value: Any) -> Any:
    """``value`` in the type Postgres stored ``stored`` in (a bound text, a naive time)."""
    converted = value
    try:
        if isinstance(stored, UUID) and not isinstance(value, UUID):
            converted = UUID(str(value))
        elif isinstance(stored, str) and isinstance(value, UUID):
            converted = str(value)
        elif isinstance(stored, datetime) and stored.tzinfo is not None:
            converted = _aware(value)
        elif isinstance(stored, date) and isinstance(value, str):
            converted = date.fromisoformat(value)
        elif isinstance(stored, list) and isinstance(value, tuple):
            # A tuple binds as an array, and an array is read back as a list.
            converted = list(value)
    except (ValueError, TypeError):
        return value
    return converted


def _aware(value: Any) -> Any:
    """``value`` as the aware moment a ``timestamptz`` stores, or ``value`` itself.

    asyncpg binds a naive :class:`~datetime.datetime` as the process's
    local time (``astimezone``), so a naive value means local time here
    too. A naive text is read in the server's time zone, which this process
    does not know: it stays as it is and counts as a change.
    """
    if isinstance(value, str):
        moment = datetime.fromisoformat(value)
        return moment if moment.tzinfo is not None else value
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.astimezone(UTC)
    return value


def _canonical_json(value: Any) -> Any:
    """A JSON value compared as ``jsonb`` compares it: ``true`` is no ``1``, ``1`` is ``1.0``."""
    if isinstance(value, bool) or value is None:
        return ("literal", value)
    if isinstance(value, int | float | Decimal):
        try:
            return ("number", Decimal(str(value)))
        except InvalidOperation:
            return ("number", str(value))
    if isinstance(value, Mapping):
        return ("object", {str(key): _canonical_json(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return ("array", [_canonical_json(item) for item in value])
    return ("text", value)


def _same(stored: Any, value: Any, *, json_column: bool) -> bool:
    """Whether writing ``value`` leaves ``stored`` unchanged (when in doubt: no)."""
    if stored is None or value is None:
        return stored is None and value is None
    if json_column:
        return bool(_canonical_json(_json(stored)) == _canonical_json(_json(value)))
    if _numeric(stored):
        try:
            return Decimal(str(stored)) == Decimal(str(value))
        except (InvalidOperation, ValueError):
            return False
    return bool(stored == _comparable(stored, value))


def _changed(
    old: Mapping[str, Any], written: Mapping[str, Any], json_columns: frozenset[str]
) -> set[str]:
    """The columns whose value the write changes."""
    return {
        column
        for column, value in written.items()
        if column in old
        and not _same(old[column], value, json_column=column in json_columns or column == "custom")
    }


def _custom(row: Mapping[str, Any]) -> dict[str, Any]:
    custom = _json(row.get("custom"))
    return dict(custom) if isinstance(custom, Mapping) else {}


def _custom_changed(
    old: Mapping[str, Any], written: Mapping[str, Any], allowed: Iterable[str]
) -> bool:
    skip = set(allowed)
    before = {key: value for key, value in _custom(old).items() if key not in skip}
    after = {key: value for key, value in _custom(written).items() if key not in skip}
    return bool(_canonical_json(before) != _canonical_json(after))


_json_columns: dict[str, frozenset[str]] = {}


async def _json_columns_of(event: WriteEvent) -> frozenset[str]:
    """The table's ``json``/``jsonb`` columns (cached per process)."""
    known = _json_columns.get(event.table)
    if known is None:
        rows = await event.connection.fetch(
            "SELECT attname FROM pg_catalog.pg_attribute WHERE attrelid = to_regclass($1)"
            " AND attnum > 0 AND NOT attisdropped"
            " AND atttypid IN ('json'::regtype, 'jsonb'::regtype)",
            event.table,
        )
        known = frozenset(str(row["attname"]) for row in rows)
        _json_columns[event.table] = known
    return known


def _docstatus(row: Mapping[str, Any]) -> int:
    return int(row.get("docstatus") or 0)


# ---------------------------------------------------------------------------
# Catalog reads at write time
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Fields:
    """Field names by storage: stored columns and ``custom`` keys."""

    columns: frozenset[str] = frozenset()
    custom: frozenset[str] = frozenset()


async def _flagged_fields(event: WriteEvent, spec: DocumentTable) -> tuple[_Fields, _Fields]:
    """The active ``allow_on_submit`` and ``personal_data`` fields of an entity."""
    if spec.made is not None:
        return _made_flagged(spec.made, "allow_on_submit"), _made_flagged(
            spec.made, "personal_data"
        )
    rows = await event.connection.fetch(
        "SELECT fieldname, storage, allow_on_submit, personal_data FROM meta.field"
        " WHERE entity_key = $1 AND is_active AND (allow_on_submit OR personal_data)",
        spec.entity,
    )

    def fields(flag: str) -> _Fields:
        flagged = [row for row in rows if row[flag]]
        return _Fields(
            columns=frozenset(
                str(row["fieldname"]) for row in flagged if row["storage"] == "column"
            ),
            custom=frozenset(
                str(row["fieldname"]) for row in flagged if row["storage"] == "custom"
            ),
        )

    return fields("allow_on_submit"), fields("personal_data")


def _made_flagged(entity: CustomEntity, flag: str) -> _Fields:
    return _Fields(
        custom=frozenset(str(field["name"]) for field in entity.fields if field.get(flag))
    )


async def _anonymizing(event: WriteEvent, entity: str) -> bool:
    """Whether the anonymization service is rewriting ``entity`` in this transaction."""
    setting = await event.connection.fetchval(
        "SELECT nullif(current_setting($1, true), '')", ANONYMIZE_SETTING
    )
    return bool(setting == entity)


async def _beyond_deleted_fields[T](
    event: WriteEvent, entity: str, writes: Sequence[T], rows: Callable[[T], tuple[Any, Any]]
) -> list[T]:
    """The ``writes`` that do more than remove values of deleted custom fields.

    No field shows such a value, so removing it changes no document. Without
    this, one cancelled document would keep a field's name taken for good.
    """
    json_columns = await _json_columns_of(event)
    deleted: frozenset[str] | None = None
    beyond: list[T] = []
    for write in writes:
        old, new = rows(write)
        if old is not None and new is not None:
            removed = _removed(old, new)
            if removed and deleted is None:
                deleted = await _deleted_fields(event, entity)
            if (
                removed
                and removed <= (deleted or frozenset())
                and _only_changes(old, new, json_columns, columns=BOOKKEEPING, custom=removed)
            ):
                continue
        beyond.append(write)
    return beyond


def _removed(old: Mapping[str, Any], new: Mapping[str, Any]) -> frozenset[str]:
    """The ``custom`` keys a write takes away."""
    return frozenset(_custom(old).keys() - _custom(new).keys())


async def _ownerless(
    event: WriteEvent, entity: str, pairs: Iterable[tuple[Mapping[str, Any], Mapping[str, Any]]]
) -> frozenset[str]:
    """Of the ``custom`` keys an anonymization takes away, those no field has.

    They are values of deleted fields. Nobody can tell whether they were
    personal, so the anonymization removes them all.
    """
    from erp_core.metadata.custom_fields import live_custom_fields

    removed = frozenset().union(*(_removed(old, new) for old, new in pairs))
    if not removed or event.tenant_id is None:
        return frozenset()
    live = await live_custom_fields(event.connection, tenant_id=event.tenant_id, entity_key=entity)
    return removed - live.keys()


async def _deleted_fields(event: WriteEvent, entity: str) -> frozenset[str]:
    if event.tenant_id is None:
        return frozenset()
    rows = await event.connection.fetch(
        "SELECT name FROM meta.deleted_custom_field WHERE tenant_id = $1 AND target = $2",
        event.tenant_id,
        entity,
    )
    return frozenset(str(row["name"]) for row in rows)


async def _personal_fields(
    event: WriteEvent, spec: DocumentTable, *, tenant_custom: bool
) -> _Fields:
    """``personal_data`` fields, plus the tenant's personal custom fields if asked."""
    _, fields = await _flagged_fields(event, spec)
    if not tenant_custom or event.tenant_id is None:
        return fields
    rows = await event.connection.fetch(
        "SELECT payload->>'name' AS name FROM meta.customization"
        " WHERE tenant_id = $1 AND target = $2 AND kind = 'custom_field'"
        " AND (payload->>'personal_data') = 'true'",
        event.tenant_id,
        spec.entity,
    )
    names = frozenset(str(row["name"]) for row in rows if row["name"] is not None)
    return _Fields(columns=fields.columns, custom=fields.custom | names)


def _only_changes(
    old: Mapping[str, Any],
    written: Mapping[str, Any],
    json_columns: frozenset[str],
    *,
    columns: Iterable[str],
    custom: Iterable[str] | None,
) -> bool:
    """Whether the write changes nothing but ``columns`` and (if given) ``custom`` keys.

    ``custom=None`` freezes the whole ``custom`` document.
    """
    allowed = set(columns) | {"custom"}
    if _changed(old, written, json_columns) - allowed:
        return False
    return not _custom_changed(old, written, custom or ())


# ---------------------------------------------------------------------------
# Documents: lifecycle immutability
# ---------------------------------------------------------------------------
def _lifecycle_guard(spec: DocumentTable) -> WriteHook:
    async def lifecycle_guard(event: WriteEvent) -> None:
        """Submitted and cancelled documents cannot change; only drafts are deleted."""
        if not _guard_phase(event) or not _on_postgres(event):
            return
        if event.op == "delete":
            for change in event.changes:
                if change.old is not None and _docstatus(change.old) != _DRAFT:
                    raise _refuse(
                        spec, f"Cannot delete {spec.table} document: only drafts can be deleted"
                    )
            return
        if event.op == "insert" or not spec.cataloged:
            return  # outside the catalog the trigger only guarded deletes
        await _check_lifecycle(event, spec, _pairs(event))

    return lifecycle_guard


async def _check_lifecycle(
    event: WriteEvent, spec: DocumentTable, pairs: Sequence[tuple[dict[str, Any], dict[str, Any]]]
) -> None:
    table = spec.table
    frozen = [(old, new) for old, new in pairs if _docstatus(old) != _DRAFT]
    for old, new in pairs:
        if _docstatus(old) == _DRAFT and _docstatus(new) not in (_DRAFT, _SUBMITTED):
            raise _refuse(
                spec,
                f"Invalid {table} lifecycle transition: draft to docstatus {_docstatus(new)}",
            )
    if not frozen:
        return
    json_columns = await _json_columns_of(event)
    if any(_docstatus(old) == _docstatus(new) for old, new in frozen) and await _anonymizing(
        event, spec.entity
    ):
        personal = await _personal_fields(event, spec, tenant_custom=True)
        ownerless = await _ownerless(event, spec.entity, frozen)
        frozen = [
            (old, new)
            for old, new in frozen
            if _docstatus(old) != _docstatus(new)
            or not _only_changes(
                old,
                new,
                json_columns,
                columns=BOOKKEEPING | personal.columns,
                custom=personal.custom | (_removed(old, new) & ownerless),
            )
        ]
        if not frozen:
            return
    frozen = await _beyond_deleted_fields(event, spec.entity, frozen, lambda pair: pair)
    if not frozen:
        return
    editable, _ = await _flagged_fields(event, spec)
    for old, new in frozen:
        _check_frozen(spec, old, new, json_columns, editable)


def _check_frozen(
    spec: DocumentTable,
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    json_columns: frozenset[str],
    editable: _Fields,
) -> None:
    """One submitted or cancelled row: the transitions and columns the trigger allowed."""
    table, before, after = spec.table, _docstatus(old), _docstatus(new)
    if before == _SUBMITTED:
        if after not in (_SUBMITTED, _CANCELLED):
            raise _refuse(
                spec, f"Invalid {table} lifecycle transition: submitted to docstatus {after}"
            )
        if after == _CANCELLED:
            if not _only_changes(
                old,
                new,
                json_columns,
                columns=BOOKKEEPING | {"docstatus", "workflow_state"},
                custom=None,
            ):
                raise _refuse(
                    spec,
                    f"Cannot change {table} document on cancel: only lifecycle state may change",
                )
            return
        if not _only_changes(
            old,
            new,
            json_columns,
            columns=BOOKKEEPING | editable.columns | {"workflow_state"},
            custom=editable.custom,
        ):
            raise _refuse(spec, f"Cannot change {table} document: it is submitted and immutable")
        return
    if after != _CANCELLED:
        raise _refuse(spec, f"Invalid {table} lifecycle transition: cancelled to docstatus {after}")
    if not _only_changes(
        old,
        new,
        json_columns,
        columns=BOOKKEEPING | {"deleted_at", "workflow_state"},
        custom=None,
    ):
        raise _refuse(spec, f"Cannot change {table} document: it is cancelled and read-only")


# ---------------------------------------------------------------------------
# Documents: an approval workflow owns the lifecycle state
# ---------------------------------------------------------------------------
def _workflow_guard(spec: DocumentTable) -> WriteHook:
    async def workflow_guard(event: WriteEvent) -> None:
        """``docstatus`` and ``workflow_state`` move only through the workflow."""
        if event.op == "delete" or not _guard_phase(event) or not _on_postgres(event):
            return
        now = datetime.now(UTC)
        rows = [(change.old, _written(event, change, now)) for change in event.changes]
        await check_workflow_moves(
            event, spec.entity, [(old, new) for old, new in rows if new is not None]
        )

    return workflow_guard


# ---------------------------------------------------------------------------
# Child rows: the parent must be a draft
# ---------------------------------------------------------------------------
def _child_guard(spec: DocumentTable) -> WriteHook:
    async def child_guard(event: WriteEvent) -> None:
        """Child rows change only under a draft parent of the same tenant."""
        if not _guard_phase(event) or not _on_postgres(event):
            return
        await _check_children(event, spec)

    return child_guard


@dataclass(frozen=True, slots=True)
class _ChildWrite:
    """One child row the write touches, and the parent it needs to be a draft."""

    parent_id: Any
    parent_field: Any
    old: dict[str, Any] | None
    new: dict[str, Any] | None


def _child_writes(event: WriteEvent) -> list[_ChildWrite]:
    """The parents each row needs: the new one, and for an update also the old one."""
    now = datetime.now(UTC)
    writes: list[_ChildWrite] = []
    for change in event.changes:
        new = _written(event, change, now)
        if new is not None:
            writes.append(
                _ChildWrite(new.get("parent_id"), new.get("parent_field"), change.old, new)
            )
        if change.old is not None and (
            new is None
            or str(change.old.get("parent_id")) != str(new.get("parent_id"))
            or change.old.get("parent_field") != new.get("parent_field")
        ):
            writes.append(
                _ChildWrite(
                    change.old.get("parent_id"), change.old.get("parent_field"), change.old, new
                )
            )
    return writes


async def parent_tables(
    connection: Any, child: str, fields: Sequence[str], *, tenant_id: UUID
) -> dict[str, str]:
    """The parent entity table per ``parent_field``: the ``table`` field targeting the child."""
    if is_custom(child):
        parents = await parents_of(connection, tenant_id=tenant_id, child=child)
        return {field: parent.table for (_, field), parent in parents.items() if field in fields}
    rows = await connection.fetch(
        "SELECT DISTINCT ON (fld->>'name') fld->>'name' AS field, e.table_name"
        " FROM meta.entity e,"
        " jsonb_array_elements(coalesce(e.definition->'fields', '[]'::jsonb)) AS fld"
        " WHERE coalesce(e.is_child, false) IS NOT TRUE AND fld->>'type' = 'table'"
        " AND fld->>'target' = $1 AND fld->>'name' = ANY($2::text[])"
        " ORDER BY fld->>'name', e.key",
        child,
        list(fields),
    )
    return {str(row["field"]): str(row["table_name"]) for row in rows}


def _quoted(table: str) -> str:
    schema, _, relation = table.partition(".")
    return f'"{schema}"."{relation}"'


async def _check_children(event: WriteEvent, spec: DocumentTable) -> None:
    writes = _child_writes(event)
    if not writes:
        return
    fields = sorted({str(write.parent_field) for write in writes if write.parent_field is not None})
    if event.tenant_id is None:
        raise WriteError(f"{spec.table} is written for one tenant")
    parents = await parent_tables(event.connection, spec.entity, fields, tenant_id=event.tenant_id)
    # Unmapped parent fields stay permissive (a module mid-install), as the trigger.
    writes = [write for write in writes if str(write.parent_field) in parents]
    statuses = await _parent_statuses(event, spec, writes, parents)
    blocked: list[_ChildWrite] = []
    for write in writes:
        table = parents[str(write.parent_field)]
        status = statuses.get((table, _uuid(write.parent_id)))
        if status is None:
            raise _refuse(
                spec, f"Child row in {spec.table} has no parent {table} row {write.parent_id}"
            )
        if status != _DRAFT:
            blocked.append(write)
    if blocked and event.op != "delete" and await _anonymizing(event, spec.entity):
        blocked = await _beyond_personal_data(event, spec, blocked)
    if blocked and event.op == "update":
        blocked = await _beyond_deleted_fields(
            event, spec.entity, blocked, lambda write: (write.old, write.new)
        )
    if not blocked:
        return
    if blocked[0].new is None:
        raise _refuse(
            spec, f"Cannot delete {spec.table} child row: the parent document is not a draft"
        )
    raise _refuse(spec, f"Cannot write {spec.table} child row: the parent document is not a draft")


async def _parent_statuses(
    event: WriteEvent,
    spec: DocumentTable,
    writes: Sequence[_ChildWrite],
    parents: Mapping[str, str],
) -> dict[tuple[str, UUID | None], int]:
    """``docstatus`` of every parent row the writes need, locked ``FOR SHARE``.

    One query per parent table (one in practice), in id order. The lock
    makes a concurrent submit wait for this write, and this write wait for
    a submit in flight (and then see the submitted parent).
    """
    scope: list[Any] = []
    owned = "TRUE"
    if spec.made is not None:
        # The record of another entity is no parent, though it is in the same table.
        owners = await parents_of(
            event.connection, tenant_id=spec.made.tenant_id, child=spec.entity
        )
        scope.append(sorted({owner.id for owner in owners.values()}))
        owned = "entity_id = ANY($3::uuid[])"
    statuses: dict[tuple[str, UUID | None], int] = {}
    for table in sorted(set(parents.values())):
        ids = sorted(
            {
                UUID(str(write.parent_id))
                for write in writes
                if parents[str(write.parent_field)] == table and write.parent_id is not None
            }
        )
        if not ids:
            continue
        rows = await event.connection.fetch(
            f"SELECT id, docstatus FROM {_quoted(table)}"  # noqa: S608 table from the catalog, quoted
            f" WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND {owned} ORDER BY id FOR SHARE",
            event.tenant_id,
            ids,
            *scope,
        )
        statuses.update({(table, UUID(str(row["id"]))): int(row["docstatus"]) for row in rows})
    return statuses


async def _beyond_personal_data(
    event: WriteEvent, spec: DocumentTable, blocked: Sequence[_ChildWrite]
) -> list[_ChildWrite]:
    """The blocked child updates that change more than personal data (anonymization)."""
    json_columns = await _json_columns_of(event)
    personal = await _personal_fields(event, spec, tenant_custom=False)
    updates = [(w.old, w.new) for w in blocked if w.old is not None and w.new is not None]
    ownerless = await _ownerless(event, spec.entity, updates)
    return [
        write
        for write in blocked
        if write.old is None
        or write.new is None
        or not _only_changes(
            write.old,
            write.new,
            json_columns,
            columns=BOOKKEEPING | personal.columns,
            custom=personal.custom | (_removed(write.old, write.new) & ownerless),
        )
    ]


# ---------------------------------------------------------------------------
# Ledger entries: append-only
# ---------------------------------------------------------------------------
def _ledger_guard(spec: DocumentTable) -> WriteHook:
    async def ledger_guard(event: WriteEvent) -> None:
        """Ledger entries are inserted, never updated or deleted."""
        if event.when != "before" or not _on_postgres(event):
            return
        if event.op == "delete":
            raise _refuse(
                spec,
                f"Cannot delete from {spec.table} ledger entries: ledger tables are append-only",  # noqa: S608 a message, not SQL
            )
        updates = event.op == "update" or (
            event.op == "upsert"
            and (event.raw or bool(event.assignments))
            and any(change.old is not None for change in event.changes)
        )
        if updates:
            raise _refuse(
                spec, f"Cannot update {spec.table} ledger entries: ledger tables are append-only"
            )

    return ledger_guard


# ---------------------------------------------------------------------------
# Versions: every content change moves the version
# ---------------------------------------------------------------------------
def _version_bump(spec: DocumentTable) -> WriteHook:
    async def version_bump(event: WriteEvent) -> None:
        """Bump ``version`` (and stamp ``modified_at``) when content moved without a bump."""
        if event.op not in ("update", "upsert") or not _on_postgres(event):
            return
        if event.raw:
            if event.when == "after":
                await _bump_raw(event, spec)
            return
        if event.when != "before" or "version" in event.assigned:
            return
        if not set(event.assignments) - BOOKKEEPING:
            return  # bookkeeping only, or an upsert without DO UPDATE
        json_columns = await _json_columns_of(event)
        if any(_changed(old, new, json_columns) - BOOKKEEPING for old, new in _pairs(event)):
            event.assignments["version"] = Increment(1)
            if "modified_at" not in event.assigned:
                event.assignments["modified_at"] = NOW

    return version_bump


async def _bump_raw(event: WriteEvent, spec: DocumentTable) -> None:
    """A raw update or upsert ran already: bump the rows it changed but did not bump.

    The follow-up write goes through the layer, so the other hooks see a
    bookkeeping-only change.
    """
    json_columns = await _json_columns_of(event)
    ids = [
        new["id"]
        for old, new in _pairs(event)
        if new.get("version") == old.get("version")
        and _changed(old, new, json_columns) - BOOKKEEPING
    ]
    if ids:
        table = Table(spec.table, columns=("version", "modified_at"), register=False)
        await update_where(
            event.connection, table, {"version": Increment(1), "modified_at": NOW}, {"id": In(ids)}
        )


# ---------------------------------------------------------------------------
# Trees: no cycles, live same-tenant parents, bounded depth
# ---------------------------------------------------------------------------
def _tree_guard(spec: DocumentTable, rule: TreeRule) -> WriteHook:
    async def tree_guard(event: WriteEvent) -> None:
        """A new or moved parent keeps the tree a tree."""
        if event.op == "delete" or not _guard_phase(event) or not _on_postgres(event):
            return
        await _check_tree(event, spec, rule)

    return tree_guard


def _uuid(value: Any) -> UUID | None:
    return None if value is None else UUID(str(value))


def _tree_moves(
    event: WriteEvent, spec: DocumentTable, rule: TreeRule
) -> tuple[dict[UUID, UUID | None], list[UUID]]:
    """Every batch row's parent after the write, and the rows whose parent is new."""
    now = datetime.now(UTC)
    parents: dict[UUID, UUID | None] = {}
    moved: list[UUID] = []
    for change in event.changes:
        new = _written(event, change, now)
        if new is None:
            continue
        # A row inserted without an id has no children yet: any id stands in.
        row_id = _uuid(new.get("id")) or uuid4()
        parent = _parent_in(spec, rule, new)
        parents[row_id] = parent
        if parent is None or (
            change.old is not None and _parent_in(spec, rule, change.old) == parent
        ):
            continue
        if parent == row_id:
            raise _loop(spec, rule, " to itself")
        moved.append(row_id)
    return parents, moved


def _parent_in(spec: DocumentTable, rule: TreeRule, row: Mapping[str, Any]) -> UUID | None:
    """The parent that a stored row names."""
    values = row if spec.made is None else _custom(row)
    return _uuid(values.get(rule.parent))


async def _check_tree(event: WriteEvent, spec: DocumentTable, rule: TreeRule) -> None:
    parents, moved = _tree_moves(event, spec, rule)
    if not moved:
        return
    made = spec.made
    table = _quoted(spec.table) if made is None else f"({record_source(made).select})"
    # Serialize this tenant's tree writes: a concurrent re-parenting that
    # would close a cycle with this one waits and then sees it.
    await event.connection.execute(
        "SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE", event.tenant_id
    )
    wanted = sorted({parents[row_id] for row_id in moved}, key=str)
    rows = await event.connection.fetch(
        f"SELECT t.id FROM {table} t WHERE t.tenant_id = $1 AND t.id = ANY($2::uuid[])"  # noqa: S608 table from the catalog, quoted
        " AND t.deleted_at IS NULL",
        event.tenant_id,
        wanted,
    )
    live = {UUID(str(row["id"])) for row in rows} | set(parents)
    if any(parents[row_id] not in live for row_id in moved):
        raise _refuse(
            spec, f"Cannot set {spec.table} parent: the parent does not exist in this tenant"
        )
    batch = list(parents)
    shapes = await event.connection.fetch(
        _tree_walk(table, f'"{rule.parent}"'),
        event.tenant_id,
        batch,
        [parents[row_id] for row_id in batch],
        moved,
        rule.max_depth,
    )
    for shape in shapes:
        if shape["cycle"]:
            raise _loop(spec, rule, ": it would create a cycle")
        depth = int(shape["ancestors"] or 0) + 1
        if depth + int(shape["height"] or 1) - 1 > rule.max_depth:
            raise TreeRuleError(
                spec,
                rule,
                f": the tree is at most {rule.max_depth} levels deep",
                f"the tree is at most {rule.max_depth} levels deep",
                code="tree_too_deep",
                levels=rule.max_depth,
            )


def _loop(spec: DocumentTable, rule: TreeRule, reason: str) -> TreeRuleError:
    detail = "a record cannot be below itself"
    return TreeRuleError(spec, rule, reason, detail, code="tree_loop")


def _tree_walk(table: str, parent: str) -> str:
    """The tree walk of one batch: cycles, ancestor depth and subtree height.

    The batch's parents ($2 ids, $3 parents) override the stored ones.
    ``up`` climbs from each moved row ($4) to its root (a cycle returns to
    the row) and stops at a soft-deleted ancestor, which does not count
    towards the depth (as the trigger did); ``down`` measures the subtree
    below it. Both stop past
    ``max_depth`` ($5) and on a revisited node, so a corrupted tree
    cannot loop. ``table`` is the quoted table, or a query in brackets for an
    entity made in the app; ``parent`` is a quoted identifier from the catalog.
    Every reference is scoped by ``tenant_id = $1``.
    """
    return (
        "WITH RECURSIVE batch(id, parent) AS ("  # noqa: S608 quoted catalog identifiers
        " SELECT * FROM unnest($2::uuid[], $3::uuid[])"
        "), up(start, node, depth, path) AS ("
        " SELECT b.id, b.parent, 1, ARRAY[b.id] FROM batch b WHERE b.id = ANY($4::uuid[])"
        " UNION ALL"
        f" SELECT u.start, CASE WHEN o.id IS NOT NULL THEN o.parent ELSE t.{parent} END,"
        " u.depth + 1, u.path || u.node"
        " FROM up u LEFT JOIN batch o ON o.id = u.node"
        f" LEFT JOIN {table} t ON o.id IS NULL AND t.tenant_id = $1 AND t.id = u.node"
        " AND t.deleted_at IS NULL"
        " WHERE u.node IS NOT NULL AND u.depth <= $5 AND NOT (u.node = ANY(u.path))"
        "), down(start, node, depth, path) AS ("
        " SELECT m.id, m.id, 1, ARRAY[m.id] FROM unnest($4::uuid[]) AS m(id)"
        " UNION ALL"
        " SELECT d.start, c.id, d.depth + 1, d.path || c.id"
        " FROM down d JOIN ("
        f"  SELECT s.id, s.{parent} AS parent FROM {table} s"
        "  WHERE s.tenant_id = $1 AND s.deleted_at IS NULL AND NOT (s.id = ANY($2::uuid[]))"
        "  UNION ALL SELECT b.id, b.parent FROM batch b"
        " ) c ON c.parent = d.node"
        " WHERE d.depth <= $5 AND NOT (c.id = ANY(d.path))"
        ")"
        " SELECT m.id AS start,"
        " (SELECT bool_or(u.node = u.start) FROM up u WHERE u.start = m.id) AS cycle,"
        " (SELECT max(u.depth) FROM up u LEFT JOIN batch o ON o.id = u.node"
        f" LEFT JOIN {table} a ON o.id IS NULL AND a.tenant_id = $1 AND a.id = u.node"
        " AND a.deleted_at IS NULL"
        " WHERE u.start = m.id AND (o.id IS NOT NULL OR a.id IS NOT NULL)) AS ancestors,"
        " (SELECT max(d.depth) FROM down d WHERE d.start = m.id) AS height"
        " FROM unnest($4::uuid[]) AS m(id)"
    )
