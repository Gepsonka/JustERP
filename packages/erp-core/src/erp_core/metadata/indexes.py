"""Index management for sorts, keyset paging and custom-field filters.

Issue #173, ADR 0006. The registry (``core.managed_index``), the per-tenant
quota and the proposal tables are kernel tables (:mod:`erp_core.kernel.schema.core`);
everything else is here, in Python (issue #362, which replaced the
security-definer SQL functions):

- the naming helpers (deterministic, hash-truncated to fit 63 bytes),
- the decision helpers the metadata sync uses to pick flagged fields, and the
  columns whose lists need the default order (:func:`listed_by`),
- the index operations themselves: :func:`ensure_field_index`,
  :func:`drop_field_index`, :func:`ensure_list_index`,
  :func:`build_waiting_indexes`, :func:`ensure_custom_field_index`,
  :func:`drop_custom_field_index`, and the worker's
  :func:`propose_custom_field_indexes` and
  :func:`drop_orphan_custom_field_indexes`.

Every operation runs on a plain (platform) connection, never a request's
tenant connection: the index DDL is admin work. Per-field and list indexes are
(re)ensured by ``sync_module_metadata`` after module migrations add the
columns. On a large table the sync only registers them, and the worker's nightly
job builds them while people go on writing (issue #499). Per-tenant custom-field
indexes are created explicitly by an admin, and the worker's daily job proposes
candidates and drops orphans. The registry rule holds for every drop: an index the registry does not
list is never dropped.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core.custom_values import custom_value_sql
from erp_core.data.writes import NOW, delete, upsert, upsert_many
from erp_core.error_text import error_text
from erp_core.filters import FieldType
from erp_core.kernel.schema.names import bounded_identifier
from erp_core.kernel.schema.writes import kernel_table

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_CUSTOM_INDEX_QUOTA",
    "INDEXABLE_METADATA_TYPES",
    "PROPOSAL_ROW_THRESHOLD",
    "IndexManagementError",
    "TableBusyError",
    "build_waiting_indexes",
    "custom_field_expression",
    "custom_field_index_name",
    "custom_field_stats_name",
    "drop_custom_field_index",
    "drop_custom_field_index_if_unused",
    "drop_field_index",
    "drop_orphan_custom_field_indexes",
    "ensure_custom_field_index",
    "ensure_field_index",
    "ensure_list_index",
    "field_index_name",
    "field_needs_index",
    "list_custom_field_indexes",
    "list_index_name",
    "listed_by",
    "propose_custom_field_indexes",
    "release_field_index",
    "release_unwanted_list_indexes",
    "validate_identifier",
]

#: Metadata field types that get a btree access-path index on their column.
#: Mirrors ``_FILTERABLE_TYPES`` in the API resource layer. Custom fields can
#: have the types of :func:`custom_field_expression`, which are fewer.
INDEXABLE_METADATA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "data",
        "text",
        "long_text",
        "rich_text",
        "select",
        "attachment",
        "image",
        "int",
        "decimal",
        "currency",
        "percent",
        "quantity",
        "check",
        "date",
        "datetime",
        "time",
        "link",
    }
)

#: Default cap for per-tenant custom-field expression indexes (ADR 0006).
#: Overridable per tenant via ``core.custom_field_index_quota``.
DEFAULT_CUSTOM_INDEX_QUOTA: Final[int] = 20

#: Estimated table rows above which the worker proposes custom-field index
#: candidates for flagged custom fields (ADR 0006).
PROPOSAL_ROW_THRESHOLD: Final[int] = 100_000

_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z_][a-z0-9_]*$")

_RESERVED_COLUMNS: Final[frozenset[str]] = frozenset({"tenant_id", "id", "modified_at"})


class IndexManagementError(Exception):
    """An index operation was refused (unknown table, unmanaged name, quota, ...)."""


class TableBusyError(IndexManagementError):
    """The table was in use for too long; the same request can work later."""


def validate_identifier(value: str, what: str) -> str:
    """Return ``value`` if it is a safe SQL identifier, else raise ValueError."""
    if not isinstance(value, str) or _IDENTIFIER_RE.match(value) is None:
        raise ValueError(f"invalid {what} identifier {value!r}")
    return value


def _digest(table: str, field: str) -> str:
    """Tells (table, field) pairs apart after their readable names were cut or joined."""
    # "." is in no identifier, so "a_b" + "c" and "a" + "b_c" hash differently.
    return hashlib.sha256(f"{table}.{field}".encode()).hexdigest()[:10]


def field_index_name(table: str, column: str) -> str:
    """Per-field column index name: ``ix_<table>_tenant_id_<column>``, hash-truncated."""
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    return bounded_identifier(f"ix_{table}_tenant_id_{column}")


def list_index_name(table: str, column: str) -> str:
    """Name of the index for lists of one value, newest first: ``ix_<table>_<column>_list``."""
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    return bounded_identifier(f"ix_{table}_{column}_list")


def custom_field_index_name(table: str, field: str, tenant_id: UUID) -> str:
    """Per-tenant custom-field index name: ``<table>_cf_<field>_<digest>_<tenant32>``.

    The tenant id is never shortened: ids are time-ordered, so two tenants
    created close together start alike. The readable part is cut to fit.
    """
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    if not isinstance(tenant_id, UUID):
        raise ValueError(f"tenant_id must be a UUID, got {tenant_id!r}")
    readable = f"{table}_cf_{field}"[:19]
    return f"{readable}_{_digest(table, field)}_{tenant_id.hex}"


def custom_field_stats_name(table: str, field: str) -> str:
    """Name of the statistics object on one text field's values, shared by all tenants."""
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    readable = f"{table}_{field}"[:44]
    return f"{readable}_{_digest(table, field)}_cfstats"


