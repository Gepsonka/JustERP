"""Filter DSL v0: JSON filters compiled to parameterized SQL.

The generic API (``ARCHITECTURE.md`` §12) accepts JSON filters such as::

    {"and": [
        {"field": "status", "op": "in", "value": ["To Deliver", "To Bill"]},
        {"field": "grand_total", "op": ">=", "value": 1000},
        {"field": "custom.delivery_window", "op": "=", "value": "morning"},
    ]}

Security model (§23: "no raw SQL from users"):

- Field names are **whitelisted**. Every ``field`` in the JSON must exist in the
  ``fields`` mapping passed to :func:`compile_filter`. User input is only ever
  used as a dictionary key; it is never rendered into SQL.
- Physical column names and JSONB keys come from the :class:`FilterField` spec
  (built from metadata, not from the request) and must be valid SQL identifiers.
- Values always travel as bound parameters. Use :func:`compile_to_sql` to see
  the ``(SQL, params)`` split.
- Size limits (:data:`MAX_DEPTH`, :data:`MAX_CONDITIONS`, :data:`MAX_IN_VALUES`)
  reject denial-of-service payloads with :class:`FilterError` (HTTP 400),
  never with a server error. They are for filters that people send. The access
  rules of a caller can have any size (``limited=False``).

This module is independent of the metadata compiler (#15) and the generic API
(#10): those tickets will build the ``fields`` mapping from entity metadata.
The ``fieldtype`` values below are the storage-relevant types #15 will map onto:

- ``text``: data, text, long_text, rich_text, select
- ``int``: int
- ``decimal``: decimal, currency, percent, quantity
- ``boolean``: check
- ``date`` / ``datetime`` / ``time``: date, datetime, time
- ``uuid``: link, attachment, image (compared by exact id)

Out of scope for v0 (each raises a clear :class:`FilterError` on use):

- Dot-path link joins such as ``customer.loyalty_tier`` are resolved by
  the API layer (issue #25), which compiles each join target with an
  aliased field spec; a dotted name passed to :func:`compile_filter`
  directly is still rejected (only ``custom.*`` dotted names work here,
  because they address the tenant ``custom`` JSONB column, not a join).

Tree filters (issue #263) compile in this module: ``descendant_of`` and
``ancestor_of`` walk a tree entity's parent link with one recursive CTE.
The API layer resolves the value (a document id or a tenant-scoped name)
to the anchor id and rewrites the leaf before delegating here; a value
that is not a UUID fails here with a 400, and a name that resolves to
nothing becomes an empty result (``FALSE``) in the API layer, never an
error that leaks existence in another tenant.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ColumnClause, ColumnElement
from sqlalchemy.sql.selectable import FromClause

from erp_core.custom_values import custom_value
from erp_core.errors import ValidationError
from erp_core.time_zones import localize

FieldType = Literal["text", "int", "decimal", "boolean", "date", "datetime", "time", "uuid"]
"""Value types the DSL can compare (storage-relevant subset of metadata types)."""

Operator = Literal[
    "=",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "not_in",
    "like",
    "is_null",
    "between",
    "descendant_of",
    "ancestor_of",
]
"""Operators accepted by the JSON syntax (``descendant_of``/``ancestor_of`` walk trees)."""

TREE_OPERATORS: Final = ("descendant_of", "ancestor_of")
"""Operators that walk a tree entity's parent link (issue #263, §7)."""

SUPPORTED_OPERATORS: Final = (
    "=",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "not_in",
    "like",
    "is_null",
    "between",
    "descendant_of",
    "ancestor_of",
)
"""Operators v0 compiles (§12: every operator including the tree pair)."""

CoercedValue = str | int | Decimal | bool | date | datetime | time | UUID
"""Python values the compiler binds as parameters (``Decimal``, never ``float``)."""

