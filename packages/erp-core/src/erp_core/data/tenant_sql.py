"""Static proof that a SQL statement is confined to one tenant (issue #343).

Tenant isolation lives in the engine, not in Postgres row-level security
(``ARCHITECTURE.md`` §6.4), so this analysis is the safety net: it must
refuse anything it cannot prove. :func:`analyze` parses one statement
(Postgres dialect, through ``sqlglot``) and requires **every reference to a
tenant table to be anchored** to the tenant.

Query blocks (each ``SELECT``, ``UPDATE``, ``DELETE``) anchor their own
sources:

- A top-level ``AND`` conjunct of the block's ``WHERE`` anchors any source
  of the block: ``alias.tenant_id = $n``, or ``alias.tenant_id =
  other.tenant_id`` where ``other`` is anchored (an *edge*).
- A ``JOIN ... ON`` conjunct anchors only what the join cannot preserve:
  the joined table of an inner join and the sources before it, only the
  joined (nullable) table of a ``LEFT`` join, only the sources before a
  ``RIGHT`` join, and nothing of a ``FULL`` join. ``JOIN ... USING
  (tenant_id)`` is an edge under the same rule. Parenthesized joins
  (``(b JOIN c ON ...)``) are flattened into the block with the same
  rules; a tenant table the analysis cannot place as a FROM item of some
  block is refused (fail closed).
- No edge anchors a preserved source from a nullable (outer-joined) one.
- An ``OR`` anchors only when every branch is ``alias.tenant_id = $n`` of the
  same source, or ``alias.tenant_id IS NULL`` on a table whose shared rows
  carry no tenant (:data:`NULLABLE_TENANT_TABLES`) that is not outer-joined.
- A subquery anchors its own sources; an edge may take its anchor from an
  enclosing block (``b.tenant_id = a.tenant_id`` with ``a`` anchored
  outside). The only way an inner block anchors an *outer* source is a
  positive ``EXISTS (...)`` or ``x IN (...)`` that is itself a top-level
  ``AND`` conjunct of the outer ``WHERE``, with the anchor in the inner
  ``WHERE``, and that does not aggregate (no aggregate call, ``GROUP BY``
  or ``HAVING``: those return a row even when the ``WHERE`` matches none).
  ``NOT EXISTS``, ``NOT IN``, ``OR``-ed or ``CASE``-wrapped subqueries,
  scalar subqueries, ``LATERAL`` and ``SET`` subqueries anchor nothing
  outside themselves.

Writes:

- ``INSERT`` lists the tenant column and feeds it from ``$n`` (``VALUES``) or
  from ``$n`` / an anchored tenant column of its own ``SELECT``.
- ``SET tenant_id = ...`` (``UPDATE`` or ``ON CONFLICT DO UPDATE``), and the
  tenant position of a multi-column ``SET (a, tenant_id) = (x, $n)``, must be
  ``$n``, so the runtime guard checks the value.
- ``ON CONFLICT ... DO UPDATE`` must name its conflict columns, including the
  tenant column, or (for a unique key without it) update only ``WHERE
  <table>.tenant_id = $n``, a top-level conjunct of the ``DO UPDATE``'s
  ``WHERE``, so another tenant's conflicting row is never changed.

``core."user"`` (:data:`MEMBER_TABLES`) is shared by all tenants: it is
reached by ``u.id = $n`` or by an edge to an anchored tenant table.
``core.tenant`` is keyed by ``id`` (:data:`TENANT_KEY_COLUMNS`). Function
calls, in any position: a function that takes a tenant id
(:data:`TENANT_FUNCTIONS`, or a module's :func:`register_tenant_function`)
must receive it as ``$n`` and be called schema-qualified; a
schema-qualified function that is neither registered nor in
:data:`GLOBAL_FUNCTIONS` / :data:`GLOBAL_SCHEMAS` is refused, and so are
functions that run SQL from a string (:data:`STRING_SQL_FUNCTIONS`). A table is a tenant
table unless it is listed in :data:`GLOBAL_TABLES` or lives in
:data:`GLOBAL_SCHEMAS`; unknown names (including dynamic table names) are
tenant tables, so a typo fails closed. A CTE name is not a table.

``core.record`` and ``core.record_row`` (:data:`ENTITY_COLUMNS`) hold the
records of every entity made in the app (ADR 0016). A statement that names the
tenant but not the entity would open a record under another entity's rights, so
**every reference to them needs its entity as well**: ``alias.entity_id = $n``, a
literal, ``= ANY($n)``, or an edge to another reference that has it, under the rules of
the tenant key. An ``INSERT`` lists ``entity_id``, ``ON CONFLICT ... DO UPDATE`` has it
among its conflict columns, and ``SET entity_id`` is refused. The *source* of one
entity, ``(SELECT * FROM core.record WHERE entity_id = '...') AS record``, counts as a
reference to the table that has its entity; its tenant is named outside or inside.

A custom field's value may be cast only inside ``CASE WHEN alias.tenant_id = $n
THEN ... END``, which :mod:`erp_core.custom_values` builds: the same field can
hold another tenant's text, and a condition beside the cast does not keep
Postgres from evaluating it for that row (issue #474). The analysis finds
``::`` and ``CAST`` of a value read by an operator, a subscript or a function,
and ``jsonb_to_record``. It does not see conversion functions (``to_number``) or
a cast outside the subquery that read the value.

Refused outright: SQL that does not parse and names a tenant table, more than
one statement, statements ``sqlglot`` only knows as commands (``DO``,
``PREPARE``/``EXECUTE``, ``EXPLAIN``, ``LOCK``), ``SELECT ... INTO``, and any
other statement kind that names a tenant table.

The analysis returns the ``$n`` numbers that must be bound to the tenant, so
the runtime guard (:mod:`erp_core.data.connection`) checks every one of them.
The CI guard (``tools/ci/check_tenant_sql.py``) runs the same analysis on
every SQL literal in the Python sources.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

__all__ = [
    "ENTITY_COLUMNS",
    "GLOBAL_FUNCTIONS",
    "GLOBAL_SCHEMAS",
    "GLOBAL_TABLES",
    "MEMBER_TABLES",
    "NULLABLE_TENANT_TABLES",
    "STRING_SQL_FUNCTIONS",
    "TENANT_FUNCTIONS",
    "TENANT_KEY_COLUMNS",
    "ScopeAnalysis",
    "analyze",
    "clear_cache",
    "entity_column",
    "is_tenant_table",
    "register_tenant_function",
    "table_key",
    "tenant_function_arg",
]

#: Relations that carry no ``tenant_id`` column: platform-wide metadata,
#: queues and the platform registry (identity lives in the sign-in
#: service's own database since issue #362). Everything
#: else is a tenant table. ``erp_core`` tests compare this list with the
#: live catalogue, so it cannot drift from the migrations.
GLOBAL_TABLES: frozenset[str] = frozenset(
    {
        "core.platform_admin",
        "core.platform_job",
        "meta.entity",
        "meta.field",
        "meta.frontend_bundle",
        "meta.installed_module",
        "meta.metadata_version",
        "meta.module_migrations",
        "meta.patch",
        "meta.permission",
        "meta.record_rule",
        "meta.view",
        "meta.workflow",
        "migrations.platform_migrations",
    }
)

#: Schemas that hold no tenant data at all (system catalogues, queues,
#: extension objects such as pgTAP).
GLOBAL_SCHEMAS: frozenset[str] = frozenset(
    {"pg_catalog", "information_schema", "queue", "extensions"}
)

#: Directories shared by every tenant (no ``tenant_id``) whose rows a tenant
#: may only reach through its own memberships: a reference must be joined to
#: an anchored tenant table (``u.id = m.user_id``) or look up one row by a
#: bound id (``u.id = $n``). Mapped to their key column.
MEMBER_TABLES: dict[str, str] = {"core.user": "id"}

#: Tenant tables whose tenant key is not ``tenant_id``.
TENANT_KEY_COLUMNS: dict[str, str] = {"core.tenant": "id"}

#: Tables that hold the records of many entities, with the column that says of which.
ENTITY_COLUMNS: dict[str, str] = {"core.record": "entity_id", "core.record_row": "entity_id"}

#: The partitions of those tables and the names without a schema: nothing reads or
#: writes them so, but a statement that does is held to the same rule.
_ENTITY_ALIASES: frozenset[str] = frozenset(
    spelled
    for table in ENTITY_COLUMNS
    for name in (table, *(f"{table}_p{number:02}" for number in range(32)))
    for spelled in (name, name.partition(".")[2])
)


def entity_column(table: str) -> str | None:
    """The column that says of which entity a row of ``table`` is, if many share it."""
    return "entity_id" if table in _ENTITY_ALIASES else ENTITY_COLUMNS.get(table)


#: The only tenant tables whose ``tenant_id`` is nullable: a NULL tenant marks
#: an engine-wide row every tenant shares (``core.managed_index`` holds the
#: kernel's own indexes next to per-tenant custom-field indexes). Only these
#: may be anchored by ``tenant_id = $n OR tenant_id IS NULL``. A test keeps
#: the set equal to the catalogue.
NULLABLE_TENANT_TABLES: frozenset[str] = frozenset({"core.managed_index"})

#: Kernel SQL functions that read one tenant's rows, mapped to the position
#: of their tenant-id argument, which must be a ``$n`` bound to the tenant.
#: Modules add theirs with :func:`register_tenant_function`.
TENANT_FUNCTIONS: dict[str, int] = {}

#: Schema-qualified SQL functions that read or write no tenant rows: the
#: id generator. Any other schema-qualified function outside
#: :data:`GLOBAL_SCHEMAS` is refused wherever it appears.
GLOBAL_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core.uuid_v7",
    }
)

#: Functions that run SQL given as a string: the analysis cannot see into
#: them, so they are refused in any schema.
STRING_SQL_FUNCTIONS: frozenset[str] = frozenset(
    {
        "crosstab",
        "crosstab2",
        "crosstab3",
        "crosstab4",
        "cursor_to_xml",
        "cursor_to_xmlschema",
        "database_to_xml",
        "database_to_xml_and_xmlschema",
        "database_to_xmlschema",
        "dblink",
        "dblink_exec",
        "dblink_fetch",
        "dblink_open",
        "dblink_send_query",
        "query_to_json",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "schema_to_xml",
        "schema_to_xml_and_xmlschema",
        "schema_to_xmlschema",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "table_to_xmlschema",
        "ts_rewrite",
        "ts_stat",
    }
)

_registered_functions: dict[str, int] = {}


def register_tenant_function(name: str, *, tenant_arg: int) -> None:
    """Declare a module SQL function that takes a tenant id (``schema.name``).

    Calls to it must pass the tenant at position ``tenant_arg`` as a ``$n``
    bound to the request tenant. Call it at import time of the module code
    that uses the function; the CI guard reads the same calls statically.
    """
    key = name.strip().replace('"', "").lower()
    schema, _, bare = key.rpartition(".")
    if not schema or tenant_arg < 0:
        raise ValueError(f"tenant function must be schema-qualified with a tenant arg: {name!r}")
    if (
        key in TENANT_FUNCTIONS
        or key in GLOBAL_FUNCTIONS
        or bare in STRING_SQL_FUNCTIONS
        or schema in GLOBAL_SCHEMAS
        or schema.startswith("pg_")
    ):
        raise ValueError(f"{key} is a kernel or built-in function; it cannot be re-registered")
    current = _registered_functions.get(key)
    if current is not None and current != tenant_arg:
        raise ValueError(f"{key} is already registered with tenant_arg={current}, not {tenant_arg}")
    if current is None:
        _registered_functions[key] = tenant_arg
        _analyze.cache_clear()


def tenant_function_arg(name: str) -> int | None:
    """The tenant-argument position of a kernel or module tenant function."""
    key = name.lower()
    return TENANT_FUNCTIONS.get(key, _registered_functions.get(key))


_DEFAULT_KEY = "tenant_id"
_PARAM_SPACING = re.compile(r"(?<![\w$])\$(\d+)\b")
_QUERY_TYPES = (exp.Select, exp.SetOperation, exp.Insert, exp.Update, exp.Delete)
_BLOCK_TYPES = (exp.Select, exp.Update, exp.Delete)

#: What the parser makes of ``custom``: it takes ``f(custom -> 'x')`` for a lambda.
_CUSTOM_COLUMN = (exp.Column, exp.Lambda)

#: Casts from JSON to JSON or text cannot fail on a value.
_SAFE_CASTS = (*exp.DataType.TEXT_TYPES, exp.DataType.Type.JSON, exp.DataType.Type.JSONB)

#: Functions that cast the values of a JSON object to the types of a record.
_RECORD_FUNCTIONS = frozenset(
    {
        "jsonb_to_record",
        "jsonb_to_recordset",
        "jsonb_populate_record",
        "jsonb_populate_recordset",
    }
)

#: Functions whose result says something about a value without being it.
_DESCRIBING_FUNCTIONS = frozenset({"jsonb_typeof", "jsonb_array_length"})


@dataclass(frozen=True)
class ScopeAnalysis:
    """Outcome of :func:`analyze` for one SQL text."""

    #: Human-readable reasons the text is not provably tenant-scoped.
    violations: tuple[str, ...] = ()
    #: ``$n`` numbers whose bound value must be the request tenant.
    tenant_params: frozenset[int] = frozenset()
    #: Whether the text names any tenant table (or cannot be analysed).
    touches_tenant_tables: bool = False
    #: Every schema-qualified table the text names (``schema.table``), for
    #: the component check (:mod:`erp_core.data.components`).
    tables: frozenset[str] = frozenset()

    @property
    def ok(self) -> bool:
        """Whether the text is provably confined to one tenant."""
        return not self.violations


def table_key(table: exp.Table) -> str:
    """``schema.name`` (lower-cased, unquoted) for a table reference."""
    name = table.name.lower()
    schema = table.db.lower() if table.db else ""
    return f"{schema}.{name}" if schema else name


def is_tenant_table(key: str) -> bool:
    """Whether ``key`` (``schema.name`` or a bare name) names tenant data."""
    if key in MEMBER_TABLES:
        return False
    schema, _, name = key.rpartition(".")
    if schema in GLOBAL_SCHEMAS or schema.startswith("pg_"):
        return False
    if not schema and name.startswith("pg_"):
        return False  # pg_catalog relations resolve without a schema
    return key not in GLOBAL_TABLES


def _tenant_key_column(key: str) -> str:
    return TENANT_KEY_COLUMNS.get(key, _DEFAULT_KEY)


#: The entity in the source of an entity's records. Statements that differ in nothing
#: else have the same analysis, so they share one place in the cache.
_ENTITY_LITERAL = re.compile(r"(\"entity_id\" = )'[0-9a-f-]{36}'")


def analyze(sql: str) -> ScopeAnalysis:
    """Analyze ``sql`` (cached per text; see the module docstring)."""
    return _analyze(_ENTITY_LITERAL.sub(r"\1'entity'", sql) if "entity_id" in sql else sql)


def clear_cache() -> None:
    """Forget every analysis (tests that change a registry)."""
    _analyze.cache_clear()


@lru_cache(maxsize=8192)
def _analyze(sql: str) -> ScopeAnalysis:
    try:
        parsed = sqlglot.parse(_PARAM_SPACING.sub(r" $\1 ", sql), read="postgres")
    except (SqlglotError, ValueError, RecursionError) as exc:
        if _mentions_tenant_table(sql):
            return _refused(f"SQL does not parse, so its tenant scope cannot be proven: {exc}")
        return ScopeAnalysis()
    statements = [cast("exp.Expression", s) for s in parsed if s is not None]
    if len(statements) > 1:
        return _refused("more than one statement in one call cannot be analysed")
    if not statements:
        return ScopeAnalysis()
    checker = _Checker()
    checker.check(statements[0])
    return ScopeAnalysis(
        violations=tuple(checker.violations),
        tenant_params=frozenset(checker.params),
        touches_tenant_tables=checker.touches,
        tables=frozenset(
            table_key(table) for table in statements[0].find_all(exp.Table) if table.db
        ),
    )


def _refused(reason: str) -> ScopeAnalysis:
    return ScopeAnalysis(violations=(reason,), touches_tenant_tables=True)


_TABLE_MENTION = re.compile(
    r"\b(?:from|join|into|update|table)\s+(?:only\s+)?([\w\"]+(?:\s*\.\s*[\w\"]+)?)",
    re.IGNORECASE,
)
_NOT_RELATIONS = frozenset({"select", "lateral", "unnest", "jsonb_to_recordset", "generate_series"})


def _mentions_tenant_table(sql: str) -> bool:
    for match in _TABLE_MENTION.finditer(sql):
        name = match.group(1).replace('"', "").replace(" ", "").lower()
        if name not in _NOT_RELATIONS and (is_tenant_table(name) or name in MEMBER_TABLES):
            return True
    return False


# ---------------------------------------------------------------------------
# Model


@dataclass(eq=False)
class _Source:
    """One tenant-table (or directory) reference inside a query block."""

    key: str
    alias: str
    column: str
    block: _Block
    member: bool = False
    nullable: bool = False
    anchored: bool = False
    #: anchored by ``tenant_id = $n OR tenant_id IS NULL``: rows may be shared
    may_be_shared: bool = False
    #: the column that must name the entity (:data:`ENTITY_COLUMNS`), and whether it does
    entity_column: str = ""
    has_entity: bool = False


@dataclass(eq=False)
class _Block:
    """A ``SELECT``/``UPDATE``/``DELETE`` and the FROM items it can see."""

    node: exp.Expression
    parent: _Block | None
    sources: dict[str, _Source] = field(default_factory=dict)
    #: every alias visible as a FROM item here (tenant or not), for resolution
    aliases: set[str] = field(default_factory=set)
    #: a positive EXISTS / IN that is a top-level conjunct of the parent WHERE
    anchors_parent: bool = False
    #: every JOIN of the block, nested (parenthesized) joins flattened in
    steps: list[_JoinStep] = field(default_factory=list)


@dataclass(eq=False)
class _JoinStep:
    """One JOIN: its FROM items before and after, and those its ON may anchor."""

    join: exp.Expression
    before: list[exp.Expression]
    joined: list[exp.Expression]
    anchorable: list[exp.Expression]


@dataclass(frozen=True)
class _Context:
    """Where a condition sits: its block, whether it is the WHERE, what it may anchor."""

    block: _Block
    in_where: bool
    anchorable: frozenset[int]

    def may_anchor(self, source: _Source) -> bool:
        if source.block is self.block:
            return id(source) in self.anchorable
        return self.in_where and self.block.anchors_parent and source.block is self.block.parent


# ---------------------------------------------------------------------------
# The checker


class _Checker:
    def __init__(self) -> None:
        self.violations: list[str] = []
        self.params: set[int] = set()
        self.touches = False
        self.blocks: dict[int, _Block] = {}
        self.edges: list[tuple[_Source, _Source]] = []
        self.entity_edges: list[tuple[_Source, _Source]] = []
        #: ids of the SELECTs that are the source of one entity's records
        self.entity_selects: set[int] = set()
        #: ids of the table nodes registered as block sources
        self.registered: set[int] = set()

    def check(self, statement: exp.Expression) -> None:
        if isinstance(statement, exp.Command):
            self.touches = True
            self.violations.append(
                f"{str(statement.this).upper()} statement cannot be analysed for tenant scope"
            )
            return
        cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
        relations = [
            t
            for t in statement.find_all(exp.Table)
            if _is_relation(t) and table_key(t) not in cte_names
        ]
        tenant_refs = [
            t for t in relations if is_tenant_table(table_key(t)) or table_key(t) in MEMBER_TABLES
        ]
        calls = list(_function_calls(statement))
        if not tenant_refs and not calls:
            return
        self.touches = True
        if not isinstance(statement, _QUERY_TYPES):
            names = sorted({table_key(t) for t in tenant_refs})
            self.violations.append(
                f"{type(statement).__name__} statement on {names} cannot be proven tenant-scoped"
            )
            return
        if any(isinstance(s, exp.Select) and s.args.get("into") for s in statement.walk()):
            self.violations.append("a select into a new table cannot be proven tenant-scoped")
            return
        self._build(statement, cte_names)
        self._report_unregistered(tenant_refs, statement)
        self._check_custom_casts(statement)
        self._anchor_all()
        self._propagate()
        self._report_unanchored()
        for insert in statement.find_all(exp.Insert):
            self._check_insert(insert, cte_names)
        for update in statement.find_all(exp.Update):
            self._check_set(update.this, update.expressions)
        for node in calls:
            self._check_function(node)

    # -- custom values -----------------------------------------------------

    def _check_custom_casts(self, statement: exp.Expression) -> None:
        """Refuse a cast of a custom value that other tenants' rows could reach.

        Only ``CASE WHEN <same table>.tenant_id = $n THEN`` keeps it from them.
        """
        for name in statement.find_all(exp.Identifier):
            column = name.parent
            if name.name.lower() != "custom" or not isinstance(column, _CUSTOM_COLUMN):
                continue
            table = column.table if isinstance(column, exp.Column) else ""
            cast_to: str | None = None
            is_value = True
            node: Any = column
            while (parent := node.parent) is not None and not isinstance(parent, _BLOCK_TYPES):
                if isinstance(parent, exp.If) and parent.args.get("true") is node:
                    number = _tenant_parameter(parent.this, table)
                    if number is not None:
                        self.params.add(number)
                        cast_to = None
                        break
                if is_value and cast_to is None:
                    cast_to = _cast_target(parent)
                is_value = is_value and not _only_tells_about(parent, node)
                node = parent
            if cast_to is not None:
                self.violations.append(
                    f"a custom value is cast to {cast_to} in every tenant's rows:"
                    " build it with erp_core.custom_values"
                )

    # -- blocks ------------------------------------------------------------

    def _build(self, statement: exp.Expression, cte_names: set[str]) -> None:
        for node in statement.walk():
            if isinstance(node, _BLOCK_TYPES):
                self._block(node)
        for block in list(self.blocks.values()):
            items, block.steps = _plan_from(block.node)
            for item, nullable in items:
                self._register(block, item, cte_names, nullable=nullable)
        for block in self.blocks.values():
            if id(block.node) in self.entity_selects:
                block.sources.clear()  # its table counts in the block around it
            block.anchors_parent = _is_positive_subquery(block)

    def _block(self, node: exp.Expression) -> _Block:
        existing = self.blocks.get(id(node))
        if existing is not None:
            return existing
        owner = _enclosing_block(node)
        parent = self._block(owner) if owner is not None else None
        created = _Block(node=node, parent=parent)
        self.blocks[id(node)] = created
        return created

    def _register(
        self, block: _Block, item: exp.Expression, cte_names: set[str], *, nullable: bool
    ) -> None:
        alias = item.alias_or_name.lower()
        if alias:
            block.aliases.add(alias)
        if isinstance(item, exp.Subquery) and alias:
            self._register_entity_source(block, item, cte_names, nullable=nullable)
            return
        if not isinstance(item, exp.Table) or not _is_relation(item):
            return
        key = table_key(item)
        if key in cte_names:
            return
        if key in MEMBER_TABLES:
            block.sources[alias] = _Source(
                key, alias, MEMBER_TABLES[key], block, member=True, nullable=nullable
            )
        elif is_tenant_table(key):
            block.sources[alias] = _Source(
                key,
                alias,
                _tenant_key_column(key),
                block,
                nullable=nullable,
                entity_column=entity_column(key) or "",
            )
        self.registered.add(id(item))

    def _register_entity_source(
        self, block: _Block, item: exp.Subquery, cte_names: set[str], *, nullable: bool
    ) -> None:
        """``(SELECT * FROM core.record WHERE entity_id = ...) AS alias`` as a source of ``block``.

        Its conditions are at most the entity and the tenant, so what is true of
        its rows outside is true inside.
        """
        found = _entity_source(item)
        if found is None:
            return
        table, tenant_param = found
        key, alias = table_key(table), item.alias_or_name.lower()
        if key in cte_names:
            return
        self.entity_selects.add(id(item.this))
        self.registered.add(id(table))
        block.sources[alias] = _Source(
            key,
            alias,
            _tenant_key_column(key),
            block,
            nullable=nullable,
            anchored=tenant_param is not None,
            entity_column=ENTITY_COLUMNS[key],
            has_entity=True,
        )
        if tenant_param is not None:
            self.params.add(tenant_param)

    def _report_unregistered(self, tenant_refs: list[exp.Table], statement: exp.Expression) -> None:
        """Fail closed: a tenant table that is not a FROM item of any block is unproven."""
        targets = {id(_insert_target(i)) for i in statement.find_all(exp.Insert)}
        self.violations.extend(
            f"{table_key(t)} sits where the analysis cannot follow it (not a FROM item)"
            for t in tenant_refs
            if id(t) not in self.registered
            and id(t) not in targets
            and not isinstance(t.parent, exp.Lock)  # FOR UPDATE OF <alias>
        )

    # -- anchors -----------------------------------------------------------

    def _anchor_all(self) -> None:
        for block in self.blocks.values():
            where = block.node.args.get("where")
            if where is not None:
                everything = frozenset(id(s) for s in block.sources.values())
                context = _Context(block, in_where=True, anchorable=everything)
                for conjunct in _conjuncts(where.this):
                    self._anchor(context, conjunct)
            self._anchor_joins(block)

    def _anchor_joins(self, block: _Block) -> None:
        for step in block.steps:
            allowed = _sources_of(block, step.anchorable)
            context = _Context(block, in_where=False, anchorable=frozenset(id(s) for s in allowed))
            on = step.join.args.get("on")
            if on is not None:
                for conjunct in _conjuncts(on):
                    self._anchor(context, conjunct)
            using = step.join.args.get("using") or []
            if any(_ident(u) == _DEFAULT_KEY for u in using):
                for joined in _sources_of(block, step.joined):
                    for other in _sources_of(block, step.before):
                        self._edge(context, joined, other)
                        self._edge(context, other, joined)

    def _anchor(self, context: _Context, conjunct: exp.Expression) -> None:
        if isinstance(conjunct, exp.Or):
            self._anchor_or(context, conjunct)
        elif isinstance(conjunct, exp.EQ):
            left, right = _unwrap(conjunct.this), _unwrap(conjunct.expression)
            self._anchor_eq(context, left, right)
            self._anchor_eq(context, right, left)

    def _name_entity(
        self, context: _Context, column: exp.Expression, other: exp.Expression
    ) -> None:
        """``<source>.entity_id = <a value from outside, or another source's entity>``."""
        source = self._resolve_entity(context.block, column)
        if source is None or not context.may_anchor(source):
            return
        value = _unwrap(other.this) if isinstance(other, exp.Any) else other
        if _param_number(value) is not None or isinstance(value, exp.Literal):
            source.has_entity = True
            return
        peer = self._resolve_entity(context.block, other)
        if peer is not None and not (
            source.block is peer.block and peer.nullable and not source.nullable
        ):
            self.entity_edges.append((source, peer))

    def _anchor_eq(self, context: _Context, column: exp.Expression, other: exp.Expression) -> None:
        self._name_entity(context, column, other)
        source = self._resolve_key(context.block, column)
        if source is None:
            return
        param = _param_number(other)
        if param is not None:
            if context.may_anchor(source):
                source.anchored = True
                if not source.member:
                    self.params.add(param)
            return
        if source.member:
            owner = _resolve_owner(context.block, other)
            if owner is not None and not owner.member:
                self._edge(context, source, owner)
            return
        peer = self._resolve_key(context.block, other)
        if peer is not None and not peer.member:
            self._edge(context, source, peer)

    def _edge(self, context: _Context, dependent: _Source, anchor: _Source) -> None:
        """Record that ``anchor`` anchors ``dependent``, when the rules allow it."""
        if not context.may_anchor(dependent):
            return
        same_block = dependent.block is anchor.block
        if same_block and anchor.nullable and not dependent.nullable:
            return  # never anchor a preserved side from a nullable one
        self.edges.append((dependent, anchor))

    def _anchor_or(self, context: _Context, disjunction: exp.Or) -> None:
        """``(t.tenant_id = $1 OR t.tenant_id IS NULL)`` anchors ``t``."""
        anchored: _Source | None = None
        params: set[int] = set()
        shared = False
        for branch in _disjuncts(disjunction):
            found = self._or_branch(context.block, _unwrap(branch))
            if found is None or (anchored is not None and found[0] is not anchored):
                return
            anchored = found[0]
            if found[1] is not None:
                params.add(found[1])
            else:
                shared = True
        if anchored is not None and params and context.may_anchor(anchored):
            anchored.anchored = True
            anchored.may_be_shared = anchored.may_be_shared or shared
            if not anchored.member:
                self.params.update(params)

    def _or_branch(
        self, block: _Block, branch: exp.Expression
    ) -> tuple[_Source, int | None] | None:
        if isinstance(branch, exp.Is) and isinstance(_unwrap(branch.expression), exp.Null):
            source = self._resolve_key(block, _unwrap(branch.this))
            # Shared (tenant-less) rows may be read, never changed by a tenant.
            if (
                source is None
                or source.key not in NULLABLE_TENANT_TABLES
                or source.nullable
                or not isinstance(source.block.node, exp.Select)
            ):
                return None
            return source, None
        if isinstance(branch, exp.EQ):
            left, right = _unwrap(branch.this), _unwrap(branch.expression)
            for column, value in ((left, right), (right, left)):
                source, param = self._resolve_key(block, column), _param_number(value)
                if source is not None and param is not None:
                    return source, param
        return None

    @classmethod
    def _resolve_key(cls, block: _Block, node: exp.Expression) -> _Source | None:
        """The source whose tenant key ``node`` (a column) names."""
        return cls._resolve(block, node, lambda source: source.column)

    @classmethod
    def _resolve_entity(cls, block: _Block, node: exp.Expression) -> _Source | None:
        """The source whose entity ``node`` (a column) names."""
        return cls._resolve(block, node, lambda source: source.entity_column)

    @staticmethod
    def _resolve(
        block: _Block, node: exp.Expression, column_of: Callable[[_Source], str]
    ) -> _Source | None:
        if not isinstance(node, exp.Column):
            return None
        column = node.name.lower()
        qualifier = node.table.lower() if node.table else ""
        current: _Block | None = block
        while current is not None:
            if qualifier and qualifier in current.aliases:
                source = current.sources.get(qualifier)
                return source if source is not None and column_of(source) == column else None
            if not qualifier:
                # Postgres resolves an unqualified column in the innermost
                # block with a FROM item; two candidates would be ambiguous.
                candidates = [s for s in current.sources.values() if column_of(s) == column]
                if len(candidates) == 1:
                    return candidates[0]
                if candidates or current.aliases:
                    return None
            current = current.parent
        return None

    def _propagate(self) -> None:
        changed = True
        while changed:
            changed = False
            for dependent, anchor in self.edges:
                if anchor.anchored and not dependent.anchored:
                    dependent.anchored = True
                    changed = True
            for dependent, peer in self.entity_edges:
                if peer.has_entity and not dependent.has_entity:
                    dependent.has_entity = True
                    changed = True

    def _report_unanchored(self) -> None:
        for block in self.blocks.values():
            self.violations.extend(
                f"{source.key} (as {source.alias}) has no tenant predicate "
                f"({source.alias}.{source.column} = $n)"
                for source in block.sources.values()
                if not source.anchored
            )
            self.violations.extend(
                f"{source.key} (as {source.alias}) holds the records of many entities and does "
                f"not say of which ({source.alias}.{source.entity_column} = $n)"
                for source in block.sources.values()
                if source.entity_column and not source.has_entity
            )

    # -- writes ------------------------------------------------------------

    def _check_insert(self, insert: exp.Insert, cte_names: set[str]) -> None:
        target = insert.this
        columns: list[str] = []
        if isinstance(target, exp.Schema):
            columns = [_ident(c) for c in target.expressions]
            target = target.this
        if not isinstance(target, exp.Table):
            return
        key = table_key(target)
        if key in cte_names or not is_tenant_table(key):
            return
        tenant_column = _tenant_key_column(key)
        if tenant_column not in columns:
            self.violations.append(f"{key}: the INSERT does not set {tenant_column} explicitly")
            return
        if not self._insert_source_scoped(insert.expression, columns.index(tenant_column)):
            self.violations.append(
                f"{key}: the INSERT must take {tenant_column} from a $n parameter "
                "or an anchored tenant column of its own SELECT"
            )
        of_entity = entity_column(key)
        if of_entity is not None and of_entity not in columns:
            self.violations.append(f"{key}: the INSERT does not set {of_entity} explicitly")
        conflict = insert.args.get("conflict")
        if conflict is not None:
            self._check_conflict(key, tenant_column, conflict)

    def _insert_source_scoped(self, source: exp.Expression | None, position: int) -> bool:
        if isinstance(source, exp.Values):
            return self._values_scoped(source, position)
        while isinstance(source, exp.Subquery):
            source = source.this
        if not isinstance(source, exp.Select) or position >= len(source.expressions):
            return False
        value = _unwrap(source.expressions[position])
        if isinstance(value, exp.Alias):
            value = _unwrap(value.this)
        param = _param_number(value)
        if param is not None:
            self.params.add(param)
            return True
        block = self.blocks.get(id(source))
        peer = self._resolve_key(block, value) if block is not None else None
        return (
            peer is not None
            and peer.block is block
            and peer.anchored
            and not peer.member
            and not peer.nullable  # an outer-joined tenant column may be NULL
            and not peer.may_be_shared  # an IS NULL branch admits tenant-less rows
        )

    def _values_scoped(self, values: exp.Values, position: int) -> bool:
        for row in values.expressions:
            items = row.expressions if isinstance(row, exp.Tuple) else [row]
            param = _param_number(_unwrap(items[position])) if position < len(items) else None
            if param is None:
                return False
            self.params.add(param)
        return True

    def _check_conflict(self, key: str, tenant_column: str, conflict: exp.Expression) -> None:
        action = str(conflict.args.get("action") or "").upper()
        if "UPDATE" not in action:
            return
        conflict_columns = {
            _ident(_unwrap(k.this if isinstance(k, exp.Ordered) else k))
            for k in conflict.args.get("conflict_keys") or []
        }
        if tenant_column not in conflict_columns and not self._update_anchored(
            key, tenant_column, conflict
        ):
            self.violations.append(
                f"{key}: ON CONFLICT ... DO UPDATE must name its conflict columns, "
                f"including {tenant_column}, or update only WHERE {tenant_column} = $n"
            )
        of_entity = entity_column(key)
        if of_entity is not None and of_entity not in conflict_columns:
            self.violations.append(
                f"{key}: ON CONFLICT ... DO UPDATE must have {of_entity} among its"
                " conflict columns, or it can change a record of another entity"
            )
        self._check_set(None, conflict.expressions, key=key)

    def _update_anchored(self, key: str, tenant_column: str, conflict: exp.Expression) -> bool:
        """``DO UPDATE ... WHERE <table>.<tenant column> = $n`` (a conjunct) anchors it.

        A conflict target without the tenant column may hit another tenant's
        row; the ``WHERE`` then skips the update, so only the tenant's own
        row changes.
        """
        where = conflict.args.get("where")
        if not isinstance(where, exp.Where):
            return False
        schema, _, relation = key.rpartition(".")
        for conjunct in _conjuncts(where.this):
            if not isinstance(conjunct, exp.EQ):
                continue
            for column, value in (
                (conjunct.this, conjunct.expression),
                (conjunct.expression, conjunct.this),
            ):
                param = _param_number(_unwrap(value))
                target = _unwrap(column)
                if (
                    param is not None
                    and isinstance(target, exp.Column)
                    and _ident(target) == tenant_column
                    and target.table.lower() in ("", relation)
                    and target.db.lower() in ("", schema)
                ):
                    self.params.add(param)
                    return True
        return False

    def _check_set(
        self, target: exp.Expression | None, assignments: Iterable[exp.Expression], *, key: str = ""
    ) -> None:
        """``SET <tenant column> = ...`` must assign a ``$n`` bound to the tenant."""
        if isinstance(target, exp.Table):
            key = table_key(target)
        if not key or not is_tenant_table(key):
            return
        tenant_column = _tenant_key_column(key)
        for assignment in assignments:
            if not isinstance(assignment, exp.EQ):
                continue
            target = assignment.this
            self._refuse_other_entity(key, target)
            if isinstance(target, exp.Paren):
                target = exp.Tuple(expressions=[target.this])  # SET (tenant_id) = ...
            if isinstance(target, exp.Tuple):
                self._check_tuple_set(key, tenant_column, target, assignment.expression)
            elif _ident(target) == tenant_column:
                self._require_param(key, tenant_column, assignment.expression)

    def _refuse_other_entity(self, key: str, target: exp.Expression) -> None:
        """A record never becomes one of another entity."""
        names = target.expressions if isinstance(target, exp.Tuple) else [_unwrap(target)]
        if ENTITY_COLUMNS.get(key) in [_ident(name) for name in names]:
            self.violations.append(f"{key}: SET {ENTITY_COLUMNS[key]} moves a record")

    def _check_tuple_set(
        self, key: str, tenant_column: str, target: exp.Tuple, value: exp.Expression
    ) -> None:
        """``SET (a, tenant_id) = (x, $n)``: the tenant position must be ``$n``."""
        names = [_ident(c) for c in target.expressions]
        if tenant_column not in names:
            return
        values = _unwrap(value)
        if isinstance(values, exp.Anonymous) and _call_name(values) == "row":
            values = exp.Tuple(expressions=list(values.expressions))  # ROW($n, ...)
        elif not isinstance(values, (exp.Tuple, exp.Select, exp.Subquery)) and len(names) == 1:
            values = exp.Tuple(expressions=[values])  # SET (tenant_id) = ($n)
        items = values.expressions if isinstance(values, exp.Tuple) else None
        position = names.index(tenant_column)
        if items is None or position >= len(items):
            self.violations.append(
                f"{key}: SET ({', '.join(names)}) must assign {tenant_column} a $n parameter"
            )
            return
        self._require_param(key, tenant_column, items[position])

    def _require_param(self, key: str, tenant_column: str, value: exp.Expression) -> None:
        param = _param_number(_unwrap(value))
        if param is None:
            self.violations.append(f"{key}: SET {tenant_column} must assign a $n parameter")
        else:
            self.params.add(param)

    # -- functions ---------------------------------------------------------

    def _check_function(self, node: exp.Anonymous) -> None:
        """Registry rules for a function call, wherever it appears in the statement."""
        key = _function_key(node)
        schema, _, name = key.rpartition(".")
        if name in STRING_SQL_FUNCTIONS:
            self.violations.append(f"{key}() runs SQL from a string the analysis cannot see")
            return
        index = tenant_function_arg(key)
        if index is not None:
            arguments = node.expressions
            param = _param_number(_unwrap(arguments[index])) if index < len(arguments) else None
            if param is None:
                self.violations.append(f"{key}() must receive the tenant id as a $n parameter")
            else:
                self.params.add(param)
            return
        if not schema and _is_tenant_function_name(name):
            self.violations.append(
                f"{name}() must be called schema-qualified so the registry can check it"
            )
            return
        if schema and key not in GLOBAL_FUNCTIONS and not _global_schema(schema):
            self.violations.append(
                f"{key}() is not a registered tenant or global function, so its tenant "
                "scope cannot be proven (a module declares its tenant functions with "
                "erp_core.data.register_tenant_function)"
            )