def field_needs_index(
    *,
    storage: str,
    fieldtype: str,
    in_list_view: bool,
    in_filter: bool,
    in_search: bool,
) -> bool:
    """Whether a declared field gets a ``(tenant_id, column, id)`` index."""
    return (
        storage == "column"
        and fieldtype in INDEXABLE_METADATA_TYPES
        and (in_list_view or in_filter or in_search)
    )


#: The field by which people look for the documents that still need something.
_STATUS: Final = "status"
_OWNER: Final = "owner_id"


def listed_by(
    *,
    is_child: bool,
    is_singleton: bool,
    filter_selects: Iterable[str],
    has_own_documents: bool,
) -> frozenset[str]:
    """The columns whose lists get an index in the default order (issue #499).

    Postgres knows how many documents have a status, but not that all of them were
    last changed years ago. Without this index it looks for them from the newest
    document on and reads the whole tenant. ``filter_selects`` are the choice
    fields that lists filter by; of these ``status`` gets one, because its rare
    values are typically old. ``owner_id`` gets one where a grant is for a
    person's own documents. The rows of a child type follow their document.
    """
    if is_child or is_singleton:
        return frozenset()
    columns = {_STATUS} & set(filter_selects)
    return frozenset(columns | {_OWNER} if has_own_documents else columns)


#: Column types a per-field access-path index accepts (``format_type`` names).
_SORTABLE_COLUMN_TYPES: Final[frozenset[str]] = frozenset(
    {
        "text",
        "character varying",
        "integer",
        "bigint",
        "smallint",
        "numeric",
        "boolean",
        "date",
        "timestamp with time zone",
        "timestamp without time zone",
        "time with time zone",
        "time without time zone",
        "uuid",
    }
)

#: The value type of each custom-field type Postgres can index, as the filter
#: compiler has it. Date, datetime and time are not among them: what a text
#: means as a date depends on session settings, so Postgres refuses the index.
_CUSTOM_VALUE_TYPES: Final[dict[str, FieldType]] = {
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "attachment": "text",
    "image": "text",
    "int": "int",
    "decimal": "decimal",
    "currency": "decimal",
    "percent": "decimal",
    "quantity": "decimal",
    "check": "boolean",
    "link": "uuid",
}

#: The registry of every engine-managed index. Kernel field indexes are
#: engine-wide rows (``tenant_id`` NULL); custom-field indexes belong to
#: one tenant.
MANAGED_INDEX: Final = kernel_table("core.managed_index")

#: Pending custom-field index candidates for an admin to decide.
INDEX_PROPOSAL: Final = kernel_table("core.custom_field_index_proposal")


#: How long a change to a table's indexes waits for the table.
_LOCK_TIMEOUT: Final = "5s"

#: Tables up to this size (about 70,000 customers) get their index in the sync, in a
#: fraction of a second. On a larger one every write would wait for the build.
_BUILD_AT_ONCE_BYTES: Final = 16 * 1024 * 1024

#: What Postgres raises when a wait for a table was cut short.
_GAVE_UP: Final = (asyncpg.LockNotAvailableError, asyncpg.DeadlockDetectedError)


def custom_field_expression(field: str, fieldtype: str, tenant_id: UUID) -> str:
    """The indexed expression for one custom field of one tenant.

    The filter compiler uses the same expression, with the tenant as a
    parameter, so the planner can match the index to the query.
    """
    validate_identifier(field, "custom field")
    value_type = _CUSTOM_VALUE_TYPES.get(fieldtype)
    if value_type is None:
        raise IndexManagementError(f"custom field type {fieldtype} is not indexable")
    return custom_value_sql(field, value_type, tenant=tenant_id)


def _quoted(name: str) -> str:
    return f'"{name}"'


