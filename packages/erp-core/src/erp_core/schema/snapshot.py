"""Postgres schemas as comparable data (issue #365, ADR 0013).

Two schemas are equal when Postgres prints them the same, so a snapshot holds
Postgres's own rendering (``pg_get_constraintdef``, ``pg_get_indexdef``,
``format_type``, ...) and a difference is a plain text difference. That
covers what Alembic's autogenerate does not compare: CHECK constraints,
index predicates and ON DELETE actions. It also holds the full definition of
what the metadata never produces (functions, triggers, policies, views,
types, ...), so any of it, and any change to it, is a difference.

A partition is one object, ``partition of <table>``, which holds its bound,
plus whatever it does *not* take from its table: ``partition settings`` such as
UNLOGGED, another default, an index. An extension is one object too, without the
functions and types it brings.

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

__all__ = [
    "SchemaSnapshot",
    "diff_snapshots",
    "read_all_schemas",
    "read_index_columns",
    "read_schema",
]

_SCHEMAS_SQL: Final = """
SELECT nspname FROM pg_catalog.pg_namespace
 WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
"""

#: What an extension brought along is the extension's business.
_NOT_FROM_EXTENSION: Final = """
   AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e
                    WHERE e.classid = '{catalog}'::regclass AND e.objid = {oid}
                      AND e.deptype = 'e')
"""


def _not_from_extension(catalog: str, oid: str) -> str:
    return _NOT_FROM_EXTENSION.format(catalog=f"pg_catalog.{catalog}", oid=oid)


_TABLES_SQL: Final = f"""
SELECT n.nspname AS schema, c.relname AS owner, '' AS name,
       CASE c.relkind WHEN 'p' THEN 'partitioned table ' || pg_catalog.pg_get_partkeydef(c.oid)
                      ELSE 'table' END
       || CASE WHEN c.relpersistence = 'u' THEN ' UNLOGGED' ELSE '' END
       || CASE WHEN c.relrowsecurity THEN ' ROW LEVEL SECURITY' ELSE '' END
       || CASE WHEN c.relforcerowsecurity THEN ' FORCED' ELSE '' END AS definition
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND c.relkind IN ('r', 'p')
   {_not_from_extension("pg_class", "c.oid")}
"""  # noqa: S608 fixed SQL, no input

#: Every partition with its table and its bound.
_PARTITIONS_SQL: Final = """
SELECT n.nspname AS schema, c.relname AS name, pn.nspname AS parent_schema,
       p.relname AS parent, pg_catalog.pg_get_expr(c.relpartbound, c.oid) AS bound
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid
  JOIN pg_catalog.pg_class p ON p.oid = i.inhparent
  JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace
 WHERE n.nspname = ANY ($1) AND c.relispartition AND c.relkind IN ('r', 'p')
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
   AND con.conparentid = 0 AND con.coninhcount = 0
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
   AND NOT c.relispartition
"""

#: The columns each index reads: keys, expressions and predicate alike.
_INDEX_COLUMNS_SQL: Final = """
SELECT n.nspname AS schema, c.relname AS name, i.indisunique OR i.indisexclusion AS is_rule,
       pg_catalog.array_agg(DISTINCT a.attname::text) AS columns
  FROM pg_catalog.pg_index i
  JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_catalog.pg_depend d ON d.classid = 'pg_catalog.pg_class'::regclass
   AND d.objid = i.indexrelid AND d.refclassid = 'pg_catalog.pg_class'::regclass
   AND d.refobjid = i.indrelid AND d.refobjsubid > 0
  JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = d.refobjsubid
 WHERE n.nspname = ANY ($1)
 GROUP BY 1, 2, 3
"""

#: What the metadata never produces, so any of it in a module's schema is a
#: difference (Postgres is plain storage, epic #364).
_OTHER_OBJECTS_SQL: Final = f"""
SELECT n.nspname AS schema, '' AS owner, e.extname AS name, 'extension' AS definition
  FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
 WHERE n.nspname = ANY ($1)
