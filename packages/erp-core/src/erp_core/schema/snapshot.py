"""Postgres schemas as comparable data (issue #365, ADR 0013).

Two schemas are equal when Postgres prints them the same, so a snapshot holds
Postgres's own rendering (``pg_get_constraintdef``, ``pg_get_indexdef``,
``format_type``, ...) and a difference is a plain text difference. That
covers what Alembic's autogenerate does not compare: CHECK constraints,
index predicates and ON DELETE actions. It also holds what the metadata never
produces (functions, triggers, policies, types, ...), so any of it is a
difference.

Not in a snapshot: column order (a migration can only append columns),
comments, storage options, owners and grants. Read a database that only
migrations have touched: the metadata sync and the worker add their own
indexes (:mod:`erp_core.metadata.indexes`) to one in use.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

__all__ = ["SchemaSnapshot", "diff_snapshots", "read_all_schemas", "read_schema"]

_SCHEMAS_SQL: Final = """
SELECT nspname FROM pg_catalog.pg_namespace
 WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
"""

_TABLES_SQL: Final = """
SELECT n.nspname AS schema, c.relname AS owner, '' AS name,
       CASE c.relkind WHEN 'p' THEN 'partitioned table' ELSE 'table' END
       || CASE WHEN c.relpersistence = 'u' THEN ' UNLOGGED' ELSE '' END
       || CASE WHEN c.relrowsecurity THEN ' ROW LEVEL SECURITY' ELSE '' END
       || CASE WHEN c.relforcerowsecurity THEN ' FORCED' ELSE '' END AS definition
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND c.relkind IN ('r', 'p')
"""

_COLUMNS_SQL: Final = """
SELECT n.nspname AS schema, c.relname AS owner, a.attname AS name,
       pg_catalog.format_type(a.atttypid, a.atttypmod)
       || CASE WHEN a.attcollation <> t.typcollation THEN ' COLLATE ' || co.collname ELSE '' END
       || CASE WHEN a.attnotnull THEN ' NOT NULL' ELSE '' END
       || CASE WHEN a.attgenerated <> '' THEN ' GENERATED ' || a.attgenerated::text ELSE '' END
       || CASE WHEN a.attidentity <> '' THEN ' IDENTITY ' || a.attidentity::text ELSE '' END
       || coalesce(' DEFAULT ' || pg_catalog.pg_get_expr(d.adbin, d.adrelid), '') AS definition
  FROM pg_catalog.pg_attribute a
  JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
  LEFT JOIN pg_catalog.pg_collation co ON co.oid = a.attcollation
  LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
 WHERE n.nspname = ANY ($1) AND c.relkind IN ('r', 'p') AND a.attnum > 0
   AND NOT a.attisdropped
"""

_CONSTRAINTS_SQL: Final = """
SELECT n.nspname AS schema, c.relname AS owner, con.conname AS name,
       pg_catalog.pg_get_constraintdef(con.oid) AS definition
  FROM pg_catalog.pg_constraint con
  JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND con.contype NOT IN ('n', 't')
"""

_INDEXES_SQL: Final = """
SELECT n.nspname AS schema, t.relname AS owner, c.relname AS name,
       pg_catalog.pg_get_indexdef(i.indexrelid)
       || CASE WHEN i.indisvalid THEN '' ELSE ' INVALID' END AS definition
  FROM pg_catalog.pg_index i
  JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
  JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1)
   AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint con
                    WHERE con.conindid = i.indexrelid AND con.contype IN ('p', 'u', 'x'))
"""

#: What the metadata never produces, so any of it in a module's schema is a
#: difference (Postgres is plain storage, epic #364).
_OTHER_OBJECTS_SQL: Final = """
SELECT n.nspname AS schema, '' AS owner, c.relname AS name,
       CASE c.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
                      WHEN 'S' THEN 'sequence' WHEN 'c' THEN 'composite type'
                      ELSE 'relation ' || c.relkind::text END AS definition
  FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND c.relkind NOT IN ('r', 'p', 'i', 'I', 't')