# ---------------------------------------------------------------------------
# Helpers


def _is_relation(table: exp.Table) -> bool:
    # ``FROM unnest(...)`` and friends parse as a Table wrapping a function.
    return isinstance(table.this, exp.Identifier)


def _base_items(node: exp.Expression) -> list[exp.Expression]:
    """The FROM items a block starts with (before its JOINs)."""
    if isinstance(node, exp.Update):
        return [node.this, *_from_expressions(node.args.get("from_"))]
    if isinstance(node, exp.Delete):
        return [node.this, *(node.args.get("using") or [])]
    return _from_expressions(node.args.get("from_"))


def _from_expressions(from_: exp.Expression | None) -> list[exp.Expression]:
    if from_ is None or from_.this is None:
        return []
    return [from_.this, *(from_.expressions or [])]


def _join_side(join: exp.Expression) -> str:
    return str(join.args.get("side") or "").upper()


def _plan_from(
    node: exp.Expression,
) -> tuple[list[tuple[exp.Expression, bool]], list[_JoinStep]]:
    """FROM items of a block with final nullability, and its JOIN steps.

    Parenthesized joins (``(b JOIN c ON ...)``, which sqlglot parses as a
    Subquery around a Table carrying its own ``joins``) are flattened into
    the block, so their tables are sources like any other.
    """
    steps: list[_JoinStep] = []
    leaves: list[list[Any]] = []
    for item in _base_items(node):
        leaves.extend(_expand(item, steps))
    for join in node.args.get("joins") or []:
        _apply_join(leaves, join, steps)
    return [(item, bool(flag[0])) for item, flag in leaves], steps


