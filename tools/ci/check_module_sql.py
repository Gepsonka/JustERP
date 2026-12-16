"""Fail when a module's code names another module's tables (issue #348).

A module owns its schema (``modules/<name>/`` creates schema ``<name>``).
Another module reaches that data through the owner's provided service or
feature (``ctx.services``, ``ctx.features``) or the document API with the
caller's permissions, never by querying the owner's tables: the tables
are the owner's private layout, and a direct read skips the owning
entity's record rules and field permissions. This guard reads every
module source file (``modules/*/src``; tests seed other modules' tables
through admin connections on purpose) and reports:

- every SQL literal that references a schema-qualified table of another
  module. "SQL literal" means what :mod:`check_tenant_sql` analyses: a
  constant, implicit or ``+`` concatenation, or f-string that starts with
  ``SELECT``/``WITH``/``INSERT``/``UPDATE``/``DELETE``, folded into every
  variant a conditional fragment can produce; the tables come from the
  SQL parser (joins, subqueries, comma joins), with a keyword scan as the
  fallback when a variant does not parse;
- every string constant that is exactly ``<other_module>.<lower_name>``
  and is not a declared feature id (``provides.features`` or ``uses`` in
  any manifest; services share their feature's id). That catches a table
  name kept in a constant and spliced into an f-string, which the SQL
  scan sees only as a placeholder. Entity keys (``sales.SalesOrder``)
  are not table names and pass.

A feature id may also be a table name (``masterdata.currency`` is both).
So before the scan, every name bound exactly once in the file to a string
constant (``CURRENCY = "masterdata.currency"``) is substituted where it is
read, including inside f-strings and ``+`` concatenations: such a constant
used in SQL is then a table in parsed SQL and is reported, while the same
id passed to ``ctx.features``/``ctx.services`` stays exempt. Names that
are parameters, attributes of another object or computed values stay
opaque (``f"{schema}.t"`` with ``schema`` a parameter is not reported).

The kernel's own schemas (``core``, ``meta``, ``queue``, ...) are not
module schemas and are out of scope. There is no allow-list: every
cross-module read has a service. Like the import guard this is a lint,
not a sandbox: a table name computed at run time is out of its reach.

Run with the project environment::

    uv run python tools/ci/check_module_sql.py

Exit codes: ``0`` clean, ``1`` at least one cross-module table reference.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from check_tenant_sql import (
    SQL_BODY,
    SQL_START,
    TooManyVariantsError,
    fold_string,
    is_string_expr,
)
from erp_core.modules.manifest import load_manifest
from sqlglot import exp
from sqlglot.errors import SqlglotError

ROOT = Path(__file__).resolve().parents[2]

#: asyncpg ``$1`` placeholders glued to a keyword confuse the parser.
_PARAM_SPACING = re.compile(r"\$(\d+)")
#: Fallback for a variant that does not parse: a relation after a keyword.
_TABLE_MENTION = re.compile(
    r"\b(?:from|join|into|update|table|using)\s+(?:only\s+)?"
    r"\"?(\w+)\"?\s*\.\s*\"?(\w+)\"?",
    re.IGNORECASE,
)
#: A string constant shaped like ``schema.table`` (lower-case identifiers).
_QUALIFIED_NAME = re.compile(r"^([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)$")


@dataclass(frozen=True, slots=True)
class Finding:
    """One reference from module ``owner`` to another module's table."""

    path: str
    line: int
    table: str
    reason: str

    def render(self) -> str:
        """One report line, ``path:line: table (reason)``."""
        return f"{self.path}:{self.line}: {self.table} ({self.reason})"


@dataclass(frozen=True, slots=True)
class Modules:
    """Module schemas (one per module, named after it) and every declared feature id."""

    schemas: frozenset[str]
    features: frozenset[str]


def load_modules(root: Path) -> Modules:
    """Read ``modules/*/module.yaml``: module names and the feature ids they declare."""
    schemas: set[str] = set()
    features: set[str] = set()
    for path in sorted((root / "modules").glob("*/module.yaml")):
        manifest = load_manifest(path)
        schemas.add(manifest.name)
        features.update(manifest.provides_features)
        features.update(use.feature for use in manifest.uses)
    return Modules(schemas=frozenset(schemas), features=frozenset(features))