async def _wait_for_other_index_requests(conn: Any) -> None:
    """Let one custom-field index request run at a time, until the transaction ends.

    The second of two requests then sees what the first one did: the index it
    asked for as well, or the quota used up. It waits here and not for the
    table, where every later write would wait behind it. Reading and writing the
    registry stays possible meanwhile, so a module install does not wait.
    """
    await conn.execute("LOCK TABLE core.managed_index IN SHARE UPDATE EXCLUSIVE MODE")


@asynccontextmanager
async def _all_or_nothing(conn: Any, table: str) -> AsyncIterator[None]:
    """One transaction for a change to the custom-field indexes of ``table``.

    It gives up on a busy table soon, because every write that comes later waits
    behind it. The transaction must be its own: in a caller's, the locks and the
    limit would last until that one ends.
    """
    if conn.is_in_transaction():
        raise IndexManagementError(
            f"the indexes of {table} need a connection without an open transaction"
        )
    try:
        async with conn.transaction():
            await _wait_for_other_index_requests(conn)
            await conn.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
            yield
    except _GAVE_UP as exc:
        raise _table_busy(table) from exc


@asynccontextmanager
async def _short_wait(conn: Any, table: str) -> AsyncIterator[None]:
    """One change to a field index of ``table`` that gives up on a busy table soon.

    Unlike :func:`_all_or_nothing` it works inside the module sync's transaction,
    so it puts the limit back that the rest of it had.
    """
    try:
        async with conn.transaction():
            before = await conn.fetchval("SELECT current_setting('lock_timeout')")
            await conn.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
            yield
            await conn.execute("SELECT set_config('lock_timeout', $1, true)", before)
    except _GAVE_UP as exc:
        raise _table_busy(table) from exc


def _table_busy(table: str) -> TableBusyError:
    return TableBusyError(
        f"table {table} is in use by other transactions; nothing was changed, try again"
    )


async def _gather_statistics(conn: Any, schema: str, table: str, stats: str) -> None:
    """``ANALYZE`` the table if the statistics object ``stats`` has no data yet.

    It can take a minute on a table with many such objects, so it runs after the
    index is committed: writes go on meanwhile. Without it the index works as
    well, only the row estimates are rough until autovacuum has been there.
    """
    if await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM pg_stats_ext_exprs"
        " WHERE statistics_schemaname = $1 AND statistics_name = $2 AND null_frac IS NOT NULL)",
        schema,
        stats,
    ):
        return
    try:
        async with conn.transaction():
            await _wait_for_other_index_requests(conn)
            await conn.execute(f"ANALYZE {_quoted(schema)}.{_quoted(table)}")
    except asyncpg.PostgresError as exc:
        logger.warning(
            "the index is in place, but ANALYZE of %s.%s failed: %s", schema, table, error_text(exc)
        )


async def _index_exists(conn: Any, schema: str, name: str) -> bool:
    return bool(
        await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = $1 AND c.relname = $2 AND c.relkind = 'i')",
            schema,
            name,
        )
    )


@dataclass(frozen=True, slots=True)
class _ColumnIndex:
    """One of the engine's indexes on a column, shared by all tenants."""

    schema: str
    table: str
    column: str
    #: Whether equal values are in the default order of lists, or in that of ``id``.
    newest_first: bool

    @property
    def name(self) -> str:
        named = list_index_name if self.newest_first else field_index_name
        return named(self.table, self.column)

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"

    @property
    def keys(self) -> list[str]:
        return ["tenant_id", self.column, *(["modified_at"] if self.newest_first else []), "id"]

    @property
    def options(self) -> str:
        """``pg_index.indoption``: 0 is ascending with NULLs last, 3 descending with NULLs first."""
        return "0 0 3 0" if self.newest_first else "0 0 0"

    @property
    def definition(self) -> str:
        """What follows ``ON`` in ``CREATE INDEX``."""
        order = "modified_at DESC, " if self.newest_first else ""
        return (
            f"{_quoted(self.schema)}.{_quoted(self.table)}"
            f" (tenant_id, {_quoted(self.column)} ASC NULLS LAST, {order}id ASC)"
        )


async def _equivalent_index(conn: Any, relation: int, index: _ColumnIndex) -> str | None:
    """Another index with exactly the keys of ``index``, or ``None``.

    The migrations create ``(tenant_id, <column>, id)`` for every link with a
    foreign key (ADR 0013), and a module can declare any; a second one would
    only cost writes.
    """
    found = await conn.fetchval(
        "SELECT c.relname FROM pg_index i"
        " JOIN pg_class c ON c.oid = i.indexrelid"
        " JOIN pg_am am ON am.oid = c.relam"
        " WHERE i.indrelid = $1 AND c.relname <> $3 AND am.amname = 'btree'"
        " AND i.indisvalid AND i.indpred IS NULL"
        " AND i.indoption::text = $4"
        " AND (SELECT array_agg(a.attname::text ORDER BY k.position)"
        "        FROM unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, position)"
        "        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum)"
        "     = $2::text[]"
        " ORDER BY c.relname LIMIT 1",
        relation,
        index.keys,
        index.name,
        index.options,
    )
    return None if found is None else str(found)


