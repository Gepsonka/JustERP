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
  (tenant_id)`` is an edge under the same rule.
- No edge anchors a preserved source from a nullable (outer-joined) one.
- An ``OR`` anchors only when every branch is ``alias.tenant_id = $n`` of the
  same source, or ``alias.tenant_id IS NULL`` on a table whose shared rows
  carry no tenant (:data:`NULLABLE_TENANT_TABLES`) that is not outer-joined.
- A subquery anchors its own sources; an edge may take its anchor from an
  enclosing block (``b.tenant_id = a.tenant_id`` with ``a`` anchored
  outside). The only way an inner block anchors an *outer* source is a
  positive ``EXISTS (...)`` or ``x IN (...)`` that is itself a top-level
  ``AND`` conjunct of the outer ``WHERE``, with the anchor in the inner
  ``WHERE``. ``NOT EXISTS``, ``NOT IN``, ``OR``-ed or ``CASE``-wrapped
  subqueries, scalar subqueries, ``LATERAL`` and ``SET`` subqueries anchor
  nothing outside themselves.

Writes:

- ``INSERT`` lists the tenant column and feeds it from ``$n`` (``VALUES``) or
  from ``$n`` / an anchored tenant column of its own ``SELECT``.
- ``SET tenant_id = ...`` (``UPDATE`` or ``ON CONFLICT DO UPDATE``) must be
  ``$n``, so the runtime guard checks the value.
- ``ON CONFLICT ... DO UPDATE`` must name its conflict columns, including the
  tenant column.

``core."user"`` (:data:`MEMBER_TABLES`) is shared by all tenants: it is
reached by ``u.id = $n`` or by an edge to an anchored tenant table.
``core.tenant`` is keyed by ``id`` (:data:`TENANT_KEY_COLUMNS`). Functions
that take a tenant id (:data:`TENANT_FUNCTIONS`) must receive it as ``$n``;
any other schema-qualified table function is refused. A table is a tenant
table unless it is listed in :data:`GLOBAL_TABLES` or lives in
:data:`GLOBAL_SCHEMAS`; unknown names (including dynamic table names) are
tenant tables, so a typo fails closed. A CTE name is not a table.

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
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

__all__ = [
    "GLOBAL_SCHEMAS",
    "GLOBAL_TABLES",
    "MEMBER_TABLES",
    "NULLABLE_TENANT_TABLES",
    "TENANT_FUNCTIONS",
    "TENANT_KEY_COLUMNS",
    "ScopeAnalysis",
    "analyze",
    "is_tenant_table",
    "table_key",
]

