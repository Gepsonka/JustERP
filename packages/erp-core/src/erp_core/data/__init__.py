"""Tenant-scoped data access: the one way kernel and module code reach tenant rows.

Tenant isolation is enforced here, in the engine, not by Postgres row-level
security (issue #343, ``ARCHITECTURE.md`` §6.4):

- :class:`EntityStore` / :class:`TableStore` scope every query they build by
  ``tenant_id`` (metadata entities and plain module tables);
- :class:`TenantConnection` (``tx.connection``) is the raw-SQL helper: it
  carries the tenant, and with the guard on it refuses any statement that is
  not provably confined to it (:func:`check_tenant_scope`);
- :mod:`erp_core.data.writes` is the single write path (issue #356): every
  INSERT, UPDATE and DELETE is built there from a declared :class:`Table`
  and fires the table's before/after write hooks
  (:mod:`erp_core.data.write_hooks`);
- :mod:`erp_core.data.components` declares which component (engine,
  worker, platform, CLI) may reach which tables, and the connection and the
  write path enforce it (issue #362);
- :func:`analyze` is the static proof both the runtime guard and the CI
  guard (``tools/ci/check_tenant_sql.py``) use.
"""

from typing import TYPE_CHECKING

from erp_core.data.components import (
    Component,
    ComponentAccessError,
    acting_as,
    current_component,
)
from erp_core.data.connection import (
    GUARD_ENV,
    TenantConnection,
    TenantScopeError,
    check_tenant_scope,
    guard_mode,
)
from erp_core.data.tenant_sql import (
    GLOBAL_TABLES,
    MEMBER_TABLES,
    NULLABLE_TENANT_TABLES,
    ScopeAnalysis,
    analyze,
    is_tenant_table,
    register_tenant_function,
)
from erp_core.data.write_hooks import (
    HookRegistration,
    RowChange,
    WriteEvent,
    WriteHook,
    WriteHookRegistry,
    after_write,
    before_write,
    write_hooks,
)
from erp_core.data.writes import (
    NOW,
    AddExcluded,
    Append,
    Cast,
    Coalesce,
    Column,
    Excluded,
    Expr,
    In,
    Increment,
    InRows,
    JsonbMerge,
    JsonbWithout,
    Like,
    Lt,
    Ne,
    NotIn,
    NowMinus,
    NowPlus,
    Predicate,
    RowStore,
    Table,
    WriteError,
    delete,
    delete_where,
    insert,
    insert_many,
    raw_write,
    update,
    update_where,
    upsert,
    upsert_many,
)

if TYPE_CHECKING:
    from erp_core.store import EntityStore, TableStore

__all__ = [
    "GLOBAL_TABLES",
    "GUARD_ENV",
    "MEMBER_TABLES",
    "NOW",
    "NULLABLE_TENANT_TABLES",
    "AddExcluded",
    "Append",
    "Cast",
    "Coalesce",
    "Column",
    "Component",
    "ComponentAccessError",
    "EntityStore",
    "Excluded",
    "Expr",
    "HookRegistration",
    "In",
    "InRows",
    "Increment",
    "JsonbMerge",
    "JsonbWithout",
    "Like",
    "Lt",
    "Ne",
    "NotIn",
    "NowMinus",
    "NowPlus",
    "Predicate",
    "RowChange",
    "RowStore",
    "ScopeAnalysis",
    "Table",
    "TableStore",
    "TenantConnection",
    "TenantScopeError",
    "WriteError",
    "WriteEvent",
    "WriteHook",
    "WriteHookRegistry",
    "acting_as",
    "after_write",
    "analyze",
    "before_write",
    "check_tenant_scope",
    "current_component",
    "delete",
    "delete_where",
    "guard_mode",
    "insert",
    "insert_many",
    "is_tenant_table",
    "raw_write",
    "register_tenant_function",
    "update",
    "update_where",
    "upsert",
    "upsert_many",
    "write_hooks",
]


def __getattr__(name: str) -> object:
    # The stores import the engine transaction, which imports this package:
    # resolve them lazily to keep the import graph acyclic.
    if name in {"EntityStore", "TableStore"}:
        from erp_core import store

        return getattr(store, name)
    raise AttributeError(name)