async def _managed(conn: Any, qualified: str) -> Any:
    """The registry row of one managed index (any tenant), or ``None``."""
    return await conn.fetchrow(
        "SELECT kind FROM core.managed_index WHERE index_name = $1",
        qualified,
    )


async def _managed_custom(conn: Any, schema: str, table: str, field: str, tenant_id: UUID) -> Any:
    """The registry row of one tenant's index on one custom field, or ``None``."""
    return await conn.fetchrow(
        "SELECT index_name, short_name, stats_name, fieldtype FROM core.managed_index"
        " WHERE tenant_id = $1 AND kind = 'custom' AND schema_name = $2"
        " AND table_name = $3 AND field_name = $4",
        tenant_id,
        schema,
        table,
        field,
    )


async def ensure_field_index(conn: Any, schema: str, table: str, column: str) -> str:
    """Create one ``(tenant_id, column, id)`` index; returns the name of the one in use."""
    if column in _RESERVED_COLUMNS:
        raise ValueError(f"column {column} already has a dedicated access-path index")
    return await _ensure_column_index(conn, _ColumnIndex(schema, table, column, newest_first=False))


async def ensure_list_index(conn: Any, schema: str, table: str, column: str) -> str:
    """Create the index for lists of one value of ``column`` in the default order.

    Its keys are ``(tenant_id, column, modified_at DESC, id)``. The index on
    ``(tenant_id, column, id)`` stays beside it where a field has one: it gives a
    list sorted by the column in the order of ``id``, which this one can't.
    """
    if column in _RESERVED_COLUMNS:
        raise ValueError(f"column {column} already has a dedicated access-path index")
    return await _ensure_column_index(conn, _ColumnIndex(schema, table, column, newest_first=True))


async def _ensure_column_index(conn: Any, index: _ColumnIndex) -> str:
    """Create one of the engine's indexes on a column; returns the name of the one in use.

    When the module's migrations already have an index with the same keys,
    that one serves and none is created; one created earlier is dropped.
    Idempotent; one that is there takes no lock on the table. A busy table is
    given up on after :data:`_LOCK_TIMEOUT` (:class:`TableBusyError`), because
    every write waits meanwhile. An index of a large table is only registered:
    :func:`build_waiting_indexes` makes it. Refuses unknown tables or columns,
    non-sortable column types, and a same-named index the registry does not
    list (someone else's index is never adopted).
    """
    schema, table, column = index.schema, index.table, index.column
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    relation = await conn.fetchval("SELECT to_regclass($1)::oid", f"{schema}.{table}")
    if relation is None:
        raise IndexManagementError(f"table {schema}.{table} does not exist")
    coltype = await conn.fetchval(
        "SELECT format_type(a.atttypid, NULL) FROM pg_attribute a"
        " WHERE a.attrelid = $1 AND a.attname = $2 AND NOT a.attisdropped",
        relation,
        column,
    )
    if coltype is None:
        raise IndexManagementError(f"column {table}.{column} does not exist")
    if coltype not in _SORTABLE_COLUMN_TYPES:
        raise IndexManagementError(f"column {table}.{column} has non-sortable type {coltype}")
    name, qualified = index.name, index.qualified
    present = await _index_exists(conn, schema, name)
    if present and await _managed(conn, qualified) is None:
        raise IndexManagementError(f"index {qualified} already exists and is not engine-managed")
    equivalent = await _equivalent_index(conn, relation, index)
    if equivalent is not None:
        await _release(conn, index)
        return equivalent
    if present:
        # CREATE INDEX IF NOT EXISTS would wait for the table all the same, and
        # every write behind it. A broken one is for build_waiting_indexes.
        return name
    if await conn.fetchval("SELECT pg_relation_size($1::oid)", relation) > _BUILD_AT_ONCE_BYTES:
        await _register(conn, index)
        logger.info("the worker builds index %s: its table is large", qualified)
        return name
    async with _short_wait(conn, f"{schema}.{table}"):
        await conn.execute(f"CREATE INDEX IF NOT EXISTS {_quoted(name)} ON {index.definition}")
        await _register(conn, index)
    return name


async def _register(conn: Any, index: _ColumnIndex) -> None:
    """Note that the engine wants this index, whether it is there yet or not."""
    await upsert(
        conn,
        MANAGED_INDEX,
        {
            "index_name": index.qualified,
            "short_name": index.name,
            "schema_name": index.schema,
            "table_name": index.table,
            "column_name": index.column,
            "kind": "field",
            "created_at": NOW,
        },
        conflict=("index_name",),
        tenant_in_conflict=False,
        update=("created_at",),
    )