#: NUL and half of a surrogate pair: no ``text`` or ``jsonb`` of Postgres holds them.
UNSTORABLE_TEXT: Final = re.compile("[\x00\ud800-\udfff]")
_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_INT_LITERAL: Final = re.compile(r"^[+-]?[0-9]+$")

_INT_RANGE: Final = range(-(2**63), 2**63)
"""What a Postgres ``bigint`` holds."""

_MAX_NUMBER_DIGITS: Final = 1000
"""Digits a decimal value may have on each side of the point (far below Postgres)."""

MAX_DEPTH: Final = 8
"""Maximum ``and``/``or`` nesting depth (the top-level filter is depth 0)."""

MAX_RULE_DEPTH: Final = 32
"""The same for access rules (``limited=False``): a tenant's rule can be as deep as a
filter, and the engine puts the other rules and the shares around it."""

MAX_CONDITIONS: Final = 100
"""Maximum leaf conditions in one filter."""

MAX_IN_VALUES: Final = 500
"""Maximum values in one ``in``/``not_in`` list."""

DEFAULT_TREE_MAX_DEPTH: Final = 32
"""Default cap for a tree entity's depth (metadata ``tree.max_depth``)."""

MAX_TREE_DEPTH: Final = 1000
"""Hard cap the compiler enforces on any tree walk (and the DB trigger)."""

_POSTGRES_DIALECT: Final[Dialect] = sa.create_engine("postgresql+asyncpg://").dialect
"""Production dialect used only to render SQL text (never connects)."""


class FilterError(ValidationError):
    """A filter the engine refuses to compile; the API maps this to HTTP 400."""


@dataclass(frozen=True, slots=True)
class TreeScope:
    """Where a tree entity lives and how deep it may grow (issue #263).

    Built from compiled metadata (schema/table from the entity's table,
    the parent link column, the depth limit), never from the request, so
    every identifier it carries is engine-controlled. ``FilterField.tree``
    carries it for the tree's parent link field only; any other field
    with a tree operator fails with a 400 naming the field.

    ``rows`` is the statement that gives the entity's rows where the table has
    those of others too (:class:`~erp_core.custom_entities.source.RecordSource`).
    """

    schema: str
    table: str
    parent_column: str
    max_depth: int = DEFAULT_TREE_MAX_DEPTH
    rows: str | None = None

    def __post_init__(self) -> None:
        _check_identifier("schema", self.schema)
        _check_identifier("table", self.table)
        _check_identifier("parent_column", self.parent_column)
        if (
            isinstance(self.max_depth, bool)
            or not isinstance(self.max_depth, int)
            or not 1 <= self.max_depth <= MAX_TREE_DEPTH
        ):
            raise ValueError(
                f"TreeScope max_depth must be an integer 1..{MAX_TREE_DEPTH},"
                f" got {self.max_depth!r}"
            )


def tree_scope_for_table(
    table: str,
    *,
    parent: str,
    max_depth: int = DEFAULT_TREE_MAX_DEPTH,
    rows: str | None = None,
) -> TreeScope:
    """Build the request-time :class:`TreeScope` for a tree entity (issue #263).

    ``table`` is the compiled ``schema.table`` name, ``parent`` the tree's
    parent link field and ``max_depth`` its depth limit. Metadata
    validation guarantees the shape; a malformed table here is a
    programmer error and fails fast instead of wiring a broken CTE.
    """
    schema, dot, name = table.partition(".")
    if not dot or not schema or not name:
        raise ValueError(f"invalid entity table {table!r}: expected 'schema.table'")
    return TreeScope(
        schema=schema, table=name, parent_column=parent, max_depth=max_depth, rows=rows
    )


