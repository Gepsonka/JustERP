"""Fail when a component's code names a table its declaration does not list (issue #362).

Postgres holds one application role, so which part of the backend may reach
which tables is declared in the data layer
(:data:`erp_core.data.components.COMPONENT_ACCESS`) and enforced there at run
time. This guard is the static half: it reads every Python source file under
``apps/*/src``, ``packages/*/src``, ``modules/*/src`` and ``tools/erp-cli/src``,
finds the component the file belongs to
(:data:`~erp_core.data.components.COMPONENT_CODE`), and reports:

- every schema-qualified table an SQL literal references (the same literal
  folding and parser as ``check_module_sql.py``: constants, ``+`` and
  implicit concatenation, f-strings, single-assignment string constants
  inlined where they are read);
- every :class:`~erp_core.data.Table` declared with a literal name;

when the component may not reach it. No component may reach the sign-in
service's ``identity`` schema. Test helpers (``erp_core.testing``) are
outside every component. There is no allow-list: change the declaration in
``erp_core/data/components.py`` (reviewed like any access rule) or move the
code to the component that owns the table. Like the other SQL guards this
is a lint: a table name computed at run time is out of its reach, which is
what the run-time check is for.

Run with the project environment::

    uv run python tools/ci/check_component_tables.py

Exit codes: ``0`` clean, ``1`` at least one refused table.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from check_module_sql import _Inline, _string_constants, sql_tables
from check_tenant_sql import SQL_BODY, SQL_START, TooManyVariantsError, fold_string, is_string_expr
from erp_core.data.components import COMPONENT_ACCESS, Component, component_of

ROOT = Path(__file__).resolve().parents[2]

#: Source trees the guard reads.
SOURCE_GLOBS: tuple[str, ...] = (
    "apps/*/src/**/*.py",
    "packages/*/src/**/*.py",
    "modules/*/src/**/*.py",
    "tools/erp-cli/src/**/*.py",
)

#: Code outside every component: test helpers that seed any table on purpose.
EXEMPT_PREFIXES: tuple[str, ...] = ("packages/erp-core/src/erp_core/testing/",)

_QUALIFIED = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class Finding:
    """One table a file's component may not reach."""

    path: str
    line: int
    component: Component
    table: str

    def render(self) -> str:
        """One report line."""
        return f"{self.path}:{self.line}: {self.component.value} may not reach {self.table}"


def _texts(node: ast.expr) -> list[str]:
    try:
        return fold_string(node)
    except TooManyVariantsError:
        return [
            child.value
            for child in ast.walk(node)
            if isinstance(child, ast.Constant) and isinstance(child.value, str)
        ]


class _Collector(ast.NodeVisitor):
    """Every ``(line, schema.table)`` a source file references."""

    def __init__(self) -> None:
        self.found: list[tuple[int, str]] = []
        self._inner: set[int] = set()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name == "Table" and node.args:
            first = node.args[0]
            if (
                isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and _QUALIFIED.match(first.value.lower())
            ):
                self.found.append((node.lineno, first.value.lower()))
        self.generic_visit(node)

    def _maybe_sql(self, node: ast.expr) -> None:
        if id(node) in self._inner or not is_string_expr(node):
            self.generic_visit(node)
            return
        for child in ast.walk(node):
            if child is not node:
                self._inner.add(id(child))
        for text in _texts(node):
            if SQL_START.match(text) and SQL_BODY.search(text):
                for schema, table in sql_tables(text):
                    self.found.append((getattr(node, "lineno", 0), f"{schema}.{table}"))

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._maybe_sql(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._maybe_sql(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self._maybe_sql(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        self._maybe_sql(node)


def tables_in_source(source: str, path: str) -> list[tuple[int, str]]:
    """Every ``(line, schema.table)`` one source file references, in order."""
    tree = ast.parse(source, filename=path)
    tree = _Inline(_string_constants(tree)).visit(tree)
    collector = _Collector()
    collector.visit(tree)
    return sorted(set(collector.found))


def check_source(source: str, path: str, component: Component) -> list[Finding]:
    """The tables in one source file that ``component`` may not reach."""
    access = COMPONENT_ACCESS[component]
    return [
        Finding(path, line, component, table)
        for line, table in tables_in_source(source, path)
        if not access.allows(table)
    ]


def sources(root: Path) -> Iterator[tuple[str, Component, Path]]:
    """``(relative path, component, file)`` for every guarded source file."""
    seen: set[Path] = set()
    for pattern in SOURCE_GLOBS:
        for path in sorted(root.glob(pattern)):
            if path in seen or "__pycache__" in path.parts:
                continue
            seen.add(path)
            relative = path.relative_to(root).as_posix()
            if relative.startswith(EXEMPT_PREFIXES):
                continue
            component = component_of(relative)
            if component is not None:
                yield relative, component, path


def scan(root: Path) -> list[Finding]:
    """Every refused table reference in the repository's sources."""
    findings: list[Finding] = []
    for relative, component, path in sources(root):
        findings.extend(check_source(path.read_text(encoding="utf-8"), relative, component))
    return findings


def report(root: Path) -> dict[Component, dict[str, set[str]]]:
    """Every table each component's code references, with the files (``--report``)."""
    usage: dict[Component, dict[str, set[str]]] = {}
    for relative, component, path in sources(root):
        for _, table in tables_in_source(path.read_text(encoding="utf-8"), relative):
            usage.setdefault(component, {}).setdefault(table, set()).add(relative)
    return usage


def main(argv: list[str] | None = None) -> int:
    """Scan ``--root``; print every refused table reference; 1 when any."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--report", action="store_true", help="list every table each component references"
    )
    args = parser.parse_args(argv)
    if args.report:
        for component, tables in sorted(report(args.root).items()):
            print(f"[{component.value}]")
            for table, paths in sorted(tables.items()):
                print(f"  {table}: {', '.join(sorted(paths))}")
        return 0
    findings = scan(args.root)
    if not findings:
        print("component tables: clean (every component stays within its declaration)")
        return 0
    for finding in findings:
        print(finding.render())
    print(
        f"component tables: {len(findings)} reference(s) outside the component's declaration"
        " (erp_core/data/components.py)"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