async def build_waiting_indexes(conn: Any) -> list[str]:
    """Build the registered column indexes that are missing or broken; returns their names.

    ``CREATE INDEX CONCURRENTLY`` lets people write meanwhile. It needs a
    connection without a transaction, and leaves a broken index behind when it is
    stopped, which the next run drops and builds again. An index that another run
    is building is left alone. What fails is logged and tried again by the next run.
    """
    if conn.is_in_transaction():
        raise IndexManagementError("building indexes needs a connection without a transaction")
    waiting = await conn.fetch(
        "SELECT m.schema_name, m.table_name, m.column_name, m.short_name FROM core.managed_index m"
        " WHERE m.kind = 'field' AND to_regclass(m.schema_name || '.' || m.table_name) IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indexrelid = to_regclass(m.index_name)"
        " AND i.indisvalid)"
        " ORDER BY m.index_name"
    )
    built = []
    for row in waiting:
        table, column = str(row["table_name"]), str(row["column_name"])
        index = _ColumnIndex(
            str(row["schema_name"]),
            table,
            column,
            newest_first=row["short_name"] == list_index_name(table, column),
        )
        try:
            if await _make_room(conn, index):
                await conn.execute(
                    f"CREATE INDEX CONCURRENTLY {_quoted(index.name)} ON {index.definition}"
                )
                built.append(index.qualified)
        except asyncpg.DuplicateTableError:
            logger.info("another run builds index %s", index.qualified)
        except (TableBusyError, asyncpg.PostgresError) as exc:
            logger.warning("index %s was not built: %s", index.qualified, error_text(exc))
    return built


async def _make_room(conn: Any, index: _ColumnIndex) -> bool:
    """Drop what a stopped build left; False if the index is not to be built now."""
    async with _short_wait(conn, f"{index.schema}.{index.table}"):
        # What another run dropped or a sync released meanwhile counts, not what we read before.
        await _wait_for_other_index_requests(conn)
        if await _managed(conn, index.qualified) is None:
            return False
        state = await conn.fetchrow(
            "SELECT i.indisvalid, EXISTS (SELECT 1 FROM pg_stat_progress_create_index p"
            " WHERE p.index_relid = i.indexrelid) AS in_progress"
            " FROM pg_index i WHERE i.indexrelid = to_regclass($1)",
            index.qualified,
        )
        if state is None:
            return True
        if state["indisvalid"] or state["in_progress"]:
            return False
        await conn.execute(f"DROP INDEX {_quoted(index.schema)}.{_quoted(index.name)}")
        return True


async def release_unwanted_list_indexes(
    conn: Any, schema: str, table: str, wanted: Iterable[str]
) -> None:
    """Drop the list indexes of ``table`` for columns that need none any more."""
    rows = await conn.fetch(
        "SELECT column_name, short_name FROM core.managed_index"
        " WHERE kind = 'field' AND schema_name = $1 AND table_name = $2",
        schema,
        table,
    )
    keep = set(wanted)
    for row in rows:
        column = str(row["column_name"])
        if column not in keep and row["short_name"] == list_index_name(table, column):
            await _release(conn, _ColumnIndex(schema, table, column, newest_first=True))


async def drop_field_index(conn: Any, schema: str, table: str, column: str) -> str:
    """Drop one engine-managed per-field index; returns its name.

    Refuses a name the registry does not list as a field index.
    """
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    name = field_index_name(table, column)
    if await release_field_index(conn, schema, table, column) is None:
        raise IndexManagementError(f"index {schema}.{name} is not engine-managed; refusing to drop")
    return name


async def release_field_index(conn: Any, schema: str, table: str, column: str) -> str | None:
    """Drop the engine's index of a field if there is one; a migration's index stays.

    Returns the dropped name, or ``None`` if there is none (any more).
    """
    return await _release(conn, _ColumnIndex(schema, table, column, newest_first=False))


async def _release(conn: Any, index: _ColumnIndex) -> str | None:
    row = await _managed(conn, index.qualified)
    if row is None or row["kind"] != "field":
        return None
    async with _short_wait(conn, f"{index.schema}.{index.table}"):
        await conn.execute(f"DROP INDEX IF EXISTS {_quoted(index.schema)}.{_quoted(index.name)}")
        # Another run can have been faster while this one waited for the table.
        gone = await delete(conn, MANAGED_INDEX, index.qualified)
    return None if gone is None else index.name


async def _custom_field_flagged(
    conn: Any, schema: str, table: str, field: str, fieldtype: str, tenant_id: UUID
) -> bool:
    """Whether ``field`` is flagged ``in_filter`` for the tenant (module field or customization)."""
    return bool(
        await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM meta.entity e"
            " JOIN meta.field f ON f.entity_key = e.key"
            " WHERE e.table_name = $1 AND f.fieldname = $2 AND f.storage = 'custom'"
            " AND f.is_active AND f.in_filter AND f.fieldtype = $3)"
            " OR EXISTS (SELECT 1 FROM meta.entity e"
            " JOIN meta.customization cz ON cz.target = e.key"
            " WHERE e.table_name = $1 AND cz.tenant_id = $4 AND cz.kind = 'custom_field'"
            " AND cz.payload ->> 'name' = $2 AND cz.payload ->> 'type' = $3"
            " AND (cz.payload ->> 'in_filter') = 'true')",
            f"{schema}.{table}",
            field,
            fieldtype,
            tenant_id,
        )
    )