@dataclass(frozen=True, slots=True)
class FilterField:
    """One filterable field: public name, physical storage, and value type.

    Column-backed field: ``FilterField(name="status", column="status")``.
    Custom JSONB field: ``FilterField(name="custom.loyalty_tier",
    column="custom", custom_key="loyalty_tier")``.

    ``column``/``custom_key`` are validated as SQL identifiers at construction
    (a programmer error fails fast here, not at request time).

    ``table_alias`` renders the field against a joined table (issue #25): the
    API layer compiles link-join targets with an alias such as ``"j0"`` so
    the same whitelist and casts apply inside ``EXISTS`` subqueries. Direct
    dotted field names are still rejected by :func:`compile_filter`; the API
    layer resolves dot paths into aliased field specs before compiling.
    """

    name: str
    column: str
    fieldtype: FieldType = "text"
    custom_key: str | None = None
    table_alias: str | None = None
    tree: TreeScope | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("FilterField name must be a non-empty string")
        _check_identifier("column", self.column)
        if self.custom_key is not None:
            _check_identifier("custom_key", self.custom_key)
        if self.table_alias is not None:
            _check_identifier("table_alias", self.table_alias)
        if self.fieldtype not in (
            "text",
            "int",
            "decimal",
            "boolean",
            "date",
            "datetime",
            "time",
            "uuid",
        ):
            raise ValueError(f"FilterField {self.name!r} has unknown fieldtype {self.fieldtype!r}")


def _check_identifier(kind: str, value: object) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.match(value):
        raise ValueError(f"FilterField {kind} must be a SQL identifier, got {value!r}")


def compile_filter(
    filter: Mapping[str, Any] | None,
    *,
    fields: Mapping[str, FilterField],
    tenant_id: UUID | str | None = None,
    limited: bool = True,
) -> ColumnElement[bool] | None:
    """Compile parsed JSON ``filter`` into a SQLAlchemy predicate.

    Returns ``None`` when ``filter`` is ``None`` (no WHERE clause). Compose the
    result into ``select().where(...)``; SQLAlchemy binds every value as a
    parameter at execution. Raises :class:`FilterError` on any user error:
    unknown field, bad operator, mistyped value, v0 out-of-scope syntax, or a
    size limit (:data:`MAX_DEPTH`, :data:`MAX_CONDITIONS`, :data:`MAX_IN_VALUES`).
    Tree operators (``descendant_of``/``ancestor_of``) additionally need the
    request ``tenant_id``: every CTE level is tenant-scoped, so a corrupted
    cross-tenant link can never match. So does a custom field that is not text,
    whose cast must not meet another tenant's value
    (:mod:`erp_core.custom_values`).

    ``limited=False`` is for a filter that the engine puts together itself: what
    a caller may see. Somebody can have any number of documents shared with them,
    and several rules can apply at once. Never use it for a filter from a request.
    """
    if filter is None:
        return None
    return _compile_node(
        filter,
        fields=fields,
        path="$",
        depth=0,
        budget=_Budget(limited=limited),
        tenant_id=tenant_id,
    )


def compile_to_sql(
    fragment: ColumnElement[bool] | sa.Select[Any],
) -> tuple[str, dict[str, Any]]:
    """Render a compiled predicate (or SELECT) to ``(PostgreSQL SQL, bound parameters)``.

    The SQL text holds only placeholders; user values are in the params dict.
    For tests, logging, and non-SQLAlchemy executors.
    """
    compiled = fragment.compile(
        dialect=_POSTGRES_DIALECT, compile_kwargs={"render_postcompile": True}
    )
    return str(compiled), dict(compiled.params)


class _Budget:
    """Per-compile budget: leaf conditions seen so far, plus tree CTE names used."""

    def __init__(self, *, limited: bool) -> None:
        self.limited = limited
        self.conditions = 0
        self.trees = 0


