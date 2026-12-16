"""Fail when Python code writes to the database outside the engine's data layer.

Every INSERT, UPDATE and DELETE goes through :mod:`erp_core.data.writes`
(issue #356, ``ARCHITECTURE.md`` §6.7): the layer builds the statement from
a declared table, injects the tenant and fires the table's before/after
write hooks, which is what lets rules move out of database triggers. A
write statement written by hand bypasses the hooks.

This guard reads every SQL literal in the runtime Python sources (kernel,
apps, modules, CLI), with the same string folding as the tenant SQL guard
(``tools/ci/check_tenant_sql.py``), and reports each one that writes:
``INSERT INTO``, ``UPDATE ... SET``, ``DELETE FROM``, ``MERGE INTO``,
``TRUNCATE`` and ``COPY ... FROM``. It also reports the asyncpg COPY helpers
that load rows (``copy_records_to_table``, ``copy_to_table``). The data
layer itself (``packages/erp-core/src/erp_core/data/``) is out of scope;
migrations are ``.sql`` files and never scanned.

Statements the write API cannot express (``INSERT ... SELECT``, a queue
claim with ``FOR UPDATE SKIP LOCKED``, a retention purge) run through the
one escape hatch, :func:`erp_core.data.raw_write`, which still fires the
table's hooks. Each such function is listed in
``tools/ci/raw_write_allowlist.toml`` with a reason and the exact number of
findings it has, so a new raw write fails until it is reviewed. An entry
that no longer matches a finding fails the check, so the list cannot rot.

Run with the project environment::

    uv run python tools/ci/check_raw_writes.py

Exit codes: ``0`` clean, ``1`` at least one raw write or an allow-list
problem (stale entry, changed finding count, reason not a sentence).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

from check_tenant_sql import (
    SOURCE_GLOBS,
    Finding,
    TooManyVariantsError,
    evaluate,
    fold_string,
    is_string_expr,
    load_allowlist,
)

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "tools" / "ci" / "raw_write_allowlist.toml"

#: The data layer: the only place that builds write statements.
DATA_LAYER = "packages/erp-core/src/erp_core/data/"

#: Leading noise before the statement keyword: whitespace, ``(``, ``--`` and ``/* */`` comments.
LEADING_NOISE = re.compile(r"^(?:\s+|\(|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)

#: A string that starts like a statement (a CTE may carry the write).
WRITE_SQL_START = re.compile(
    r"(SELECT|WITH|INSERT|UPDATE|DELETE|MERGE|TRUNCATE|COPY)\b", re.IGNORECASE
)

#: One part of a table reference: a bare or quoted identifier, or a
#: placeholder a template fills in (``__fxN__`` f-string holes, ``%s``,
#: ``{table}``).
_NAME = r'(?:"[^"]*"|[\w%{}]+)'

#: A SQL-shaped table reference after the verb: ``schema.table`` (either part
#: may be quoted or a placeholder), a quoted name, or a lone placeholder. A
#: bare word is not enough, so prose such as "Delete from the list" or
#: "Update the plan set up" is no write; every table of the platform is
#: schema-qualified, so no real statement is missed.
_TARGET = rf'(?:{_NAME}\.{_NAME}|"[^"]*"|%s|%\(\w+\)s|\{{[^}}]*\}}|__fx\d+__)'

#: The write itself, anywhere in the statement (``WITH moved AS (DELETE ...)``).
#: ``UPDATE ... SET`` only needs something after ``SET``: the assignments may
#: be an expression (``n = n + 1``), ``NULL`` or a placeholder.
WRITE = re.compile(
    rf"\b(?P<verb>(?:INSERT\s+INTO\s+{_TARGET}"
    rf"|DELETE\s+FROM\s+(?:ONLY\s+)?{_TARGET}"
    rf"|MERGE\s+INTO\s+(?:ONLY\s+)?{_TARGET}"
    rf"|TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?{_TARGET}"
    rf"|COPY\s+{_TARGET}(?:\s*\([^)]*\))?\s+FROM)(?!\w)"
    rf"|UPDATE\s+(?:ONLY\s+)?{_TARGET}(?:\s+(?:AS\s+)?(?!SET\b)\w+)?\s+SET(?!\w)\s*\S)",
    re.IGNORECASE,
)

#: asyncpg helpers that load rows into a table without a statement text.
COPY_CALLS = frozenset({"copy_records_to_table", "copy_to_table"})


def write_verb(text: str) -> str | None:
    """The write keyword of ``text`` when it is a write statement, else ``None``."""
    statement = LEADING_NOISE.sub("", text, count=1)
    if not WRITE_SQL_START.match(statement):
        return None
    match = WRITE.search(statement)
    return match.group("verb").split()[0].upper() if match else None


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.stack: list[str] = []
        self.findings: list[Finding] = []
        self._inner: set[int] = set()
        self._docstrings: set[int] = set()

    @property
    def scope(self) -> str:
        return ".".join(name for name in self.stack if name) or "<module>"

    def _visit_scope(self, node: ast.AST, name: str) -> None:
        body = getattr(node, "body", [])
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            self._docstrings.add(id(body[0].value))
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_Module(self, node: ast.Module) -> None:
        self._visit_scope(node, "")
        self.stack.clear()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scope(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scope(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scope(node, node.name)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in COPY_CALLS:
            self._add(node, f"{func.attr}() loads rows outside the data layer")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._maybe_sql(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._maybe_sql(node)

    def visit_Constant(self, node: ast.Constant) -> None:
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
        verbs = sorted({verb for text in texts if (verb := write_verb(text))})
        if verbs:
            self._add(
                node,
                f"raw {'/'.join(verbs)} outside the data layer: use erp_core.data.writes "
                "(or raw_write, allow-listed with a reason)",
            )

    def _add(self, node: ast.AST, message: str) -> None:
        self.findings.append(Finding(self.path, self.scope, getattr(node, "lineno", 0), message))


def check_source(source: str, path: str) -> list[Finding]:
    """The raw writes in one Python source."""
    visitor = _Visitor(path)
    visitor.visit(ast.parse(source, filename=path))
    return visitor.findings


def scan(root: Path) -> list[Finding]:
    """Every raw write (before the allow-list) under ``root``."""
    findings: list[Finding] = []
    seen: set[Path] = set()
    for pattern in SOURCE_GLOBS:
        for file in sorted(root.glob(pattern)):
            relative = file.relative_to(root).as_posix()
            if file in seen or "/tests/" in relative or relative.startswith(DATA_LAYER):
                continue
            seen.add(file)
            findings.extend(check_source(file.read_text(encoding="utf-8"), relative))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan the tree and print every raw write; exit 1 when any is not allow-listed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--allowlist", type=Path, default=ALLOWLIST)
    parser.add_argument(
        "--list", action="store_true", help="print every finding, allow-listed or not"
    )
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if args.list:
        for finding in findings:
            print(finding.render())
        return 0
    remaining, problems = evaluate(findings, load_allowlist(args.allowlist))
    for finding in remaining:
        print(f"RAW WRITE {finding.render()}")
    for problem in problems:
        print(problem)
    if remaining or problems:
        print(
            f"\n{len(remaining)} raw write(s), {len(problems)} allow-list problem(s). Write "
            "through erp_core.data.writes (insert, update, delete, upsert, ...), or, for a "
            "statement it cannot express, through raw_write with an entry and a reason in "
            f"{ALLOWLIST.relative_to(ROOT)}.",
            file=sys.stderr,
        )
        return 1
    print(f"raw write guard: {len(findings)} allow-listed finding(s), no other raw write")
    return 0


if __name__ == "__main__":
    sys.exit(main())
