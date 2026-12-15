"""Static proof that a SQL statement is confined to one tenant (issue #343).

Tenant isolation lives in the engine, not in Postgres row-level security
(``ARCHITECTURE.md`` §6.4). Every statement that touches a tenant table
must therefore carry the tenant predicate itself. :func:`analyze` parses a
statement (Postgres dialect, through ``sqlglot``) and checks that **every
reference to a tenant table is anchored** to the tenant:

- ``SELECT`` / ``UPDATE`` / ``DELETE`` sources: a top-level ``AND``
  conjunct of the ``WHERE`` or ``JOIN ... ON`` of the same query block is
  ``<alias>.tenant_id = $n``, or ``<alias>.tenant_id = <other>.tenant_id``
  where ``<other>`` is itself anchored (also across a correlated
  subquery), or a ``JOIN ... USING (tenant_id)`` to an anchored source.
  An ``OR`` only anchors when every branch does (``tenant_id IS NULL``
  counts as a branch for tables whose shared rows carry no tenant).
- ``INSERT`` targets: the column list names ``tenant_id`` and every row
  feeds it from ``$n`` (or, for ``INSERT ... SELECT``, from ``$n`` or an
  anchored ``tenant_id`` column of the source query).

``core.tenant`` is keyed by ``id`` rather than ``tenant_id``. A table is a
tenant table unless it is listed in :data:`GLOBAL_TABLES` — unknown names
(including dynamic table names) are tenant tables, so a typo fails closed.
A CTE name is not a table. A statement that does not parse, or that is not
a ``SELECT``/``INSERT``/``UPDATE``/``DELETE`` but names a tenant table, is
reported as a violation: it cannot be proven scoped.

The analysis returns the ``$n`` parameter numbers that anchor the
statement, so the runtime guard (:mod:`erp_core.data.connection`) can also
check that every one of them is bound to the transaction's tenant. The CI
guard (``tools/ci/check_tenant_sql.py``) runs the same analysis on every SQL
literal in the Python sources.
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
    "GLOBAL_TABLES",
    "TENANT_KEY_COLUMNS",
    "ScopeAnalysis",
    "analyze",
    "is_tenant_table",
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

_DEFAULT_KEY = "tenant_id"
_PARAM_SPACING = re.compile(r"(?<![\w$])\$(\d+)\b")


@dataclass(frozen=True)
class ScopeAnalysis:
    """Outcome of :func:`analyze` for one SQL text (one or more statements)."""

    #: Human-readable reasons the text is not provably tenant-scoped.
    violations: tuple[str, ...] = ()
    #: ``$n`` numbers whose bound value must be the request tenant.
    tenant_params: frozenset[int] = frozenset()
    #: Whether the text names any tenant table at all.
    touches_tenant_tables: bool = False

    @property
    def ok(self) -> bool:
        """Whether no violation was found."""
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
        statements = sqlglot.parse(_PARAM_SPACING.sub(r" $\1 ", sql), read="postgres")
    except (SqlglotError, ValueError, RecursionError) as exc:
        if _mentions_tenant_table(sql):
            return ScopeAnalysis(
                violations=(f"SQL does not parse, so its tenant scope cannot be proven: {exc}",),
                touches_tenant_tables=True,
            )
        return ScopeAnalysis()
    checker = _Checker()
    for statement in statements:
        if statement is not None:
            checker.check_statement(cast("exp.Expression", statement))
    return ScopeAnalysis(
        violations=tuple(checker.violations),
        tenant_params=frozenset(checker.params),
        touches_tenant_tables=checker.touches,
    )


_TABLE_MENTION = re.compile(
    r"\b(?:from|join|into|update|table)\s+(?:only\s+)?([\w\"]+(?:\s*\.\s*[\w\"]+)?)",
    re.IGNORECASE,
)


def _mentions_tenant_table(sql: str) -> bool:
    for match in _TABLE_MENTION.finditer(sql):
        name = match.group(1).replace('"', "").replace(" ", "").lower()
        if name in {"select", "lateral", "unnest", "jsonb_to_recordset", "generate_series"}:
            continue
        if is_tenant_table(name):
            return True
    return False


# ---------------------------------------------------------------------------
# The checker


_BLOCK_TYPES = (exp.Select, exp.Update, exp.Delete, exp.Insert)


@dataclass
class _Source:
    """One tenant-table reference inside a query block."""

    key: str
    alias: str
    column: str
    anchored: bool = False
    #: a MEMBER_TABLES directory reference rather than tenant data
    member: bool = False


@dataclass
class _Block:
    node: exp.Expression
    parent: _Block | None
    sources: dict[str, _Source] = field(default_factory=dict)
    #: every alias visible as a FROM item here (tenant or not), for resolution
    aliases: set[str] = field(default_factory=set)


class _Checker:
    def __init__(self) -> None:
        self.violations: list[str] = []
        self.params: set[int] = set()
        self.touches = False

    # -- entry -------------------------------------------------------------

    def check_statement(self, statement: exp.Expression) -> None:
        tables = [t for t in statement.find_all(exp.Table) if self._is_relation(t)]
        cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
        tenant_tables = [
            t
            for t in tables
            if table_key(t) not in cte_names
            and (is_tenant_table(table_key(t)) or table_key(t) in MEMBER_TABLES)
        ]
        if not tenant_tables:
            return
        self.touches = True
        if not isinstance(statement, _BLOCK_TYPES):
            names = sorted({table_key(t) for t in tenant_tables})
            self.violations.append(
                f"{type(statement).__name__} statement on tenant table(s) {names} "
                "cannot be proven tenant-scoped"
            )
            return
        blocks = self._build_blocks(statement, cte_names)
        edges = self._collect_anchors(blocks)
        self._propagate(edges)
        for block in blocks.values():
            for source in block.sources.values():
                if not source.anchored:
                    self.violations.append(
                        f"{source.key} (as {source.alias}) has no tenant predicate "
                        f"({source.alias}.{source.column} = $n)"
                    )
        for insert in statement.find_all(exp.Insert):
            self._check_insert(insert, blocks, cte_names)

    # -- blocks and sources ------------------------------------------------

    @staticmethod
    def _is_relation(table: exp.Table) -> bool:
        # ``FROM unnest(...)``/``FROM jsonb_to_recordset(...)`` parse as a
        # Table wrapping a function; those are not relations.
        return isinstance(table.this, exp.Identifier)

    def _block_of(self, node: exp.Expression) -> exp.Expression | None:
        parent = node.parent
        while parent is not None and not isinstance(parent, _BLOCK_TYPES):
            parent = parent.parent
        return parent

    def _build_blocks(self, statement: exp.Expression, cte_names: set[str]) -> dict[int, _Block]:
        blocks: dict[int, _Block] = {}

        def block_for(node: exp.Expression) -> _Block:
            existing = blocks.get(id(node))
            if existing is not None:
                return existing
            parent_node = self._block_of(node)
            parent = block_for(parent_node) if parent_node is not None else None
            created = _Block(node=node, parent=parent)
            blocks[id(node)] = created
            return created

        for node in statement.walk():
            if isinstance(node, _BLOCK_TYPES):
                block_for(node)
        for table in statement.find_all(exp.Table):
            owner = self._block_of(table) if self._is_relation(table) else None
            if owner is not None:
                self._register_table(block_for(owner), owner, table, cte_names)
        for node in statement.walk():
            if isinstance(node, exp.Subquery) and node.alias:
                owner = self._block_of(node)
                if owner is not None:
                    block_for(owner).aliases.add(node.alias.lower())
        return blocks

    def _register_table(
        self, block: _Block, owner: exp.Expression, table: exp.Table, cte_names: set[str]
    ) -> None:
        """Record ``table``'s alias in ``block`` and, if it is tenant data, as a source."""
        alias = table.alias_or_name.lower()
        block.aliases.add(alias)
        key = table_key(table)
        if isinstance(owner, exp.Insert) and self._is_insert_target(owner, table):
            return  # checked by _check_insert
        if key in cte_names:
            return
        if key in MEMBER_TABLES:
            block.sources[alias] = _Source(
                key=key, alias=alias, column=MEMBER_TABLES[key], member=True
            )
        elif is_tenant_table(key):
            block.sources[alias] = _Source(key=key, alias=alias, column=_tenant_key_column(key))

    @staticmethod
    def _is_insert_target(insert: exp.Insert, table: exp.Table) -> bool:
        target = insert.this
        if isinstance(target, exp.Schema):
            target = target.this
        return target is table

    # -- anchors -----------------------------------------------------------

    def _conditions(self, block: _Block) -> Iterator[exp.Expression]:
        node = block.node
        where = node.args.get("where")
        if where is not None:
            yield where.this
        for join in node.args.get("joins") or []:
            on = join.args.get("on")
            if on is not None:
                yield on

    def _collect_anchors(self, blocks: dict[int, _Block]) -> list[tuple[_Source, _Source]]:
        edges: list[tuple[_Source, _Source]] = []
        for block in blocks.values():
            for condition in self._conditions(block):
                for conjunct in _conjuncts(condition):
                    self._anchor_conjunct(block, conjunct, edges)
            self._anchor_using(block, edges)
        return edges

    def _anchor_using(self, block: _Block, edges: list[tuple[_Source, _Source]]) -> None:
        joins = block.node.args.get("joins") or []
        earlier = list(block.sources.values())
        for join in joins:
            using = join.args.get("using") or []
            if not any(_ident(u) == _DEFAULT_KEY for u in using):
                continue
            joined = join.this
            if not isinstance(joined, exp.Table):
                continue
            source = block.sources.get(joined.alias_or_name.lower())
            if source is None:
                continue
            for other in earlier:
                if other is not source and not other.member and not source.member:
                    edges.append((source, other))
                    edges.append((other, source))

    def _anchor_conjunct(
        self, block: _Block, conjunct: exp.Expression, edges: list[tuple[_Source, _Source]]
    ) -> None:
        if isinstance(conjunct, exp.Or):
            self._anchor_or(block, conjunct)
            return
        if not isinstance(conjunct, exp.EQ):
            return
        left, right = _unwrap(conjunct.this), _unwrap(conjunct.expression)
        for column, other in ((left, right), (right, left)):
            source = self._resolve_key_column(block, column)
            if source is None:
                continue
            param = _param_number(other)
            if param is not None:
                source.anchored = True
                if not source.member:
                    self.params.add(param)
                continue
            if source.member:
                # A directory row joined to any column of tenant data
                # (``u.id = m.user_id``) is reached through that tenant.
                owner = self._resolve_column_owner(block, other)
                if owner is not None and not owner.member:
                    edges.append((source, owner))
                continue
            peer = self._resolve_key_column(block, other)
            if peer is not None and not peer.member:
                edges.append((source, peer))
                edges.append((peer, source))

    def _anchor_or(self, block: _Block, disjunction: exp.Or) -> None:
        """``(t.tenant_id = $1 OR t.tenant_id IS NULL)`` anchors ``t``."""
        anchored: _Source | None = None
        params: set[int] = set()
        for branch in _disjuncts(disjunction):
            matched = self._or_branch_source(block, _unwrap(branch))
            if matched is None:
                return
            source, param = matched
            if anchored is not None and source is not anchored:
                return
            anchored = source
            if param is not None:
                params.add(param)
        if anchored is not None and params:
            anchored.anchored = True
            self.params.update(params)

    def _or_branch_source(
        self, block: _Block, branch: exp.Expression
    ) -> tuple[_Source, int | None] | None:
        """The source (and ``$n``, if any) one OR branch anchors, else ``None``.

        A branch is either ``key IS NULL`` (no parameter) or ``key = $n``.
        """
        if isinstance(branch, exp.Is) and isinstance(_unwrap(branch.expression), exp.Null):
            source = self._resolve_key_column(block, _unwrap(branch.this))
            return None if source is None else (source, None)
        if isinstance(branch, exp.EQ):
            left, right = _unwrap(branch.this), _unwrap(branch.expression)
            source, param = self._resolve_key_column(block, left), _param_number(right)
            if source is None:
                source, param = self._resolve_key_column(block, right), _param_number(left)
            if source is None or param is None:
                return None
            return source, param
        return None

    def _resolve_key_column(self, block: _Block, node: exp.Expression) -> _Source | None:
        """The tenant source whose tenant key ``node`` (a column) names."""
        if not isinstance(node, exp.Column):
            return None
        column = node.name.lower()
        qualifier = node.table.lower() if node.table else ""
        current: _Block | None = block
        while current is not None:
            if qualifier:
                if qualifier in current.aliases:
                    source = current.sources.get(qualifier)
                    if source is not None and source.column == column:
                        return source
                    return None
            else:
                # Postgres resolves an unqualified column in the innermost
                # block that has a FROM item; with two tenant sources it is
                # ambiguous (an error), with one it is that source.
                candidates = [s for s in current.sources.values() if s.column == column]
                if len(candidates) == 1:
                    return candidates[0]
                if candidates or current.aliases:
                    return None
            current = current.parent
        return None

    def _resolve_column_owner(self, block: _Block, node: exp.Expression) -> _Source | None:
        """The tenant source a (qualified, or unambiguous) column belongs to."""
        if not isinstance(node, exp.Column):
            return None
        qualifier = node.table.lower() if node.table else ""
        current: _Block | None = block
        while current is not None:
            if qualifier and qualifier in current.aliases:
                return current.sources.get(qualifier)
            if not qualifier:
                tenant_sources = [s for s in current.sources.values() if not s.member]
                if current.aliases:
                    return (
                        tenant_sources[0] if len(current.aliases) == 1 and tenant_sources else None
                    )
            current = current.parent
        return None

    @staticmethod
    def _propagate(edges: list[tuple[_Source, _Source]]) -> None:
        """Anchor ``dependent`` once ``anchor`` is anchored, to a fixpoint."""
        changed = True
        while changed:
            changed = False
            for dependent, anchor in edges:
                if anchor.anchored and not dependent.anchored:
                    dependent.anchored = True
                    changed = True

    # -- INSERT ------------------------------------------------------------

    def _check_insert(
        self, insert: exp.Insert, blocks: dict[int, _Block], cte_names: set[str]
    ) -> None:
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
        position = columns.index(tenant_column)
        source = insert.expression
        if isinstance(source, exp.Values):
            self._check_values_insert(key, tenant_column, position, source)
        elif not self._select_insert_is_scoped(source, position, blocks):
            self.violations.append(
                f"{key}: the INSERT must take {tenant_column} from a $n parameter "
                "or an anchored tenant column"
            )

    def _check_values_insert(
        self, key: str, tenant_column: str, position: int, values_node: exp.Values
    ) -> None:
        """Every ``VALUES`` row must take the tenant column from a ``$n`` parameter."""
        for row in values_node.expressions:
            values = row.expressions if isinstance(row, exp.Tuple) else [row]
            value = _unwrap(values[position]) if position < len(values) else None
            param = _param_number(value) if value is not None else None
            if param is None:
                self.violations.append(
                    f"{key}: the INSERT must take {tenant_column} from a $n parameter"
                )
                return
            self.params.add(param)

    def _select_insert_is_scoped(
        self, source: exp.Expression | None, position: int, blocks: dict[int, _Block]
    ) -> bool:
        """Whether an ``INSERT ... SELECT`` takes the tenant column from a ``$n``/anchored key."""
        select = source
        while isinstance(select, exp.Subquery):
            select = select.this
        if not isinstance(select, exp.Select):
            return False
        projections = select.expressions
        value = _unwrap(projections[position]) if position < len(projections) else None
        if isinstance(value, exp.Alias):
            value = _unwrap(value.this)
        param = _param_number(value) if value is not None else None
        if param is not None:
            self.params.add(param)
            return True
        block = blocks.get(id(select))
        if block is None or value is None:
            return False
        peer = self._resolve_key_column(block, value)
        return peer is not None and peer.anchored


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


def _conjuncts(node: exp.Expression) -> Iterable[exp.Expression]:
    node = cast("exp.Expression", node.unnest()) if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.And):
        yield from _conjuncts(node.this)
        yield from _conjuncts(node.expression)
    else:
        yield node


def _disjuncts(node: exp.Expression) -> Iterable[exp.Expression]:
    node = cast("exp.Expression", node.unnest()) if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.Or):
        yield from _disjuncts(node.this)
        yield from _disjuncts(node.expression)
    else:
        yield node