def _compile_node(
    node: object,
    *,
    fields: Mapping[str, FilterField],
    path: str,
    depth: int,
    budget: _Budget,
    tenant_id: UUID | str | None,
) -> ColumnElement[bool]:
    max_depth = MAX_DEPTH if budget.limited else MAX_RULE_DEPTH
    if depth > max_depth:
        raise FilterError(f"{path}: filter nesting exceeds maximum depth of {max_depth}", path=path)
    if not isinstance(node, Mapping):
        raise FilterError(f"{path}: filter must be a JSON object", path=path)
    keys = set(node.keys())
    if keys in ({"and"}, {"or"}):
        keyword = "and" if "and" in node else "or"
        children = node[keyword]
        if not isinstance(children, list) or not children:
            raise FilterError(f"{path}.{keyword}: must be a non-empty list of filters", path=path)
        parts = [
            _compile_node(
                child,
                fields=fields,
                path=f"{path}.{keyword}[{index}]",
                depth=depth + 1,
                budget=budget,
                tenant_id=tenant_id,
            )
            for index, child in enumerate(children)
        ]
        return sa.and_(*parts) if keyword == "and" else sa.or_(*parts)
    if "field" in node:
        allowed = {"field", "op", "value"}
        if node.get("op") in TREE_OPERATORS:
            allowed.add("include_self")
        extra = keys - allowed
        if extra:
            raise FilterError(
                f"{path}: unexpected keys {sorted(extra)}; a condition needs only field/op/value",
                path=path,
            )
        return _compile_condition(
            field_name=node["field"],
            op=node.get("op"),
            value=node.get("value"),
            include_self=node.get("include_self"),
            fields=fields,
            path=path,
            budget=budget,
            tenant_id=tenant_id,
        )
    raise FilterError(
        f'{path}: filter must be {{"and": [...]}}/{{"or": [...]}} '
        'or a {"field": ..., "op": ..., "value": ...} condition',
        path=path,
    )


def _compile_condition(
    *,
    field_name: object,
    op: object,
    value: Any,
    include_self: Any = None,
    fields: Mapping[str, FilterField],
    path: str,
    budget: _Budget,
    tenant_id: UUID | str | None = None,
) -> ColumnElement[bool]:
    budget.conditions += 1
    if budget.limited and budget.conditions > MAX_CONDITIONS:
        raise FilterError(f"{path}: too many conditions (at most {MAX_CONDITIONS})", path=path)
    if not isinstance(field_name, str) or not field_name:
        raise FilterError(f"{path}.field: must be a non-empty string", path=path)
    field = fields.get(field_name)
    if field is None:
        if "." in field_name:
            raise FilterError(
                f"{path}.field: unknown field {field_name!r}; "
                "dot-path link joins are not supported in filter v0 "
                "(only custom.* fields declared in the field spec)",
                path=path,
            )
        raise FilterError(f"{path}.field: unknown field {field_name!r}", path=path)
    if op in TREE_OPERATORS:
        return _compile_tree(
            field,
            op=op,
            value=value,
            include_self=include_self,
            path=path,
            budget=budget,
            tenant_id=tenant_id,
        )
    if not isinstance(op, str) or op not in SUPPORTED_OPERATORS:
        raise FilterError(
            f"{path}.op: unsupported operator {op!r}; supported: {', '.join(SUPPORTED_OPERATORS)}",
            path=path,
        )
    target = _target_expression(field, tenant_id)
    if op == "is_null":
        return _compile_is_null(target, value, path)
    if op in ("in", "not_in"):
        values = _coerce_list(op, value, field, path, limited=budget.limited)
        if budget.limited or len(values) == 1:
            return target.in_(values) if op == "in" else target.not_in(values)
        return _compile_any_number(target, op, values, field)
    if op == "between":
        low, high = _coerce_between(value, field, path)
        return target.between(low, high)
    if op == "like":
        return _compile_like(target, value, field, path)
    if field.fieldtype == "boolean" and op not in ("=", "!="):
        raise FilterError(
            f"{path}.op: {op!r} needs values with an order, field {field.name!r} is boolean",
            path=path,
        )
    return _compare(target, op, _coerce_scalar(value, field, f"{path}.value"))