UNION ALL
SELECT n.nspname, '', c.relname,
       CASE c.relkind
         WHEN 'v' THEN 'view ' || pg_catalog.pg_get_viewdef(c.oid)
         WHEN 'm' THEN 'materialized view ' || pg_catalog.pg_get_viewdef(c.oid)
         WHEN 'S' THEN (
           SELECT pg_catalog.format('sequence %s START %s INCREMENT %s MIN %s MAX %s CACHE %s',
                    pg_catalog.format_type(s.seqtypid, NULL), s.seqstart, s.seqincrement,
                    s.seqmin, s.seqmax, s.seqcache)
                  || CASE WHEN s.seqcycle THEN ' CYCLE' ELSE '' END
             FROM pg_catalog.pg_sequence s WHERE s.seqrelid = c.oid)
         WHEN 'c' THEN 'composite type ' || coalesce((
           SELECT pg_catalog.string_agg(
                    a.attname || ' ' || pg_catalog.format_type(a.atttypid, a.atttypmod),
                    ', ' ORDER BY a.attnum)
             FROM pg_catalog.pg_attribute a
            WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '')
         ELSE 'relation ' || c.relkind::text END
  FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND c.relkind NOT IN ('r', 'p', 'i', 'I', 't')
   {_not_from_extension("pg_class", "c.oid")}
UNION ALL
SELECT n.nspname, '',
       p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')',
       CASE WHEN p.prokind = 'a'
              THEN 'aggregate ' || a.aggtransfn::text || ' ' || a.aggfinalfn::text
            ELSE pg_catalog.pg_get_functiondef(p.oid) END
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  LEFT JOIN pg_catalog.pg_aggregate a ON a.aggfnoid = p.oid
 WHERE n.nspname = ANY ($1)
   {_not_from_extension("pg_proc", "p.oid")}
UNION ALL
SELECT n.nspname, '', t.typname,
       CASE t.typtype
         WHEN 'e' THEN 'enum type ' || (
           SELECT pg_catalog.string_agg(pg_catalog.quote_literal(e.enumlabel), ', '
                                        ORDER BY e.enumsortorder)
             FROM pg_catalog.pg_enum e WHERE e.enumtypid = t.oid)
         WHEN 'd' THEN 'domain ' || pg_catalog.format_type(t.typbasetype, t.typtypmod)
           || CASE WHEN t.typnotnull THEN ' NOT NULL' ELSE '' END
           || coalesce(' DEFAULT ' || t.typdefault, '')
           || coalesce((SELECT ' ' || pg_catalog.string_agg(
                                 pg_catalog.pg_get_constraintdef(con.oid), ' ' ORDER BY con.conname)
                          FROM pg_catalog.pg_constraint con WHERE con.contypid = t.oid), '')
         ELSE 'range type ' || (
           SELECT pg_catalog.format_type(r.rngsubtype, NULL)
             FROM pg_catalog.pg_range r WHERE r.rngtypid = t.oid) END
  FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
 WHERE n.nspname = ANY ($1) AND t.typtype IN ('e', 'd', 'r')
   {_not_from_extension("pg_type", "t.oid")}
UNION ALL
SELECT n.nspname, c.relname, t.tgname,
       pg_catalog.pg_get_triggerdef(t.oid) || ' ENABLED ' || t.tgenabled::text
  FROM pg_catalog.pg_trigger t
  JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND NOT t.tgisinternal AND t.tgparentid = 0
UNION ALL
SELECT n.nspname, c.relname, p.polname,
       pg_catalog.format('policy %s FOR %s TO %s USING %s CHECK %s',
         CASE WHEN p.polpermissive THEN 'PERMISSIVE' ELSE 'RESTRICTIVE' END, p.polcmd,
         (SELECT pg_catalog.string_agg(coalesce(r.rolname, 'public'), ', ' ORDER BY r.rolname)
            FROM pg_catalog.unnest(p.polroles) AS grantee
            LEFT JOIN pg_catalog.pg_roles r ON r.oid = grantee),
         coalesce(pg_catalog.pg_get_expr(p.polqual, p.polrelid), '-'),
         coalesce(pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid), '-'))
  FROM pg_catalog.pg_policy p
  JOIN pg_catalog.pg_class c ON c.oid = p.polrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1)
UNION ALL
SELECT n.nspname, c.relname, r.rulename, pg_catalog.pg_get_ruledef(r.oid)
  FROM pg_catalog.pg_rewrite r
  JOIN pg_catalog.pg_class c ON c.oid = r.ev_class
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY ($1) AND r.rulename <> '_RETURN'
UNION ALL
SELECT n.nspname, c.relname, s.stxname, pg_catalog.pg_get_statisticsobjdef(s.oid)
  FROM pg_catalog.pg_statistic_ext s
  JOIN pg_catalog.pg_class c ON c.oid = s.stxrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = s.stxnamespace
 WHERE n.nspname = ANY ($1)
"""  # noqa: S608 fixed SQL, no input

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
        partitions = await connection.fetch(_PARTITIONS_SQL, schemas)
    for row in partitions:
        _fold_partition(items, row)
    return {schema: SchemaSnapshot(found) for schema, found in items.items()}


def _fold_partition(items: Mapping[str, dict[tuple[str, str, str], str]], row: Any) -> None:
    """Replace a partition's table and the columns it shares with its parent by one object."""
    own, parent = items[str(row["schema"])], items.get(str(row["parent_schema"]), {})
    name, parent_name = str(row["name"]), str(row["parent"])
    settings = own.pop(("table", name, "")).removeprefix("table")
    for key in [key for key in own if key[:2] == ("column", name)]:
        if own[key] == parent.get(("column", parent_name, key[2])):
            del own[key]
    own["object", name, f"partition of {row['parent_schema']}.{parent_name}"] = str(row["bound"])
    if settings:
        own["object", name, "partition settings"] = settings.strip()


async def read_index_columns(
    connection: Any, schemas: list[str]
) -> dict[tuple[str, str], tuple[frozenset[str], bool]]:
    """What every index reads, by ``(schema, name)``: its columns, and whether it is unique."""
    rows = await connection.fetch(_INDEX_COLUMNS_SQL, schemas)
    return {
        (str(row["schema"]), str(row["name"])): (frozenset(row["columns"]), bool(row["is_rule"]))
        for row in rows
    }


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
            lines.append(f"- {label}: {_one_line(have)}")
        if want is not None:
            lines.append(f"+ {label}: {_one_line(want)}")
    return lines


def _one_line(definition: str) -> str:
    """Functions and views span lines; a difference is one line, line breaks visible."""
    return definition.replace("\n", "\\n")