def _is_join_group(node: exp.Expression | None) -> bool:
    if isinstance(node, exp.Subquery) and not node.alias:
        return _is_join_group(node.this)
    return isinstance(node, exp.Table) and bool(node.args.get("joins"))


def _expand(item: exp.Expression, steps: list[_JoinStep]) -> list[list[Any]]:
    """The leaf FROM items of ``item`` (a parenthesized join group expands)."""
    if isinstance(item, exp.Subquery) and not item.alias and _is_join_group(item.this):
        return _expand(item.this, steps)
    group: list[list[Any]] = [[item, [False]]]
    if isinstance(item, exp.Table):
        for join in item.args.get("joins") or []:
            _apply_join(group, join, steps)
    return group


def _apply_join(leaves: list[list[Any]], join: exp.Expression, steps: list[_JoinStep]) -> None:
    side = _join_side(join)
    right = _expand(join.this, steps)
    if side in {"RIGHT", "FULL"}:
        for leaf in leaves:
            leaf[1][0] = True
    if side in {"LEFT", "FULL"}:
        for leaf in right:
            leaf[1][0] = True
    before = [leaf[0] for leaf in leaves]
    joined = [leaf[0] for leaf in right]
    # What an ON clause may anchor: only the side the join does not preserve.
    if side == "LEFT":
        anchorable = joined
    elif side == "RIGHT":
        anchorable = before
    elif side == "FULL":
        anchorable = []
    else:
        anchorable = before + joined
    steps.append(_JoinStep(join, before, joined, anchorable))
    leaves.extend(right)