def tree_member_select(
    scope: TreeScope,
    *,
    direction: str,
    root_id: UUID,
    include_self: bool,
    tenant_id: UUID,
    cte_name: str = "tree",
) -> sa.Select[Any]:
    """Select the ids (with depths) in a subtree or ancestor chain (issue #263).

    One recursive CTE, tenant-scoped at every level, bounded by the
    entity's ``max_depth`` and carrying a visited-path guard, so a
    corrupted tree (written past the trigger) cannot loop forever.
    ``direction`` is ``"descendants"`` (rows below ``root_id``) or
    ``"ancestors"`` (rows above it); ``include_self`` keeps the anchor
    row itself. Returns ``SELECT id, depth`` with depth 1 at the anchor,
    so ancestors order root-first by depth descending. Raises
    ``ValueError`` on a bad direction (a programmer error, not a 400).
    """
    cte = _tree_cte(scope, direction=direction, root_id=root_id, tenant_id=tenant_id, name=cte_name)
    members = sa.select(cte.c.id.label("id"), cte.c.depth.label("depth"))
    if not include_self:
        members = members.where(cte.c.id != root_id)
    return members


def _tree_cte(
    scope: TreeScope,
    *,
    direction: str,
    root_id: UUID,
    tenant_id: UUID,
    name: str,
) -> sa.CTE:
    """Build the recursive CTE behind :func:`tree_member_select`.

    The anchor is the root row itself (tenant-scoped, live rows only, so
    a foreign or deleted anchor yields an empty result, never a leak).
    Descendants join children onto the CTE (``child.parent = member``);
    ancestors join parents (``member.parent = candidate``). Every level
    re-checks the tenant and the soft-delete guard, and the visited path
    (``NOT (id = ANY (path))``) plus the depth bound terminate corrupted
    graphs. ``name`` is an internal constant per compilation: concurrent
    tree leaves in one filter take ``tree_1``, ``tree_2``, ... from the
    compile budget, so CTE names never collide.
    """
    if direction not in ("descendants", "ancestors"):
        raise ValueError(f"tree direction must be descendants or ancestors, got {direction!r}")
    columns: list[ColumnClause[Any]] = [
        sa.column("id", sa.Uuid),
        sa.column(scope.parent_column, sa.Uuid),
        sa.column("tenant_id", sa.Uuid),
        sa.column("deleted_at"),
    ]
    scan: FromClause = (
        sa.table(scope.table, *columns, schema=scope.schema).alias("tree_scan")
        if scope.rows is None
        else sa.text(scope.rows).columns(*columns).subquery("tree_scan")
    )
    anchor = (
        sa.select(
            scan.c.id.label("id"),
            scan.c[scope.parent_column].label("parent"),
            sa.literal(1).label("depth"),
            postgresql.array([scan.c.id]).label("path"),
        )
        .where(scan.c.id == root_id)
        .where(scan.c.tenant_id == tenant_id)
        .where(scan.c.deleted_at.is_(None))
    )
    cte = anchor.cte(name=name, recursive=True)
    join_on = (
        scan.c[scope.parent_column] == cte.c.id
        if direction == "descendants"
        else scan.c.id == cte.c.parent
    )
    recursive = (
        sa.select(
            scan.c.id.label("id"),
            scan.c[scope.parent_column].label("parent"),
            (cte.c.depth + 1).label("depth"),
            cte.c.path.op("||")(scan.c.id).label("path"),
        )
        .where(join_on)
        .where(scan.c.tenant_id == tenant_id)
        .where(scan.c.deleted_at.is_(None))
        .where(cte.c.depth < scope.max_depth)
        .where(sa.not_(scan.c.id == sa.any_(cte.c.path)))
    )
    return cte.union_all(recursive)


