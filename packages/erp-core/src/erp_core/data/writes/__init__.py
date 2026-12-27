"""The single write path: every INSERT, UPDATE and DELETE goes through here (issue #356).

Kernel, API, worker, platform, CLI and module code never write SQL for a
write. They describe the table once (:class:`Table`: name, writable
columns, key, tenant column) and call one of:

- :func:`insert` / :func:`insert_many` — ``INSERT ... RETURNING *``, one
  multi-row statement per batch;
- :func:`update` (one row by key) / :func:`update_where` (every row a
  predicate matches) — ``UPDATE ... RETURNING *``;
- :func:`delete` / :func:`delete_where` — ``DELETE ... RETURNING *``;
- :func:`upsert` / :func:`upsert_many` — ``INSERT ... ON CONFLICT``;
- :func:`raw_write` — the one escape hatch for statements the API cannot
  express (``INSERT ... SELECT``, a queue claim, a retention purge). Every
  use is allow-listed with a reason (``tools/ci/raw_write_allowlist.toml``).

The layer builds the statement itself: identifiers come only from the
:class:`Table` (validated, quoted), values are always bound parameters, and
for a tenant table it injects the tenant column (``tenant_id = $n`` in the
``WHERE``, the tenant value in every inserted row) from the connection's
tenant. Writes therefore still pass the runtime tenant guard of
:class:`~erp_core.data.TenantConnection`.

Around every statement it fires the table's write hooks
(:mod:`erp_core.data.write_hooks`) inside the caller's transaction. A table
without hooks pays nothing: no pre-read, one statement per batch. With
hooks, the old rows come from one locked ``SELECT`` per batch (``FOR NO KEY
UPDATE``, the lock of the ``UPDATE`` itself; ``FOR UPDATE`` for a delete).

Values are plain Python values (bound as parameters) or one of the closed
set of expressions: :data:`NOW`, :class:`NowPlus`, :class:`NowMinus`,
:class:`Cast`, :class:`Increment`, :class:`Append`, :class:`JsonbMerge`,
:class:`JsonbWithout`, :class:`Coalesce`, :class:`Column`, :class:`Excluded`,
:class:`AddExcluded`.
``WHERE`` predicates are a mapping of column to value (``=``; ``None`` is
``IS NULL``) or to a comparison (:class:`In`, :class:`NotIn` and
:class:`InRows` take lists of values; :class:`Ne`, :class:`Lt` and
:class:`Like` also take :data:`NOW`, :class:`NowPlus`, :class:`NowMinus` or
a :class:`Column`)::

    ORDER = Table("sales.sales_order", columns=("status", "grand_total"))

    row = await insert(tx.connection, ORDER, {"status": "draft", "grand_total": 0})
    await update(tx.connection, ORDER, row["id"], {"status": "open", "modified_at": NOW})
    await delete_where(tx.connection, ORDER, {"status": In(["void", "draft"])})
    await delete_where(tx.connection, ORDER, {"expires_at": Lt(NowMinus(timedelta(days=30)))})

The package splits into :mod:`~erp_core.data.writes.expressions` (values
and predicates, each with its SQL and its in-memory evaluation),
:mod:`~erp_core.data.writes.table`, :mod:`~erp_core.data.writes.rowstore`
(the statements) and :mod:`~erp_core.data.writes.operations` (validation
and the hook protocol).
"""

from erp_core.data.writes.expressions import (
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
    Now,
    NowMinus,
    NowPlus,
    Predicate,
    Where,
    WhereKey,
    WriteError,
)
from erp_core.data.writes.operations import (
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
from erp_core.data.writes.rowstore import RowStore, Upsert
from erp_core.data.writes.table import TENANT_TABLE, ColumnDefault, SharedEntity, Table

__all__ = [
    "NOW",
    "TENANT_TABLE",
    "AddExcluded",
    "Append",
    "Cast",
    "Coalesce",
    "Column",
    "ColumnDefault",
    "Excluded",
    "Expr",
    "In",
    "InRows",
    "Increment",
    "JsonbMerge",
    "JsonbWithout",
    "Like",
    "Lt",
    "Ne",
    "NotIn",
    "Now",
    "NowMinus",
    "NowPlus",
    "Predicate",
    "RowStore",
    "SharedEntity",
    "Table",
    "Upsert",
    "Where",
    "WhereKey",
    "WriteError",
    "delete",
    "delete_where",
    "insert",
    "insert_many",
    "raw_write",
    "update",
    "update_where",
    "upsert",
    "upsert_many",
]
