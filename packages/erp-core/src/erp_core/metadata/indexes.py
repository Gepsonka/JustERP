"""Index management for sorts, keyset paging and custom-field filters.

Issue #173, ADR 0006. The DDL itself lives in ``supabase/migrations/0024_*``
(``core.ensure_field_index`` and friends); this module holds the Python side:

- the naming helpers, which must produce byte-identical names to the SQL
  functions (shared vectors are asserted on both sides),
- the decision helper the metadata sync uses to pick flagged fields,
- thin async wrappers around the SQL functions for admin tooling, the
  metadata sync, and the worker maintenance job.

Nothing here runs on the request path: per-field indexes are (re)ensured by
``sync_module_metadata`` after module migrations add the columns, and
per-tenant custom-field indexes are created explicitly by an admin.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Final
from uuid import UUID

import asyncpg

__all__ = [
    "DEFAULT_CUSTOM_INDEX_QUOTA",
    "INDEXABLE_METADATA_TYPES",
    "PROPOSAL_ROW_THRESHOLD",
    "IndexManagementError",
    "custom_field_index_name",
    "custom_field_stats_name",
    "drop_custom_field_index",
    "drop_field_index",
    "drop_orphan_custom_field_indexes",
    "ensure_custom_field_index",
    "ensure_field_index",
    "field_index_name",
    "field_needs_index",
    "list_custom_field_indexes",
    "propose_custom_field_indexes",
    "tenant_suffix",
    "validate_identifier",
]

#: Metadata field types that get a btree access-path index. Mirrors
#: ``_FILTERABLE_TYPES`` in the API resource layer and the allowlist in
#: ``core._custom_field_expression``: text-family types index the bare
#: extraction, every other type indexes the same CAST the filter compiler
#: emits, so the planner can match the index to the query.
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

#: Longest Postgres identifier in bytes (NAMEDATALEN - 1).
_MAX_IDENTIFIER_BYTES: Final[int] = 63

_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z_][a-z0-9_]*$")

_RESERVED_COLUMNS: Final[frozenset[str]] = frozenset({"tenant_id", "id", "modified_at"})


class IndexManagementError(Exception):
    """A SQL index helper returned an unexpected value."""


def validate_identifier(value: str, what: str) -> str:
    """Return ``value`` if it is a safe SQL identifier, else raise ValueError."""
    if not isinstance(value, str) or _IDENTIFIER_RE.match(value) is None:
        raise ValueError(f"invalid {what} identifier {value!r}")
    return value


def tenant_suffix(tenant_id: UUID) -> str:
    """First 8 hex digits of a tenant id (the ``<tenant8>`` name component)."""
    if not isinstance(tenant_id, UUID):
        raise ValueError(f"tenant_id must be a UUID, got {tenant_id!r}")
    return tenant_id.hex[:8]


def field_index_name(table: str, column: str) -> str:
    """Per-field column index name (mirrors ``core.field_index_name``)."""
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    base = f"ix_{table}_tenant_id_{column}"
    if len(base.encode("utf-8")) <= _MAX_IDENTIFIER_BYTES:
        return base
    digest = hashlib.md5(base.encode("utf-8"), usedforsecurity=False).hexdigest()[:7]
    return f"{base[:55]}_{digest}"


def custom_field_index_name(table: str, field: str, tenant_id: UUID) -> str:
    """Per-tenant custom-field index name (mirrors the SQL function).

    Raises ValueError past the identifier limit: the name stays
    human-attributable on purpose (ADR 0006), so callers shorten the field
    instead of getting a hash.
    """
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    name = f"{table}_cf_{field}_{tenant_suffix(tenant_id)}"
    if len(name.encode("utf-8")) > _MAX_IDENTIFIER_BYTES:
        raise ValueError(
            f"custom-field index name {name} exceeds 63 bytes; use a shorter field name"
        )
    return name


def custom_field_stats_name(table: str, field: str) -> str:
    """Extended-statistics object name (mirrors the SQL function)."""
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    base = f"{table}_{field}_cfstats"
    if len(base.encode("utf-8")) <= _MAX_IDENTIFIER_BYTES:
        return base
    digest = hashlib.md5(base.encode("utf-8"), usedforsecurity=False).hexdigest()[:7]
    return f"{base[:55]}_{digest}"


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


async def ensure_field_index(conn: asyncpg.Connection, schema: str, table: str, column: str) -> str:
    """Create one per-field access-path index; returns the index name."""
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    if column in _RESERVED_COLUMNS:
        raise ValueError(f"column {column} already has a dedicated access-path index")
    name = await conn.fetchval("select core.ensure_field_index($1, $2, $3)", schema, table, column)
    if not isinstance(name, str):
        raise IndexManagementError(f"ensure_field_index({table}, {column}) returned {name!r}")
    return name


async def drop_field_index(conn: asyncpg.Connection, schema: str, table: str, column: str) -> str:
    """Drop one engine-managed per-field index; returns the index name."""
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(column, "column")
    name = await conn.fetchval("select core.drop_field_index($1, $2, $3)", schema, table, column)
    if not isinstance(name, str):
        raise IndexManagementError(f"drop_field_index({table}, {column}) returned {name!r}")
    return name


async def ensure_custom_field_index(
    conn: asyncpg.Connection,
    schema: str,
    table: str,
    field: str,
    fieldtype: str,
    tenant_id: UUID,
) -> str:
    """Create one per-tenant partial custom-field index (admin-only)."""
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    if fieldtype not in INDEXABLE_METADATA_TYPES:
        raise ValueError(f"custom field type {fieldtype!r} is not indexable")
    # Raises for over-long names before any round trip.
    custom_field_index_name(table, field, tenant_id)
    name = await conn.fetchval(
        "select core.ensure_custom_field_index($1, $2, $3, $4, $5)",
        schema,
        table,
        field,
        fieldtype,
        tenant_id,
    )
    if not isinstance(name, str):
        raise IndexManagementError(f"ensure_custom_field_index({table}, {field}) returned {name!r}")
    return name


async def drop_custom_field_index(
    conn: asyncpg.Connection, schema: str, table: str, field: str, tenant_id: UUID
) -> str:
    """Drop one engine-managed per-tenant custom-field index."""
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")
    validate_identifier(field, "custom field")
    name = await conn.fetchval(
        "select core.drop_custom_field_index($1, $2, $3, $4)",
        schema,
        table,
        field,
        tenant_id,
    )
    if not isinstance(name, str):
        raise IndexManagementError(f"drop_custom_field_index({table}, {field}) returned {name!r}")
    return name


async def propose_custom_field_indexes(
    conn: asyncpg.Connection, row_threshold: int = PROPOSAL_ROW_THRESHOLD
) -> int:
    """Insert pending index proposals for big tables (worker job)."""
    if row_threshold < 0:
        raise ValueError("row threshold must be a non-negative integer")
    inserted = await conn.fetchval("select core.propose_custom_field_indexes($1)", row_threshold)
    if not isinstance(inserted, int):
        raise IndexManagementError(f"propose_custom_field_indexes returned {inserted!r}")
    return inserted


async def drop_orphan_custom_field_indexes(conn: asyncpg.Connection) -> list[str]:
    """Drop managed indexes whose tenant or field is gone (worker job)."""
    rows = await conn.fetchval("select core.drop_orphan_custom_field_indexes()")
    return list(rows or [])


async def list_custom_field_indexes(
    conn: asyncpg.Connection, tenant_id: UUID
) -> list[dict[str, Any]]:
    """Every engine-managed custom-field index of one tenant (admin view)."""
    rows = await conn.fetch(
        "select short_name as name, schema_name, table_name, field_name, fieldtype,"
        " stats_name, created_at from core.managed_index"
        " where kind = 'custom' and tenant_id = $1 order by table_name, field_name",
        tenant_id,
    )
    return [dict(row) for row in rows]