def _compile_tree(
    field: FilterField,
    *,
    op: str,
    value: Any,
    include_self: Any,
    path: str,
    budget: _Budget,
    tenant_id: UUID | str | None,
) -> ColumnElement[bool]:
    """Compile ``descendant_of``/``ancestor_of`` to ``EXISTS`` over a CTE.

    Only the tree's parent link field carries a :class:`TreeScope`, so any
    other field (or a dot-path/aliased copy) fails with a 400 naming the
    field. ``value`` must be an already-resolved document id: the API
    layer resolves names first and answers unknown ids with an empty
    result, so this layer never leaks cross-tenant existence. The anchor
    still re-checks tenant and liveness for direct (record-rule) callers.
    """
    scope = field.tree
    if scope is None:
        raise FilterError(
            f"{path}.op: {op!r} needs a tree entity: field {field.name!r} declares no parent link",
            path=path,
        )
    if field.table_alias is not None:
        raise FilterError(
            f"{path}.op: {op!r} cannot follow a dot-path join; filter the tree entity directly",
            path=path,
        )
    if tenant_id is None:
        raise FilterError(f"{path}.op: {op!r} needs a request tenant", path=path)
    try:
        tenant = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
    except (ValueError, AttributeError, TypeError):
        raise FilterError(f"{path}: invalid tenant {tenant_id!r}", path=path) from None
    if not isinstance(value, str) or not value:
        raise FilterError(
            f"{path}.value: {op!r} needs a document id or name (names are"
            " resolved to ids by the API layer)",
            path=path,
        )
    try:
        root_id = UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise FilterError(
            f"{path}.value: {op!r} needs a document id, got {value!r}", path=path
        ) from None
    if include_self is None:
        include_self = False
    if type(include_self) is not bool:
        raise FilterError(
            f"{path}.include_self: expected true or false, got {include_self!r}", path=path
        )
    budget.trees += 1
    cte = _tree_cte(
        scope,
        direction="descendants" if op == "descendant_of" else "ancestors",
        root_id=root_id,
        tenant_id=tenant,
        name=f"tree_{budget.trees}",
    )
    # The outer id MUST be table-qualified: a bare ``id`` would resolve to
    # the CTE's own ``id`` (the innermost scope), turning the EXISTS into
    # a constant TRUE whenever the CTE is non-empty. The caller always
    # queries the unaliased base table (tree operators never compile under
    # a dot-path alias), so the qualified name resolves to the outer row.
    outer = f'"{scope.table}"' if scope.rows is not None else f'"{scope.schema}"."{scope.table}"'
    outer_id: ColumnElement[Any] = sa.literal_column(f'{outer}."id"')
    match: ColumnElement[bool] = cte.c.id == outer_id
    if not include_self:
        match = sa.and_(match, cte.c.id != root_id)
    return sa.exists(sa.select(sa.literal(1)).select_from(cte).where(match))


def _target_expression(field: FilterField, tenant_id: UUID | str | None) -> ColumnElement[Any]:
    """SQL expression for a field: bare column, or the custom field's typed value.

    With ``table_alias`` the expression renders against the joined table
    (``"j0"."status"``, ``j0.custom ->> 'key'``); otherwise the base table.
    """
    if field.custom_key is not None:
        if tenant_id is None and field.fieldtype != "text":
            raise ValueError(f"custom field {field.name!r} needs the request tenant to be cast")
        tenant = sa.literal(None if tenant_id is None else UUID(str(tenant_id)), sa.Uuid())
        return custom_value(
            field.custom_key, field.fieldtype, tenant=tenant, table=field.table_alias
        )
    if field.table_alias is None:
        return sa.column(field.column)
    return sa.table(field.table_alias, sa.column(field.column)).c[field.column]


def _compare(target: ColumnElement[Any], op: str, value: CoercedValue) -> ColumnElement[bool]:
    if op == "=":
        return target == value
    if op == "!=":
        return target != value
    if op == "<":
        return target < value
    if op == "<=":
        return target <= value
    if op == ">":
        return target > value
    if op == ">=":
        return target >= value
    raise AssertionError(f"unreachable comparator {op!r}")