async def ensure_custom_field_index(
    conn: Any,
    schema: str,
    table: str,
    field: str,
    fieldtype: str,
    tenant_id: UUID,
) -> str:
    """Create one per-tenant partial custom-field index (admin-only); returns its name.

    Idempotent. Index, statistics object and registry row are one transaction of
    its own: a failure leaves nothing behind. ``ANALYZE`` follows it. The field
    must be flagged ``in_filter`` for the tenant (the orphan sweep would drop
    anything else overnight), the table must be an active entity table, and the
    tenant stays within its quota (``core.custom_field_index_quota``, default
    :data:`DEFAULT_CUSTOM_INDEX_QUOTA`).
    """
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    if fieldtype not in INDEXABLE_METADATA_TYPES:
        raise ValueError(f"custom field type {fieldtype!r} is not indexable")
    expression = custom_field_expression(field, fieldtype, tenant_id)
    async with _all_or_nothing(conn, f"{schema}.{table}"):
        name, stats = await _ensure_custom_field_index(
            conn, schema, table, field, fieldtype, tenant_id, expression
        )
    await _gather_statistics(conn, schema, table, stats)
    return name


async def _ensure_custom_field_index(
    conn: Any,
    schema: str,
    table: str,
    field: str,
    fieldtype: str,
    tenant_id: UUID,
    expression: str,
) -> tuple[str, str]:
    """The checks and the build of :func:`ensure_custom_field_index`, in its transaction.

    Returns the names of the index and of its statistics object.
    """
    if await conn.fetchval("SELECT to_regclass($1)::oid", f"{schema}.{table}") is None:
        raise IndexManagementError(f"table {schema}.{table} does not exist")
    if not await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM meta.entity WHERE table_name = $1 AND is_active)",
        f"{schema}.{table}",
    ):
        raise IndexManagementError(f"table {schema}.{table} is not an active entity table")
    if not await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM core.tenant WHERE id = $1)", tenant_id
    ):
        raise IndexManagementError(f"tenant {tenant_id} does not exist")
    if not await _custom_field_flagged(conn, schema, table, field, fieldtype, tenant_id):
        raise IndexManagementError(
            f"custom field {field} is not flagged in_filter for tenant {tenant_id}"
        )
    row = await _managed_custom(conn, schema, table, field, tenant_id)
    if row is not None:
        if row["fieldtype"] == fieldtype:
            return str(row["short_name"]), str(row["stats_name"])
        # Left from a deleted field of the same name with another type.
        await _drop_managed_custom(conn, schema, row, tenant_id)
    name = custom_field_index_name(table, field, tenant_id)
    qualified = f"{schema}.{name}"
    if await _index_exists(conn, schema, name):
        raise IndexManagementError(f"index {qualified} already exists and is not engine-managed")
    limit = await conn.fetchval(
        "SELECT max_indexes FROM core.custom_field_index_quota WHERE tenant_id = $1", tenant_id
    )
    limit = DEFAULT_CUSTOM_INDEX_QUOTA if limit is None else int(limit)
    count = await conn.fetchval(
        "SELECT count(*) FROM core.managed_index WHERE tenant_id = $1 AND kind = 'custom'",
        tenant_id,
    )
    if count >= limit:
        raise IndexManagementError(
            f"per-tenant custom-field index quota exceeded for tenant {tenant_id} ({limit} indexes)"
        )
    await conn.execute(
        f"CREATE INDEX {_quoted(name)} ON {_quoted(schema)}.{_quoted(table)}"
        f" ({expression}) WHERE tenant_id = '{tenant_id}' AND {expression} IS NOT NULL"
    )
    # Postgres makes no row estimates from a partial index, so the expression gets
    # a statistics object. One on a text serves every tenant. Any other type has
    # the tenant in its expression, so the object is the tenant's own; tenant_id
    # in it tells Postgres that the filter's two conditions on the tenant are one.
    # The list of common values is enough for that; every ANALYZE pays for more.
    if _CUSTOM_VALUE_TYPES[fieldtype] == "text":
        stats, kind, measured = custom_field_stats_name(table, field), "", expression
    else:
        stats, kind, measured = name, " (mcv)", f"tenant_id, {expression}"
    await conn.execute(
        f"CREATE STATISTICS IF NOT EXISTS {_quoted(schema)}.{_quoted(stats)}{kind}"
        f" ON {measured} FROM {_quoted(schema)}.{_quoted(table)}"
    )
    await upsert(
        conn,
        MANAGED_INDEX,
        {
            "index_name": qualified,
            "short_name": name,
            "schema_name": schema,
            "table_name": table,
            "field_name": field,
            "fieldtype": fieldtype,
            "stats_name": stats,
            "kind": "custom",
        },
        conflict=("index_name",),
        tenant_in_conflict=False,
        tenant_id=tenant_id,
    )
    return name, stats


