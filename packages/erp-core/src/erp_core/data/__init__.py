"""Tenant-scoped data access: the one way kernel and module code reach tenant rows.

Tenant isolation is enforced here, in the engine, not by Postgres row-level
security (issue #343, ``ARCHITECTURE.md`` §6.4):

- :class:`EntityStore` / :class:`TableStore` scope every query they build by
  ``tenant_id`` (metadata entities and plain module tables);
- :class:`TenantConnection` (``tx.connection``) is the raw-SQL helper: it
  carries the tenant, and with the guard on it refuses any statement that is
  not provably confined to it (:func:`check_tenant_scope`);
- :func:`analyze` is the static proof both the runtime guard and the CI
  guard (``tools/ci/check_tenant_sql.py``) use.
"""

from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from erp_core.store import EntityStore, TableStore

__all__ = [
    "GLOBAL_TABLES",
    "GUARD_ENV",
    "MEMBER_TABLES",
    "NULLABLE_TENANT_TABLES",
    "EntityStore",
    "ScopeAnalysis",
    "TableStore",
    "TenantConnection",
    "TenantScopeError",
    "analyze",
    "check_tenant_scope",
    "guard_mode",
    "is_tenant_table",
    "register_tenant_function",
]


def __getattr__(name: str) -> object:
    # The stores import the engine transaction, which imports this package:
    # resolve them lazily to keep the import graph acyclic.
    if name in {"EntityStore", "TableStore"}:
        from erp_core import store

        return getattr(store, name)
    raise AttributeError(name)