def _compile_is_null(target: ColumnElement[Any], value: Any, path: str) -> ColumnElement[bool]:
    if value is None or value is True:
        return target.is_(None)
    if value is False:
        return target.is_not(None)
    raise FilterError(
        f"{path}.value: is_null needs true, false, or no value, got {value!r}",
        path=path,
    )


def _compile_like(
    target: ColumnElement[Any], value: Any, field: FilterField, path: str
) -> ColumnElement[bool]:
    if field.fieldtype != "text":
        raise FilterError(
            f"{path}.op: 'like' needs a text field, field {field.name!r} is {field.fieldtype}",
            path=path,
        )
    if not isinstance(value, str):
        raise FilterError(f"{path}.value: like needs a text pattern", path=path)
    _check_text(value, f"{path}.value", path)
    if (len(value) - len(value.rstrip("\\"))) % 2:
        raise FilterError(
            f"{path}.value: the pattern ends with a single backslash;"
            " write two to look for a backslash",
            path=path,
        )
    return target.like(value)


#: The Postgres type of a list of values, by :attr:`FilterField.fieldtype`.
_ARRAY_TYPES: Final[dict[FieldType, sa.types.TypeEngine[Any]]] = {
    "text": sa.Text(),
    "int": sa.BigInteger(),
    "decimal": sa.Numeric(),
    "boolean": sa.Boolean(),
    "date": sa.Date(),
    "datetime": sa.DateTime(timezone=True),
    "time": sa.Time(),
    "uuid": sa.Uuid(),
}


def _compile_any_number(
    target: ColumnElement[Any], op: str, values: list[CoercedValue], field: FilterField
) -> ColumnElement[bool]:
    """``in``/``not_in`` with one parameter for all values: a statement can have 32,767."""
    listed = sa.bindparam(
        None, values, type_=postgresql.ARRAY(_ARRAY_TYPES[field.fieldtype]), unique=True
    )
    return target == sa.any_(listed) if op == "in" else target != sa.all_(listed)


def _coerce_list(
    op: str, value: Any, field: FilterField, path: str, *, limited: bool
) -> list[CoercedValue]:
    if not isinstance(value, (list, tuple)) or not value:
        raise FilterError(f"{path}.value: {op} needs a non-empty list of values", path=path)
    if limited and len(value) > MAX_IN_VALUES:
        raise FilterError(
            f"{path}.value: {op} accepts at most {MAX_IN_VALUES} values (got {len(value)})",
            path=path,
        )
    return [
        _coerce_scalar(item, field, f"{path}.value[{index}]") for index, item in enumerate(value)
    ]


def _coerce_between(value: Any, field: FilterField, path: str) -> tuple[CoercedValue, CoercedValue]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise FilterError(f"{path}.value: between needs exactly two values [low, high]", path=path)
    return (
        _coerce_scalar(value[0], field, f"{path}.value[0]"),
        _coerce_scalar(value[1], field, f"{path}.value[1]"),
    )


def coerce_value(value: Any, fieldtype: FieldType, *, name: str) -> CoercedValue:
    """``value`` as the type to bind for a field, checked like a filter's value.

    For values that the client sends outside a condition, such as a search text
    or a cursor's (:mod:`erp_core.cursors`). The 400 is for the field ``name``.
    """
    try:
        return _coerce_scalar(value, FilterField(name, "value", fieldtype), name)
    except FilterError as exc:
        raise FilterError(
            str(exc), path=exc.path, field_errors=[{"field": name, "message": str(exc)}]
        ) from None


def _check_text(value: str, label: str, path: str) -> None:
    """Refuse what no text in the database can contain."""
    found = UNSTORABLE_TEXT.search(value)
    if found is None:
        return
    if found.group() == "\x00":
        raise FilterError(f"{label}: must not contain a NUL character", path=path)
    raise FilterError(f"{label}: contains a broken Unicode character", path=path)