def _sources_of(block: _Block, items: list[exp.Expression]) -> list[_Source]:
    return [s for item in items if (s := _source_of(block, item)) is not None]


def _source_of(block: _Block, item: exp.Expression) -> _Source | None:
    if isinstance(item, exp.Subquery) or (isinstance(item, exp.Table) and _is_relation(item)):
        return block.sources.get(item.alias_or_name.lower())
    return None


#: What the SELECT of an entity's source may consist of.
_SOURCE_CLAUSES = frozenset({"expressions", "from_", "where"})


def _entity_source(item: exp.Subquery) -> tuple[exp.Table, int | None] | None:
    """The table of ``(SELECT * FROM core.record WHERE entity_id = ...)``, if ``item`` is one.

    And the ``$n`` of the tenant, when the source names it too.
    """
    table = _whole_table(item.this)
    if table is None or item.args.get("joins"):
        return None
    given: dict[str, exp.Expression] = {}
    for conjunct in _conjuncts(item.this.args["where"].this):
        if not isinstance(conjunct, exp.EQ):
            return None
        column = _unwrap(conjunct.this)
        if not isinstance(column, exp.Column):
            return None
        given[_ident(column)] = _unwrap(conjunct.expression)
    entity = given.pop(ENTITY_COLUMNS[table_key(table)], None)
    tenant = _param_number(given.pop(_DEFAULT_KEY, None))
    named = _param_number(entity) is not None or isinstance(entity, exp.Literal)
    return (table, tenant) if named and not given else None