UNION ALL
SELECT n.nspname, '',
       p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')',
       CASE p.prokind WHEN 'p' THEN 'procedure' WHEN 'a' THEN 'aggregate' ELSE 'function' END
       || ' ' || md5(p.prosrc)
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = ANY ($1)
UNION ALL
SELECT n.nspname, '', t.typname,
       CASE t.typtype WHEN 'e' THEN 'enum type' WHEN 'd' THEN 'domain' ELSE 'range type' END
  FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
 WHERE n.nspname = ANY ($1) AND t.typtype IN ('e', 'd', 'r')
UNION ALL
SELECT n.nspname, c.relname, t.tgname, 'trigger'
  FROM pg_catalog.pg_trigger t
  JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND NOT t.tgisinternal
UNION ALL
SELECT n.nspname, c.relname, p.polname, 'policy'
  FROM pg_catalog.pg_policy p
  JOIN pg_catalog.pg_class c ON c.oid = p.polrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1)
UNION ALL
SELECT n.nspname, c.relname, r.rulename, 'rule'
  FROM pg_catalog.pg_rewrite r
  JOIN pg_catalog.pg_class c ON c.oid = r.ev_class
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND r.rulename <> '_RETURN'
UNION ALL
SELECT n.nspname, c.relname, s.stxname, 'extended statistics'
  FROM pg_catalog.pg_statistic_ext s
  JOIN pg_catalog.pg_class c ON c.oid = s.stxrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = s.stxnamespace
 WHERE n.nspname = ANY ($1)
"""

_QUERIES: Final[Mapping[str, str]] = {
    "table": _TABLES_SQL,
    "column": _COLUMNS_SQL,
    "constraint": _CONSTRAINTS_SQL,
    "index": _INDEXES_SQL,
    "object": _OTHER_OBJECTS_SQL,
}


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """The contents of one schema: ``(kind, table, name)`` to its definition."""

    items: Mapping[tuple[str, str, str], str] = field(default_factory=dict)

    @property
    def tables(self) -> frozenset[str]:
        """The names of the schema's tables."""
        return frozenset(table for kind, table, _ in self.items if kind == "table")


async def read_schema(connection: Any, schema: str) -> SchemaSnapshot:
    """Snapshot ``schema`` through an asyncpg connection."""
    return (await _read(connection, [schema])).get(schema, SchemaSnapshot())


async def read_all_schemas(connection: Any) -> dict[str, SchemaSnapshot]:
    """Snapshot every schema of the database but Postgres's own, empty ones included."""
    names = [str(row["nspname"]) for row in await connection.fetch(_SCHEMAS_SQL)]
    found = await _read(connection, names)
    return {name: found.get(name, SchemaSnapshot()) for name in names}


async def _read(connection: Any, schemas: list[str]) -> dict[str, SchemaSnapshot]:
    items: defaultdict[str, dict[tuple[str, str, str], str]] = defaultdict(dict)
    async with connection.transaction():
        # Expressions print schema-qualified names only for what is off the path.
        await connection.execute("SET LOCAL search_path = pg_catalog")
        for kind, sql in _QUERIES.items():
            for row in await connection.fetch(sql, schemas):
                key = (kind, str(row["owner"]), str(row["name"]))
                items[str(row["schema"])][key] = str(row["definition"])
    return {schema: SchemaSnapshot(found) for schema, found in items.items()}


def diff_snapshots(actual: SchemaSnapshot, expected: SchemaSnapshot) -> list[str]:
    """One line per difference, sorted; empty when the schemas are equal.

    ``-`` is only in ``actual``, ``+`` only in ``expected``.
    """
    lines: list[str] = []
    for key in sorted(set(actual.items) | set(expected.items)):
        have, want = actual.items.get(key), expected.items.get(key)
        if have == want:
            continue
        label = f"{key[0]} {'.'.join(part for part in key[1:] if part)}"
        if have is not None:
            lines.append(f"- {label}: {have}")
        if want is not None:
            lines.append(f"+ {label}: {want}")
    return lines
