"""The ``checks`` and ``indexes`` blocks: names, index keys and SQL conditions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

import sqlalchemy as sa
import sqlglot
from sqlalchemy.sql.elements import ColumnElement
from sqlglot import exp

from erp_core.kernel.schema.names import MAX_IDENTIFIER_BYTES
from erp_core.schema.errors import SchemaError
from erp_core.schema.sql import raw_sql, refuse_control_characters

__all__ = ["IDENTIFIER", "checked_expression", "explicit_name", "index_part"]

#: A lower-case SQL name that needs no quoting rules.
IDENTIFIER: Final = re.compile(r"^[a-z_][a-z0-9_]*$")

#: How much of ``<kind>_<table>_`` a declared name must repeat.
_NAME_START: Final = 40


def index_part(table: sa.Table, part: object, where: str) -> ColumnElement[Any]:
    """One key of an index: a column name, or a mapping with a column or an expression."""
    spec: Mapping[str, Any] = part if isinstance(part, Mapping) else {"column": part}
    if ("column" in spec) == ("expression" in spec):
        raise SchemaError(f"{where}: an index key is either a 'column' or an 'expression'")
    element: ColumnElement[Any]
    if "column" in spec:
        column = str(spec["column"])
        if column not in table.c:
            raise SchemaError(f"{where}: unknown column {column!r}")
        if column == "tenant_id":
            raise SchemaError(f"{where}: tenant_id is always the first key, leave it out")
        element = table.c[column]
    else:
        sql = checked_expression(table, spec["expression"], where)
        element = raw_sql(f"({sql})")
    return element.desc() if spec.get("descending", False) else element


def explicit_name(
    block: Mapping[str, Any], prefixes: tuple[str, ...], table: str, where: str
) -> str:
    """The name of a ``checks`` or ``indexes`` entry: ``<kind>_<table>_<what>``."""
    name = block.get("name")
    # Of a very long table name only the start is needed, so there is room for <what>.
    starts = tuple(f"{prefix}{table}_"[:_NAME_START] for prefix in prefixes)
    if (
        not isinstance(name, str)
        or not IDENTIFIER.match(name)
        or not name.startswith(starts)
        or len(name) > MAX_IDENTIFIER_BYTES
    ):
        raise SchemaError(
            f"{where}: 'name' must be a snake_case identifier of at most"
            f" {MAX_IDENTIFIER_BYTES} bytes starting with {' or '.join(starts)},"
            f" got {name!r}"
        )
    return name


def checked_expression(table: sa.Table, sql: object, where: str) -> str:
    """Check a hand-written SQL condition: this row's columns and built-ins only."""
    if not isinstance(sql, str) or not sql.strip():
        raise SchemaError(f"{where}: the expression must be a non-empty string")
    refuse_control_characters(sql, where=where, allow_newline=True)
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError as exc:
        raise SchemaError(f"{where}: cannot parse {sql!r}: {exc}") from exc
    if not isinstance(tree, exp.Condition) or tree.find(exp.Query) is not None:
        raise SchemaError(f"{where}: {sql!r} must be one expression over the row's columns")
    if tree.find(exp.Dot) is not None:
        raise SchemaError(
            f"{where}: {sql!r} uses a qualified name; a constraint may not call a"
            " database function, write the condition out"
        )
    for literal in tree.find_all(exp.Literal):
        refuse_control_characters(str(literal.this), where=where)
    for column in tree.find_all(exp.Column):
        if column.table or column.name not in table.c:
            raise SchemaError(f"{where}: unknown column {column.sql()!r} in {sql!r}")
    # Continuation lines are indented to stand inside a CREATE TABLE. No
    # literal spans lines (control characters are refused), so none changes.
    return "\n        ".join(line.rstrip() for line in sql.strip().split("\n"))