def _whole_table(select: exp.Expression) -> exp.Table | None:
    """The table that a plain ``SELECT ... FROM <shared table> WHERE ...`` reads.

    Every row is one of the table's, with its own ``tenant_id``: so whoever
    compares that column outside confines the table itself.
    """
    if not isinstance(select, exp.Select):
        return None
    if {name for name, value in select.args.items() if value} != _SOURCE_CLAUSES:
        return None
    items = _from_expressions(select.args["from_"])
    if (
        _keeps_the_tenant(select.expressions)
        and len(items) == 1
        and isinstance(items[0], exp.Table)
    ):
        table = items[0]
        return table if table_key(table) in ENTITY_COLUMNS and not table.args.get("joins") else None
    return None


#: What makes a row out of something else than one row of the table.
_NOT_FROM_ONE_ROW = (exp.Query, exp.AggFunc, exp.Window, exp.UDTF, exp.Unnest, exp.Anonymous)


def _keeps_the_tenant(selected: Sequence[exp.Expression]) -> bool:
    """Whether a select list gives each row's own ``tenant_id``, and one row per row."""
    if len(selected) == 1 and isinstance(selected[0], exp.Star):
        return True
    names = [item.alias_or_name.lower() for item in selected if not isinstance(item, exp.Star)]
    own = [item for item in selected if isinstance(item, exp.Column) and item.name == _DEFAULT_KEY]
    return (
        len(own) == names.count(_DEFAULT_KEY) == 1
        and len(names) == len(selected)
        and not any(item.find(*_NOT_FROM_ONE_ROW) for item in selected)
    )