def sql_tables(text: str) -> set[tuple[str, str]]:
    """Every schema-qualified ``(schema, table)`` one SQL text references."""
    try:
        parsed = sqlglot.parse(_PARAM_SPACING.sub(r" $\1 ", text), read="postgres")
    except (SqlglotError, ValueError, RecursionError):
        parsed = None
    if parsed is None:
        return {(m.group(1).lower(), m.group(2).lower()) for m in _TABLE_MENTION.finditer(text)}
    tables: set[tuple[str, str]] = set()
    for statement in parsed:
        if statement is None:
            continue
        for table in statement.find_all(exp.Table):
            if table.db and isinstance(table.this, exp.Identifier):
                tables.add((table.db.lower(), table.name.lower()))
    return tables


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str, *, owner: str, modules: Modules) -> None:
        self.path = path
        self.owner = owner
        self.modules = modules
        self.findings: list[Finding] = []
        self._inner: set[int] = set()
        self._docstrings: set[int] = set()
        self.skip_constants: set[int] = set()

    def _foreign(self, schema: str) -> bool:
        return schema in self.modules.schemas and schema != self.owner

    def _note_docstring(self, node: ast.AST) -> None:
        body = getattr(node, "body", [])
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            self._docstrings.add(id(body[0].value))

    def visit_Module(self, node: ast.Module) -> None:
        self._note_docstring(node)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._note_docstring(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._note_docstring(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._note_docstring(node)
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._maybe_sql(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._maybe_sql(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self._maybe_sql(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        skipped = id(node) in self._docstrings or id(node) in self.skip_constants
        if not skipped and isinstance(node.value, str):
            match = _QUALIFIED_NAME.match(node.value)
            if (
                match is not None
                and self._foreign(match.group(1))
                and node.value not in self.modules.features
            ):
                self._add(node, node.value, "names another module's table")
        self._maybe_sql(node)

    def _maybe_sql(self, node: ast.expr) -> None:
        if id(node) in self._inner or id(node) in self._docstrings or not is_string_expr(node):
            self.generic_visit(node)
            return
        for child in ast.walk(node):
            if child is not node:
                self._inner.add(id(child))
        try:
            texts = fold_string(node)
        except TooManyVariantsError:
            texts = [
                child.value
                for child in ast.walk(node)
                if isinstance(child, ast.Constant) and isinstance(child.value, str)
            ]
        found: set[tuple[str, str]] = set()
        for text in texts:
            if SQL_START.match(text) and SQL_BODY.search(text):
                found |= {pair for pair in sql_tables(text) if self._foreign(pair[0])}
        for schema, table in sorted(found):
            self._add(node, f"{schema}.{table}", "SQL reads another module's table")
        # Constants inside the expression still get the ``schema.table`` check.
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and child is not node:
                self.visit_Constant(child)

    def _add(self, node: ast.AST, table: str, reason: str) -> None:
        line = getattr(node, "lineno", 0)
        # One report per table and line: a constant inside SQL is not a second finding.
        if any(f.line == line and f.table == table for f in self.findings):
            return
        self.findings.append(Finding(self.path, line, table, reason))


def _string_constants(tree: ast.Module) -> dict[str, ast.Constant]:
    """Names bound exactly once in the file, to a string constant (the bound node)."""
    bound: dict[str, list[ast.expr | None]] = {}
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.arguments):
            # A parameter of the same name is a run-time value, not the constant.
            for arg in (*node.posonlyargs, *node.args, *node.kwonlyargs):
                bound.setdefault(arg.arg, []).append(None)
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.NamedExpr)):
            target = getattr(node, "target", None)
            if isinstance(target, ast.Name):
                bound.setdefault(target.id, []).append(None)
        for target in targets:
            if isinstance(target, ast.Name):
                bound.setdefault(target.id, []).append(value)
    return {
        name: values[0]
        for name, values in bound.items()
        if len(values) == 1
        and isinstance(values[0], ast.Constant)
        and isinstance(values[0].value, str)
    }


class _Inline(ast.NodeTransformer):
    """Replace reads of single-assignment string constants with their value."""

    def __init__(self, constants: dict[str, ast.Constant]) -> None:
        self.constants = constants
        #: names whose value was inlined somewhere (checked where it is read)
        self.inlined: set[str] = set()

    def _value(self, name: str) -> str:
        self.inlined.add(name)
        return str(self.constants[name].value)

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if isinstance(node.ctx, ast.Load) and node.id in self.constants:
            return ast.copy_location(ast.Constant(self._value(node.id)), node)
        return node

    def visit_JoinedStr(self, node: ast.JoinedStr) -> ast.expr:
        values: list[ast.expr] = []
        for value in node.values:
            if (
                isinstance(value, ast.FormattedValue)
                and value.conversion == -1
                and value.format_spec is None
                and isinstance(value.value, ast.Name)
                and value.value.id in self.constants
            ):
                values.append(ast.copy_location(ast.Constant(self._value(value.value.id)), value))
            else:
                values.append(self.visit(value))
        node.values = values
        return node


def check_source(source: str, path: str, *, owner: str, modules: Modules) -> list[Finding]:
    """Every reference to another module's tables in one module source file."""
    tree = ast.parse(source, filename=path)
    inline = _Inline(_string_constants(tree))
    tree = inline.visit(tree)
    visitor = _Visitor(path, owner=owner, modules=modules)
    # An inlined constant is judged where it is read, not where it is bound.
    visitor.skip_constants = {id(inline.constants[name]) for name in inline.inlined}
    visitor.visit(tree)
    return visitor.findings


def module_sources(root: Path) -> Iterator[tuple[str, Path]]:
    """``(owning module, file)`` for every module source file, sorted."""
    for path in sorted((root / "modules").glob("*/src/**/*.py")):
        if "__pycache__" not in path.parts:
            yield path.relative_to(root).parts[1], path


def scan(root: Path) -> list[Finding]:
    """Every cross-module table reference in the repository's module sources."""
    modules = load_modules(root)
    findings: list[Finding] = []
    for owner, path in module_sources(root):
        relative = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        findings.extend(check_source(source, relative, owner=owner, modules=modules))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan ``--root`` and print every cross-module table reference; 1 when any."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if not findings:
        print("module SQL: clean (no module names another module's tables)")
        return 0
    for finding in findings:
        print(finding.render())
    print(
        f"module SQL: {len(findings)} reference(s) to another module's tables; read them "
        "through the owner's service (ctx.services) or the document API instead"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