async def drop_custom_field_index(
    conn: Any, schema: str, table: str, field: str, tenant_id: UUID
) -> str:
    """Drop one engine-managed per-tenant custom-field index; returns its name.

    Refuses a field the registry lists no index of this tenant for. The shared
    statistics object of a text field goes with its last index.
    """
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    async with _all_or_nothing(conn, f"{schema}.{table}"):
        row = await _managed_custom(conn, schema, table, field, tenant_id)
        if row is None:
            raise IndexManagementError(
                f"the index on {schema}.{table} custom field {field} of tenant {tenant_id}"
                " is not engine-managed; refusing to drop"
            )
        return await _drop_managed_custom(conn, schema, row, tenant_id)


async def _drop_managed_custom(conn: Any, schema: str, row: Any, tenant_id: UUID) -> str:
    """Drop the index of the registry row ``row`` and what belongs to it; returns its name."""
    name = str(row["short_name"])
    await conn.execute(f"DROP INDEX IF EXISTS {_quoted(schema)}.{_quoted(name)}")
    await delete(conn, MANAGED_INDEX, str(row["index_name"]), tenant_id=tenant_id)
    stats = row["stats_name"]
    # A statistics name is unique per schema only, like the object itself.
    if stats is not None and not await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM core.managed_index"
        " WHERE stats_name = $1 AND schema_name = $2)",
        stats,
        schema,
    ):
        await conn.execute(f"DROP STATISTICS IF EXISTS {_quoted(schema)}.{_quoted(stats)}")
    return name


async def drop_custom_field_index_if_unused(
    conn: Any, schema: str, table: str, field: str, tenant_id: UUID
) -> str | None:
    """Drop a tenant's index on ``field`` unless the field is there and filterable.

    Returns the dropped name, or ``None`` if there is nothing to drop (any more).
    """
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    if await _unused_custom_index(conn, schema, table, field, tenant_id) is None:
        return None
    async with _all_or_nothing(conn, f"{schema}.{table}"):
        # Again, now that no other request changes the indexes: one may have
        # dropped it, or built it anew for a field that was created again.
        row = await _unused_custom_index(conn, schema, table, field, tenant_id)
        return None if row is None else await _drop_managed_custom(conn, schema, row, tenant_id)


async def _unused_custom_index(
    conn: Any, schema: str, table: str, field: str, tenant_id: UUID
) -> Any:
    """The registry row of a tenant's index that no filter can use, or ``None``."""
    row = await _managed_custom(conn, schema, table, field, tenant_id)
    if row is None:
        return None
    used = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM core.tenant WHERE id = $1)", tenant_id
    ) and await _custom_field_flagged(conn, schema, table, field, row["fieldtype"], tenant_id)
    return None if used else row


#: Flagged custom fields on big active entity tables that have no managed
#: index and no pending proposal yet: module-defined custom-storage fields
#: (for every tenant) plus tenant customizations.
_CANDIDATES_SQL: Final = """
WITH big_tables AS (
  SELECT split_part(e.table_name, '.', 1) AS schema_name,
         split_part(e.table_name, '.', 2) AS table_name,
         e.key AS entity_key,
         c.reltuples::bigint AS est_rows
    FROM meta.entity e
    JOIN pg_namespace n ON n.nspname = split_part(e.table_name, '.', 1)
    JOIN pg_class c ON c.relnamespace = n.oid
     AND c.relname = split_part(e.table_name, '.', 2)
     AND c.relkind = 'r'
   WHERE e.is_active AND c.reltuples >= $1
),
module_fields AS (
  SELECT b.schema_name, b.table_name, b.est_rows,
         f.fieldname AS field_name, f.fieldtype AS fieldtype, t.id AS tenant_id
    FROM big_tables b
    JOIN meta.field f ON f.entity_key = b.entity_key
    CROSS JOIN core.tenant t
   WHERE f.storage = 'custom' AND f.is_active AND f.in_filter
     AND f.fieldtype = ANY($2::text[])
),
custom_fields AS (
  SELECT b.schema_name, b.table_name, b.est_rows,
         cz.payload ->> 'name' AS field_name,
         cz.payload ->> 'type' AS fieldtype,
         cz.tenant_id AS tenant_id
    FROM big_tables b
    JOIN meta.customization cz ON cz.target = b.entity_key
   WHERE cz.kind = 'custom_field'
     AND (cz.payload ->> 'in_filter') = 'true'
     AND cz.payload ->> 'type' = ANY($2::text[])
),
candidates AS (
  SELECT * FROM module_fields
  UNION
  SELECT * FROM custom_fields
)
SELECT c.tenant_id, c.schema_name, c.table_name, c.field_name, c.fieldtype, c.est_rows
  FROM candidates c
 WHERE NOT EXISTS (
         SELECT 1 FROM core.managed_index m
          WHERE m.kind = 'custom' AND m.schema_name = c.schema_name
            AND m.table_name = c.table_name AND m.field_name = c.field_name
            AND m.tenant_id = c.tenant_id)
   AND NOT EXISTS (
         SELECT 1 FROM core.custom_field_index_proposal p
          WHERE p.status = 'pending' AND p.tenant_id = c.tenant_id
            AND p.schema_name = c.schema_name AND p.table_name = c.table_name
            AND p.field_name = c.field_name)
 ORDER BY c.tenant_id, c.schema_name, c.table_name, c.field_name
"""