def _coerce_int(value: Any, label: str, path: str) -> int:
    if isinstance(value, str) and _INT_LITERAL.match(value):
        # Python refuses to parse thousands of digits (ValueError).
        value = int(value) if len(value) <= _MAX_NUMBER_DIGITS else _INT_RANGE.stop
    if isinstance(value, bool) or not isinstance(value, int):
        raise FilterError(f"{label}: expected an integer, got {value!r}", path=path)
    if value not in _INT_RANGE:
        raise FilterError(f"{label}: the number is too large", path=path)
    return value


def _coerce_scalar(value: Any, field: FilterField, label: str) -> CoercedValue:
    """Coerce a JSON value to the field's bind type; anything else is a 400."""
    path = label.rsplit(".value", 1)[0]
    if field.fieldtype == "text":
        if not isinstance(value, str):
            raise FilterError(f"{label}: expected text for {field.name!r}", path=path)
        _check_text(value, label, path)
        return value
    if field.fieldtype == "uuid":
        if not isinstance(value, str):
            raise FilterError(f"{label}: expected a UUID string", path=path)
        try:
            return UUID(value)
        except (ValueError, AttributeError, TypeError):
            raise FilterError(f"{label}: invalid UUID {value!r}", path=path) from None
    if field.fieldtype == "int":
        return _coerce_int(value, label, path)
    if field.fieldtype == "decimal":
        return _coerce_decimal(value, field, label, path)
    if field.fieldtype == "boolean":
        if type(value) is not bool:
            raise FilterError(f"{label}: expected true or false", path=path)
        return value
    if field.fieldtype == "date":
        if isinstance(value, datetime):
            raise FilterError(f"{label}: expected an ISO date, got a datetime", path=path)
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                raise FilterError(f"{label}: invalid ISO date {value!r}", path=path) from None
        raise FilterError(f"{label}: expected an ISO date, got {value!r}", path=path)
    if field.fieldtype == "datetime":
        return _coerce_datetime(value, label, path)
    return _coerce_time(value, label, path)


def _coerce_decimal(value: Any, field: FilterField, label: str, path: str) -> Decimal:
    """Money/quantity values bind as ``Decimal``; floats convert via ``str``."""
    if isinstance(value, bool):
        raise FilterError(f"{label}: expected a number for {field.name!r}", path=path)
    if not isinstance(value, Decimal | int | float | str):
        raise FilterError(f"{label}: expected a number, got {value!r}", path=path)
    try:
        number = Decimal(str(value) if isinstance(value, float) else value)
    except InvalidOperation:
        raise FilterError(f"{label}: invalid number {value!r}", path=path) from None
    if not number.is_finite():
        raise FilterError(f"{label}: non-finite numbers are rejected", path=path)
    if (
        number.adjusted() >= _MAX_NUMBER_DIGITS
        or -int(number.as_tuple().exponent) > _MAX_NUMBER_DIGITS
    ):
        raise FilterError(f"{label}: the number has too many digits", path=path)
    return number


def _coerce_datetime(value: Any, label: str, path: str) -> datetime:
    """In UTC. A day or a time without an offset is one of the caller's time zone."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time())
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise FilterError(f"{label}: invalid ISO datetime {value!r}", path=path) from None
    else:
        raise FilterError(f"{label}: expected an ISO datetime, got {value!r}", path=path)
    try:
        return localize(parsed)
    except ValueError:
        raise FilterError(f"{label}: the time is out of range", path=path) from None


def _coerce_time(value: Any, label: str, path: str) -> time:
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        try:
            return time.fromisoformat(value)
        except ValueError:
            raise FilterError(f"{label}: invalid ISO time {value!r}", path=path) from None
    raise FilterError(f"{label}: expected an ISO time, got {value!r}", path=path)
