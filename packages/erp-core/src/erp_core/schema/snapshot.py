"""One Postgres schema as comparable data (issue #365, ADR 0013).

Two schemas are equal when Postgres prints them the same, so a snapshot holds
Postgres's own rendering (``pg_get_constraintdef``, ``pg_get_indexdef``,
``format_type``, ...) and a difference is a plain text difference. That
covers what Alembic's autogenerate does not compare: CHECK constraints,
index predicates and ON DELETE actions.

Column order is not compared: a migration can only append columns. Read a
database that only migrations have touched: the metadata sync and the worker
add their own indexes (:mod:`erp_core.metadata.indexes`) to one in use.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

__all__ = ["SchemaSnapshot", "diff_snapshots", "read_schema"]

_COLUMNS_SQL: Final = """
SELECT c.relname AS owner, a.attname AS name,
       pg_catalog.format_type(a.atttypid, a.atttypmod)
       || CASE WHEN a.attnotnull THEN ' NOT NULL' ELSE '' END
       || CASE WHEN a.attgenerated <> '' THEN ' GENERATED ' || a.attgenerated::text ELSE '' END
       || CASE WHEN a.attidentity <> '' THEN ' IDENTITY ' || a.attidentity::text ELSE '' END
       || coalesce(' DEFAULT ' || pg_catalog.pg_get_expr(d.adbin, d.adrelid), '') AS definition
  FROM pg_catalog.pg_attribute a
  JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
 WHERE n.nspname = $1 AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
"""

_CONSTRAINTS_SQL: Final = """
SELECT c.relname AS owner, con.conname AS name,
       pg_catalog.pg_get_constraintdef(con.oid) AS definition
  FROM pg_catalog.pg_constraint con
  JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = $1 AND con.contype <> 'n'
"""

_INDEXES_SQL: Final = """
SELECT t.relname AS owner, c.relname AS name, pg_catalog.pg_get_indexdef(i.indexrelid)
       || CASE WHEN i.indisvalid THEN '' ELSE ' INVALID' END AS definition
  FROM pg_catalog.pg_index i
  JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
  JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = $1
   AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint con
                    WHERE con.conindid = i.indexrelid AND con.contype IN ('p', 'u', 'x'))
"""

#: Everything a schema can hold besides tables: none of it is generated, so
#: any of it is a difference (Postgres is plain storage, epic #364).
_OTHER_OBJECTS_SQL: Final = """
SELECT '' AS owner, c.relname AS name,
       CASE c.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
                      WHEN 'S' THEN 'sequence' ELSE 'relation ' || c.relkind::text END AS definition
  FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = $1 AND c.relkind NOT IN ('r', 'p', 'i', 'I', 't', 'c')
UNION ALL
SELECT '', p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')',
       'function'
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = $1
UNION ALL
SELECT c.relname, t.tgname, 'trigger'
  FROM pg_catalog.pg_trigger t
  JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = $1 AND NOT t.tgisinternal
"""

_QUERIES: Final[Mapping[str, str]] = {
    "column": _COLUMNS_SQL,
    "constraint": _CONSTRAINTS_SQL,
    "index": _INDEXES_SQL,
    "object": _OTHER_OBJECTS_SQL,
}


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """The contents of one schema: ``(kind, table, name)`` to its definition."""

    items: Mapping[tuple[str, str, str], str]

    @property
    def tables(self) -> frozenset[str]:
        """The names of the schema's tables."""
        return frozenset(table for kind, table, _ in self.items if kind == "column")


async def read_schema(connection: Any, schema: str) -> SchemaSnapshot:
    """Snapshot ``schema`` through an asyncpg connection."""
    items: dict[tuple[str, str, str], str] = {}
    # Expressions print schema-qualified names only for what is off the path.
    async with connection.transaction():
        await connection.execute("SET LOCAL search_path = pg_catalog")
        for kind, sql in _QUERIES.items():
            for row in await connection.fetch(sql, schema):
                items[kind, str(row["owner"]), str(row["name"])] = str(row["definition"])
    return SchemaSnapshot(items)


def diff_snapshots(actual: SchemaSnapshot, expected: SchemaSnapshot) -> list[str]:
    """One line per difference, sorted; empty when the schemas are equal.

    ``-`` is only in ``actual``, ``+`` only in ``expected``.
    """
    lines: list[str] = []
    for key in sorted(set(actual.items) | set(expected.items)):
        have, want = actual.items.get(key), expected.items.get(key)
        if have == want:
            continue
        kind, table, name = key
        label = f"{kind} {f'{table}.{name}' if table else name}"
        if have is not None:
            lines.append(f"- {label}: {have}")
        if want is not None:
            lines.append(f"+ {label}: {want}")
    return lines