#: Relations that carry no ``tenant_id`` column: platform-wide metadata,
#: identity (sidecar-owned), queues and the platform registry. Everything
#: else is a tenant table. ``erp_core`` tests compare this list with the
#: live catalogue, so it cannot drift from the migrations.
GLOBAL_TABLES: frozenset[str] = frozenset(
    {
        "core.platform_admin",
        "core.platform_job",
        "identity.account",
        "identity.jwks",
        "identity.rate_limit",
        "identity.session",
        "identity.user",
        "identity.verification",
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

#: The only tenant tables whose ``tenant_id`` is nullable: a NULL tenant marks
#: an engine-wide row every tenant shares (``core.managed_index`` holds the
#: kernel's own indexes next to per-tenant custom-field indexes). Only these
#: may be anchored by ``tenant_id = $n OR tenant_id IS NULL``. A test keeps
#: the set equal to the catalogue.
NULLABLE_TENANT_TABLES: frozenset[str] = frozenset({"core.managed_index"})

#: SQL functions that read one tenant's rows, mapped to the position of
#: their tenant-id argument, which must be a ``$n`` bound to the tenant.
TENANT_FUNCTIONS: dict[str, int] = {
    "core.list_tenant_users": 0,
    "core.my_default_company": 0,
}

_DEFAULT_KEY = "tenant_id"
_PARAM_SPACING = re.compile(r"(?<![\w$])\$(\d+)\b")
_QUERY_TYPES = (exp.Select, exp.SetOperation, exp.Insert, exp.Update, exp.Delete)
_BLOCK_TYPES = (exp.Select, exp.Update, exp.Delete)


@dataclass(frozen=True)
class ScopeAnalysis:
    """Outcome of :func:`analyze` for one SQL text."""

    #: Human-readable reasons the text is not provably tenant-scoped.
    violations: tuple[str, ...] = ()
    #: ``$n`` numbers whose bound value must be the request tenant.
    tenant_params: frozenset[int] = frozenset()
    #: Whether the text names any tenant table (or cannot be analysed).
    touches_tenant_tables: bool = False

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


@lru_cache(maxsize=8192)
def analyze(sql: str) -> ScopeAnalysis:
    """Analyze ``sql`` (cached per text; see the module docstring)."""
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
        tenant_calls = list(_tenant_function_calls(statement))
        if not tenant_refs and not tenant_calls and not _foreign_table_functions(statement):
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
        self.violations.extend(
            f"table function {name}() cannot be proven tenant-scoped"
            for name in _foreign_table_functions(statement)
        )
        self._build(statement, cte_names)
        self._anchor_all()
        self._propagate()
        self._report_unanchored()
        for insert in statement.find_all(exp.Insert):
            self._check_insert(insert, cte_names)
        for update in statement.find_all(exp.Update):
            self._check_set(update.this, update.expressions)
        for node, index in tenant_calls:
            self._check_tenant_call(node, index)

    # -- blocks ------------------------------------------------------------

    def _build(self, statement: exp.Expression, cte_names: set[str]) -> None:
        for node in statement.walk():
            if isinstance(node, _BLOCK_TYPES):
                self._block(node)
        for block in list(self.blocks.values()):
            for item, nullable in self._from_items(block):
                self._register(block, item, cte_names, nullable=nullable)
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

    @staticmethod
    def _from_items(block: _Block) -> list[tuple[exp.Expression, bool]]:
        """FROM items of ``block`` with their final nullability (outer joins)."""
        node = block.node
        items: list[tuple[exp.Expression, list[bool]]] = [
            (item, [False]) for item in _base_items(node)
        ]
        for join in node.args.get("joins") or []:
            side = _join_side(join)
            if side in {"RIGHT", "FULL"}:
                for _item, flag in items:
                    flag[0] = True
            items.append((join.this, [side in {"LEFT", "FULL"}]))
        return [(item, flag[0]) for item, flag in items]

    @staticmethod
    def _register(
        block: _Block, item: exp.Expression, cte_names: set[str], *, nullable: bool
    ) -> None:
        alias = item.alias_or_name.lower()
        if alias:
            block.aliases.add(alias)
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
                key, alias, _tenant_key_column(key), block, nullable=nullable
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
        before = [s for i in _base_items(block.node) if (s := _source_of(block, i))]
        for join in block.node.args.get("joins") or []:
            joined = _source_of(block, join.this)
            joined_list = [joined] if joined is not None else []
            allowed = _join_anchorable(_join_side(join), before, joined_list)
            context = _Context(block, in_where=False, anchorable=frozenset(id(s) for s in allowed))
            on = join.args.get("on")
            if on is not None:
                for conjunct in _conjuncts(on):
                    self._anchor(context, conjunct)
            using = join.args.get("using") or []
            if joined is not None and any(_ident(u) == _DEFAULT_KEY for u in using):
                for other in before:
                    self._edge(context, joined, other)
                    self._edge(context, other, joined)
            before = before + joined_list

    def _anchor(self, context: _Context, conjunct: exp.Expression) -> None:
        if isinstance(conjunct, exp.Or):
            self._anchor_or(context, conjunct)
        elif isinstance(conjunct, exp.EQ):
            left, right = _unwrap(conjunct.this), _unwrap(conjunct.expression)
            self._anchor_eq(context, left, right)
            self._anchor_eq(context, right, left)

    def _anchor_eq(self, context: _Context, column: exp.Expression, other: exp.Expression) -> None:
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
        for branch in _disjuncts(disjunction):
            found = self._or_branch(context.block, _unwrap(branch))
            if found is None or (anchored is not None and found[0] is not anchored):
                return
            anchored = found[0]
            if found[1] is not None:
                params.add(found[1])
        if anchored is not None and params and context.may_anchor(anchored):
            anchored.anchored = True
            if not anchored.member:
                self.params.update(params)

    def _or_branch(
        self, block: _Block, branch: exp.Expression
    ) -> tuple[_Source, int | None] | None:
        if isinstance(branch, exp.Is) and isinstance(_unwrap(branch.expression), exp.Null):
            source = self._resolve_key(block, _unwrap(branch.this))
            if source is None or source.key not in NULLABLE_TENANT_TABLES or source.nullable:
                return None
            return source, None
        if isinstance(branch, exp.EQ):
            left, right = _unwrap(branch.this), _unwrap(branch.expression)
            for column, value in ((left, right), (right, left)):
                source, param = self._resolve_key(block, column), _param_number(value)
                if source is not None and param is not None:
                    return source, param
        return None

    @staticmethod
    def _resolve_key(block: _Block, node: exp.Expression) -> _Source | None:
        """The source whose tenant key ``node`` (a column) names."""
        if not isinstance(node, exp.Column):
            return None
        column = node.name.lower()
        qualifier = node.table.lower() if node.table else ""
        current: _Block | None = block
        while current is not None:
            if qualifier and qualifier in current.aliases:
                source = current.sources.get(qualifier)
                return source if source is not None and source.column == column else None
            if not qualifier:
                # Postgres resolves an unqualified column in the innermost
                # block with a FROM item; two candidates would be ambiguous.
                candidates = [s for s in current.sources.values() if s.column == column]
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

    def _report_unanchored(self) -> None:
        for block in self.blocks.values():
            self.violations.extend(
                f"{source.key} (as {source.alias}) has no tenant predicate "
                f"({source.alias}.{source.column} = $n)"
                for source in block.sources.values()
                if not source.anchored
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
        return peer is not None and peer.block is block and peer.anchored and not peer.member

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
        if tenant_column not in conflict_columns:
            self.violations.append(
                f"{key}: ON CONFLICT ... DO UPDATE must name its conflict columns, "
                f"including {tenant_column}"
            )
        self._check_set(None, conflict.expressions, key=key)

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
            if not isinstance(assignment, exp.EQ) or _ident(assignment.this) != tenant_column:
                continue
            param = _param_number(_unwrap(assignment.expression))
            if param is None:
                self.violations.append(f"{key}: SET {tenant_column} must assign a $n parameter")
            else:
                self.params.add(param)

    # -- functions ---------------------------------------------------------

    def _check_tenant_call(self, node: exp.Anonymous, index: int) -> None:
        arguments = node.expressions
        param = _param_number(_unwrap(arguments[index])) if index < len(arguments) else None
        if param is None:
            self.violations.append(
                f"{_function_key(node)}() must receive the tenant id as a $n parameter"
            )
        else:
            self.params.add(param)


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


def _join_anchorable(side: str, before: list[_Source], joined: list[_Source]) -> list[_Source]:
    """What an ON clause may anchor: only the side the join does not preserve."""
    if side == "LEFT":
        return joined
    if side == "RIGHT":
        return before
    if side == "FULL":
        return []
    return before + joined


def _source_of(block: _Block, item: exp.Expression) -> _Source | None:
    if isinstance(item, exp.Table) and _is_relation(item):
        return block.sources.get(item.alias_or_name.lower())
    return None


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


def _tenant_function_calls(statement: exp.Expression) -> Iterator[tuple[exp.Anonymous, int]]:
    for node in statement.find_all(exp.Anonymous):
        index = TENANT_FUNCTIONS.get(_function_key(node))
        if index is not None:
            yield node, index


def _foreign_table_functions(statement: exp.Expression) -> list[str]:
    """Schema-qualified table functions (``FROM s.fn()``) the analysis cannot see into."""
    names = []
    for table in statement.find_all(exp.Table):
        if isinstance(table.this, exp.Anonymous) and table.db:
            name = f"{table.db.lower()}.{str(table.this.this).lower()}"
            if name not in TENANT_FUNCTIONS and table.db.lower() not in GLOBAL_SCHEMAS:
                names.append(name)
    return names


def _function_key(node: exp.Anonymous) -> str:
    name = str(node.this).lower()
    parent = node.parent
    if isinstance(parent, exp.Dot) and parent.expression is node:
        return f"{parent.this.name.lower()}.{name}"
    if isinstance(parent, exp.Table) and parent.this is node and parent.db:
        return f"{parent.db.lower()}.{name}"
    return name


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