def _insert_target(insert: exp.Insert) -> exp.Expression:
    target: exp.Expression = insert.this
    return cast("exp.Expression", target.this) if isinstance(target, exp.Schema) else target


def _resolve_owner(block: _Block, node: exp.Expression) -> _Source | None:
    """The tenant source a qualified column (any column) belongs to."""
    if not isinstance(node, exp.Column) or not node.table:
        return None
    qualifier = node.table.lower()
    current: _Block | None = block
    while current is not None:
        if qualifier in current.aliases:
            return current.sources.get(qualifier)
        current = current.parent
    return None


def _enclosing_block(node: exp.Expression) -> exp.Expression | None:
    parent = node.parent
    while parent is not None and not isinstance(parent, _BLOCK_TYPES):
        parent = parent.parent
    return parent


def _is_positive_subquery(block: _Block) -> bool:
    """A positive EXISTS / IN that is a top-level conjunct of the parent's WHERE."""
    if block.parent is None or not isinstance(block.node, exp.Select):
        return False
    if _aggregates(block.node):
        return False  # an aggregate returns a row even when its WHERE matches none
    wrapper: exp.Expression = block.node
    predicate = wrapper.parent
    if isinstance(predicate, exp.Subquery):
        wrapper, predicate = predicate, predicate.parent
    is_exists = isinstance(predicate, exp.Exists)
    is_in = isinstance(predicate, exp.In) and predicate.args.get("query") is wrapper
    if predicate is None or not (is_exists or is_in):
        return False
    if _enclosing_block(cast("exp.Expression", predicate)) is not block.parent.node:
        return False
    where = block.parent.node.args.get("where")
    return where is not None and any(c is predicate for c in _conjuncts(where.this))