async def propose_custom_field_indexes(
    conn: Any, row_threshold: int = PROPOSAL_ROW_THRESHOLD
) -> int:
    """Insert pending index proposals for flagged fields on big tables (worker job).

    Read-only except for the proposal rows: an admin creates indexes
    explicitly through :func:`ensure_custom_field_index`. Returns how many
    proposals were inserted.
    """
    if row_threshold < 0:
        raise ValueError("row threshold must be a non-negative integer")
    rows = await conn.fetch(_CANDIDATES_SQL, row_threshold, sorted(_CUSTOM_VALUE_TYPES))
    by_tenant: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        by_tenant.setdefault(row["tenant_id"], []).append(
            {
                "schema_name": row["schema_name"],
                "table_name": row["table_name"],
                "field_name": row["field_name"],
                "fieldtype": row["fieldtype"],
                "est_rows": row["est_rows"],
                "reason": (
                    f"table {row['schema_name']}.{row['table_name']} holds ~{row['est_rows']}"
                    f" rows and custom field {row['field_name']} is flagged in_filter"
                    " with no index"
                ),
            }
        )
    inserted = 0
    for tenant_id, proposals in by_tenant.items():
        written = await upsert_many(
            conn,
            INDEX_PROPOSAL,
            proposals,
            conflict=("schema_name", "table_name", "field_name"),
            conflict_where={"status": "pending"},
            tenant_id=tenant_id,
        )
        inserted += len(written)
    return inserted


async def drop_orphan_custom_field_indexes(conn: Any) -> list[str]:
    """Drop managed indexes whose tenant, entity or field is gone (worker job).

    Custom-field indexes go when their tenant is deleted, their table is no
    longer an entity table, or the field is no longer flagged ``in_filter``;
    field indexes go when their entity or column field is deactivated.
    Returns the dropped short names. Two runs can overlap: an index the other
    one has dropped is done.
    """
    dropped: list[str] = []
    custom = await conn.fetch(
        "SELECT short_name, schema_name, table_name, field_name, tenant_id"
        " FROM core.managed_index WHERE kind = 'custom' ORDER BY index_name"
    )
    for row in custom:
        location = (row["schema_name"], row["table_name"], row["field_name"], row["tenant_id"])
        try:
            name = await drop_custom_field_index_if_unused(conn, *location)
        except TableBusyError as exc:
            logger.warning("index %s stays until the next run: %s", row["short_name"], exc)
            continue
        if name is not None:
            dropped.append(name)
    fields = await conn.fetch(
        "SELECT m.short_name, m.schema_name, m.table_name, m.column_name,"
        " EXISTS (SELECT 1 FROM meta.entity e JOIN meta.field f ON f.entity_key = e.key"
        " WHERE e.table_name = m.schema_name || '.' || m.table_name AND e.is_active"
        " AND f.fieldname = m.column_name AND f.storage = 'column' AND f.is_active)"
        " AS field_alive"
        " FROM core.managed_index m WHERE m.kind = 'field' ORDER BY m.index_name"
    )
    for row in fields:
        if row["field_alive"]:
            continue
        try:
            name = await release_field_index(
                conn, row["schema_name"], row["table_name"], row["column_name"]
            )
        except TableBusyError as exc:
            logger.warning("index %s stays until the next run: %s", row["short_name"], exc)
            continue
        if name is not None:
            dropped.append(name)
    return dropped


async def list_custom_field_indexes(conn: Any, tenant_id: UUID) -> list[dict[str, Any]]:
    """Every engine-managed custom-field index of one tenant (admin view)."""
    rows = await conn.fetch(
        "select short_name as name, schema_name, table_name, field_name, fieldtype,"
        " stats_name, created_at from core.managed_index"
        " where kind = 'custom' and tenant_id = $1 order by table_name, field_name",
        tenant_id,
    )
    return [dict(row) for row in rows]
