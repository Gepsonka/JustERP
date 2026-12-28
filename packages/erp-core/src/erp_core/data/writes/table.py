"""The :class:`Table` declaration: the only source of identifiers for a write.

Tables are registered process-wide by name: declaring a name again with a
different definition raises :class:`WriteError`, so two parts of the code
cannot disagree about what a table looks like. An identical re-declaration
is fine. Tables built at runtime from metadata (an entity table whose
columns follow customizations) pass ``register=False``.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal
from uuid import UUID

from erp_core.data.tenant_sql import ENTITY_COLUMNS, is_tenant_table
from erp_core.data.writes.expressions import WriteError, identifier

__all__ = ["TENANT_TABLE", "ColumnDefault", "SharedEntity", "Table"]

#: ``core.tenant`` is a tenant table keyed by its own ``id``: the platform
#: and the CLI write it before any tenant exists, so it has no tenant column
#: (updates name the tenant through the key, ``WHERE id = $n``, which the
#: tenant guard checks like any tenant column).
TENANT_TABLE: Final = "core.tenant"


class _Unset(enum.Enum):
    UNSET = enum.auto()


#: A column default for the in-memory double: a value, an expression such as
#: ``NOW``, or a zero-argument callable (``uuid4``).
type ColumnDefault = Any | Callable[[], Any]

_registry: dict[str, tuple[Any, ...]] = {}


@dataclass(frozen=True, slots=True)
class SharedEntity:
    """The entity whose rows a write to a shared table is about (ADR 0016)."""

    id: UUID
    key: str
    #: The definition that the values were checked against: the write is refused
    #: when another one is in use by then. ``None`` when whoever writes read the
    #: definition under the entity's lock.
    revision: UUID | None = None


class Table:
    """A table the write layer may write: the only source of identifiers.

    Args:
        name: ``schema.table``.
        columns: The writable columns (the key and tenant columns are implied).
        key: Identifies a row: pairs old and new rows for hooks, addresses
            :func:`~erp_core.data.update` / :func:`~erp_core.data.delete`.
        tenant_column: ``"tenant_id"`` for tenant tables, ``None`` for global
            ones; it defaults from :func:`erp_core.data.is_tenant_table`. A
            tenant table cannot drop it, except ``core.tenant``
            (:data:`TENANT_TABLE`).
        unique: Unique constraints besides the key, as column tuples, for the
            in-memory double (list the tenant column when the constraint
            includes it). Postgres enforces its own constraints and ignores
            this.
        defaults: Column defaults for the in-memory double (a value,
            :data:`~erp_core.data.NOW`, or a zero-argument callable). Postgres
            applies its own defaults and ignores this.
        entity: Whose rows of a shared table (``core.record``) this stands for.
            Every statement is then confined to them, like to the tenant.
        register: ``False`` keeps the table out of the process-wide registry
            (tables built at runtime from metadata).
    """

    __slots__ = (
        "columns",
        "defaults",
        "entity",
        "key",
        "name",
        "qualified",
        "tenant_column",
        "unique",
    )

    def __init__(
        self,
        name: str,
        *,
        columns: Iterable[str],
        key: Sequence[str] = ("id",),
        tenant_column: str | Literal[_Unset.UNSET] | None = _Unset.UNSET,
        unique: Iterable[Sequence[str]] = (),
        defaults: Mapping[str, ColumnDefault] | None = None,
        entity: SharedEntity | None = None,
        register: bool = True,
    ) -> None:
        schema, dot, relation = name.partition(".")
        if not dot:
            raise WriteError(f"a table is named 'schema.table', got {name!r}")
        identifier("schema", schema)
        identifier("table", relation)
        tenant_table = is_tenant_table(name.lower()) and name.lower() != TENANT_TABLE
        if tenant_column is _Unset.UNSET:
            tenant_column = "tenant_id" if tenant_table else None
        if tenant_column is None and tenant_table:
            raise WriteError(f"{name} is a tenant table: it needs its tenant column")
        if tenant_column is not None:
            identifier("tenant column", tenant_column)
        if not key:
            raise WriteError(f"table {name} needs a key")
        if (name.lower() in ENTITY_COLUMNS) != (entity is not None):
            raise WriteError(
                f"{name} is shared by many entities: say which one"
                if entity is None
                else f"{name} is not shared by many entities"
            )
        if entity is not None and register:
            raise WriteError(f"the entities that share {name} are not registered")
        self.entity: SharedEntity | None = entity
        self.name: str = name
        self.qualified: str = f'"{schema}"."{relation}"'
        self.key: tuple[str, ...] = tuple(identifier("key column", column) for column in key)
        self.tenant_column: str | None = tenant_column
        declared = {identifier("column", column) for column in columns}
        self.columns: frozenset[str] = frozenset(declared | set(self.key) | set(self.fixed))
        self.unique: tuple[tuple[str, ...], ...] = tuple(
            tuple(self._known(column) for column in constraint) for constraint in unique
        )
        self.defaults: dict[str, ColumnDefault] = {
            self._writable(column): value for column, value in (defaults or {}).items()
        }
        if register:
            self._register()

    @property
    def fixed(self) -> dict[str, UUID]:
        """What every row of this table has: its entity, in a shared table."""
        return {} if self.entity is None else {ENTITY_COLUMNS[self.name]: self.entity.id}

    def _known(self, name: str) -> str:
        if name != self.tenant_column:
            self.column(name)
        return name

    def _writable(self, name: str) -> str:
        if name == self.tenant_column:
            raise WriteError(f"{self.name}.{name} is set by the write layer: no default")
        self.column(name)
        return name

    def _definition(self) -> tuple[Any, ...]:
        return (
            self.columns,
            self.key,
            self.tenant_column,
            frozenset(self.unique),
            tuple(sorted(self.defaults.items(), key=lambda item: item[0])),
        )

    def _register(self) -> None:
        definition = self._definition()
        known = _registry.setdefault(self.name, definition)
        if known != definition:
            raise WriteError(
                f"{self.name} is already declared with another definition;"
                " declare each table once (erp_core.tables or the module's tables)"
            )

    def __repr__(self) -> str:
        return f"Table({self.name!r})"

    def column(self, name: str) -> str:
        """``name`` quoted, if it is a declared column (or the tenant column)."""
        if name not in self.columns and name != self.tenant_column:
            raise WriteError(f"{self.name} has no writable column {name!r}")
        return f'"{name}"'