#: SELECT clauses that are evaluated after the WHERE (where an aggregate or a
#: call that may be one can turn "no row" into "one row").
_POST_WHERE_CLAUSES = ("expressions", "order", "distinct", "windows", "having", "group", "qualify")


def _aggregates(select: exp.Select) -> bool:
    """Whether a SELECT may aggregate (fail closed).

    GROUP BY or HAVING, or any aggregate *or unknown* function call in the
    clauses evaluated after the WHERE (select list, ORDER BY, DISTINCT ON,
    WINDOW, HAVING, GROUP BY). Nested subqueries are their own blocks and
    are not walked; FROM and WHERE cannot turn "no row" into a row.
    """
    if select.args.get("group") is not None or select.args.get("having") is not None:
        return True
    for clause in _POST_WHERE_CLAUSES:
        value = select.args.get(clause)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, exp.Expression) and _calls_function(item):
                return True
    return False


def _calls_function(node: exp.Expression) -> bool:
    """An aggregate or unknown function call under ``node``, not inside a subquery."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, (exp.AggFunc, exp.Anonymous)):
            return True
        for child in current.iter_expressions():
            if not isinstance(child, (exp.Select, exp.Subquery, exp.SetOperation)):
                stack.append(child)
    return False


def _function_calls(statement: exp.Expression) -> Iterator[exp.Anonymous]:
    """Calls the registries govern: schema-qualified, string-SQL or tenant-named functions."""
    for node in statement.find_all(exp.Anonymous):
        key = _function_key(node)
        name = key.rpartition(".")[2]
        if "." in key or name in STRING_SQL_FUNCTIONS or _is_tenant_function_name(name):
            yield node


def _is_tenant_function_name(name: str) -> bool:
    """Whether a bare name is the name part of a kernel or module tenant function."""
    return any(
        key.rpartition(".")[2] == name for key in (*TENANT_FUNCTIONS, *_registered_functions)
    )


def _global_schema(schema: str) -> bool:
    # pg_temp holds session-created functions, which can read anything.
    return schema in GLOBAL_SCHEMAS or (schema.startswith("pg_") and schema != "pg_temp")


def _function_key(node: exp.Anonymous) -> str:
    """``schema.name`` of a call, unquoted and lower-cased (bare ``name`` if unqualified)."""
    name = _ident(node.this) if isinstance(node.this, exp.Expression) else str(node.this).lower()
    parent = node.parent
    if isinstance(parent, exp.Dot) and parent.expression is node:
        return f"{_ident(parent.this)}.{name}"
    if isinstance(parent, exp.Table) and parent.this is node and parent.db:
        return f"{parent.db.lower()}.{name}"
    return name


def _call_name(node: exp.Anonymous) -> str:
    """The unquoted, lower-cased name of a call (without its schema)."""
    return _ident(node.this) if isinstance(node.this, exp.Expression) else str(node.this).lower()


def _ident(node: exp.Expression) -> str:
    if isinstance(node, exp.Identifier):
        return str(node.this).lower()
    return node.name.lower()


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, (exp.Cast, exp.Paren)):
        node = node.this
    return node


def _param_number(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Parameter):
        inner = node.this
        if isinstance(inner, exp.Literal) and not inner.is_string:
            try:
                return int(inner.this)
            except ValueError:
                return None
    return None


def _cast_target(node: exp.Expression) -> str | None:
    """The type ``node`` casts its operand to, if a value could fail that."""
    if isinstance(node, exp.Cast) and not node.is_type(*_SAFE_CASTS):
        return str(node.args["to"].sql("postgres"))
    if isinstance(node, exp.Anonymous) and _call_name(node) in _RECORD_FUNCTIONS:
        return "a record"
    return None


def _only_tells_about(node: exp.Expression, operand: exp.Expression) -> bool:
    """Whether ``node`` is a yes, no or number about ``operand`` and not its value."""
    if isinstance(node, (exp.If, exp.Case)):
        return node.this is operand
    if isinstance(node, exp.Anonymous):
        return _call_name(node) in _DESCRIBING_FUNCTIONS
    return isinstance(node, (exp.Predicate, exp.Count, exp.Length))


def _tenant_parameter(condition: exp.Expression, table: str) -> int | None:
    """``n`` when ``condition`` is ``<table>.tenant_id = $n``."""
    condition = _unwrap(condition)
    if not isinstance(condition, exp.EQ):
        return None
    owner = _unwrap(condition.this)
    if not isinstance(owner, exp.Column) or owner.name.lower() != "tenant_id":
        return None
    if owner.table.lower() != table.lower():
        return None
    return _param_number(_unwrap(condition.expression))


def _conjuncts(node: exp.Expression) -> Iterator[exp.Expression]:
    node = cast("exp.Expression", node.unnest()) if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.And):
        yield from _conjuncts(node.this)
        yield from _conjuncts(node.expression)
    else:
        yield node


def _disjuncts(node: exp.Expression) -> Iterator[exp.Expression]:
    node = cast("exp.Expression", node.unnest()) if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.Or):
        yield from _disjuncts(node.this)
        yield from _disjuncts(node.expression)
    else:
        yield node
