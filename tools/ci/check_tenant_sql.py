"""Fail when Python code runs tenant-table SQL without a tenant predicate.

Tenant isolation lives in the engine, not in Postgres row-level security
(issue #343, ``ARCHITECTURE.md`` §6.4). This guard reads every SQL literal
in the runtime Python sources (kernel, apps, modules, CLI) and proves with
:func:`erp_core.data.tenant_sql.analyze` that each reference to a tenant
table is anchored to the tenant (``alias.tenant_id = $n``, a join to an
anchored table, or a ``tenant_id`` insert column fed from ``$n``).

A "SQL literal" is a maximal string expression — a constant, implicit or
``+`` concatenation, or f-string — that starts with ``SELECT``/``WITH``/
``INSERT``/``UPDATE``/``DELETE`` and names a relation. f-string
placeholders become opaque identifiers, so a dynamic table name counts as a
tenant table and a dynamic ``WHERE`` cannot prove anything.

Module code must also not reach around the tenant-scoped connection
(``get_pool()``, ``pool.acquire()``, ``asyncpg.connect()``,
``TenantConnection.unscoped``): that bypasses the runtime guard.

What the static check cannot prove is listed, per function, in
``tools/ci/tenant_sql_allowlist.toml`` with a reason and the number of
findings the function has, so new SQL in an allow-listed function fails. Those functions build
their SQL dynamically from tenant-scoped pieces (the store, the filter
compiler, the generic API), run cross-tenant platform work on purpose
(tenant creation, the worker's dispatcher) or read global tables. Every
query they run in tests still goes through the runtime guard. An entry
that no longer matches a finding fails the check, so the list cannot rot.

Run with the project environment::

    uv run python tools/ci/check_tenant_sql.py

Exit codes: ``0`` clean, ``1`` at least one unproven query or an allow-list
problem (stale entry, changed finding count, reason not a sentence).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from erp_core.data.tenant_sql import analyze, register_tenant_function

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "tools" / "ci" / "tenant_sql_allowlist.toml"

#: Runtime sources: tests seed through admin connections on purpose.
SOURCE_GLOBS = (
    "packages/*/src/**/*.py",
    "apps/*/src/**/*.py",
    "modules/*/src/**/*.py",
    "tools/erp-cli/src/**/*.py",
)

SQL_START = re.compile(r"^\s*\(?\s*(SELECT|WITH|INSERT|UPDATE|DELETE)\b", re.IGNORECASE)
#: A relation keyword, or a schema-qualified function call (``SELECT
#: core.fn($1)`` names no table but may read tenant rows).
SQL_BODY = re.compile(r"\b(FROM|INTO|SET|JOIN)\b|\b\w+\.\w+\s*\(", re.IGNORECASE)
_BYPASS_CALLS = frozenset({"get_pool", "get_naming_pool", "acquire", "connect", "create_pool"})


@dataclass(frozen=True)
class Finding:
    """One query that is not provably tenant-scoped."""

    path: str
    scope: str
    line: int
    message: str

    def render(self) -> str:
        """The finding as a ``path:line [scope] message`` report line."""
        return f"{self.path}:{self.line} [{self.scope}] {self.message}"


MAX_VARIANTS = 16


class TooManyVariantsError(Exception):
    """A string expression forks into more texts than the guard analyses."""


def fold_string(node: ast.expr, holes: list[int] | None = None) -> list[str]:
    """Every text a string expression can take; non-literal parts become holes.

    f-string placeholders and non-literal operands of a ``+`` concatenation
    (a variable holding a WHERE clause, a helper call) become opaque
    ``__fxN__`` identifiers: a dynamic table name then counts as a tenant
    table and a dynamic condition proves nothing. A conditional operand
    (``" AND x = $2" if wanted else ""``) yields one text per branch, so
    every variant the code can run is analysed.
    """
    counter = holes if holes is not None else [0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            "".join(
                value.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str)
                else _hole(counter)
                for value in node.values
            )
        ]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        lefts, rights = fold_string(node.left, counter), fold_string(node.right, counter)
        if len(lefts) * len(rights) > MAX_VARIANTS:
            raise TooManyVariantsError
        return [left + right for left in lefts for right in rights]
    if isinstance(node, ast.IfExp):
        variants = [*fold_string(node.body, counter), *fold_string(node.orelse, counter)]
        if len(variants) > MAX_VARIANTS:
            raise TooManyVariantsError
        return variants
    return [f" {_hole(counter)} "]


def _hole(counter: list[int]) -> str:
    counter[0] += 1
    return f"__fx{counter[0]}__"


def is_string_expr(node: ast.AST) -> bool:
    """A string literal, f-string, or a ``+`` concatenation with one of them."""
    if isinstance(node, ast.IfExp):
        return is_string_expr(node.body) or is_string_expr(node.orelse)
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    return (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Add)
        and (is_string_expr(node.left) or is_string_expr(node.right))
    )


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str, *, module_code: bool) -> None:
        self.path = path
        self.module_code = module_code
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
        if self.module_code:
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if name in _BYPASS_CALLS:
                self._add(node, f"{name}() bypasses the tenant-scoped connection")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self.module_code and node.attr == "unscoped":
            self._add(node, "TenantConnection.unscoped bypasses the tenant guard")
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
        violations: list[str] = []
        try:
            texts = fold_string(node)
        except TooManyVariantsError:
            literals = [
                c.value
                for c in ast.walk(node)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            ]
            if not any(SQL_START.match(text) for text in literals):
                return
            self._add(
                node,
                f"SQL forks into more than {MAX_VARIANTS} conditional variants; build it "
                "from fewer conditional fragments so every variant is analysed",
            )
            return
        for text in texts:
            if SQL_START.match(text) and SQL_BODY.search(text):
                violations.extend(v for v in analyze(text).violations if v not in violations)
        for violation in violations:
            self._add(node, violation)

    def _add(self, node: ast.AST, message: str) -> None:
        line = getattr(node, "lineno", 0)
        self.findings.append(Finding(self.path, self.scope, line, message))


def _register_declared_functions(trees: list[ast.Module]) -> None:
    """Apply the ``register_tenant_function("schema.fn", tenant_arg=N)`` calls statically.

    Modules declare their tenant-taking SQL functions at import time; the
    guard does not import module code, so it reads the same declarations
    from the source before analysing any SQL.
    """
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "register_tenant_function" or not node.args:
                continue
            target = node.args[0]
            arg = next((k.value for k in node.keywords if k.arg == "tenant_arg"), None)
            if (
                isinstance(target, ast.Constant)
                and isinstance(target.value, str)
                and isinstance(arg, ast.Constant)
                and isinstance(arg.value, int)
            ):
                register_tenant_function(target.value, tenant_arg=arg.value)


def scan(root: Path) -> list[Finding]:
    """Every unproven tenant query (before the allow-list) under ``root``."""
    sources: list[tuple[str, ast.Module]] = []
    seen: set[Path] = set()
    for pattern in SOURCE_GLOBS:
        for file in sorted(root.glob(pattern)):
            if file in seen or "/tests/" in file.as_posix():
                continue
            seen.add(file)
            relative = file.relative_to(root).as_posix()
            sources.append(
                (relative, ast.parse(file.read_text(encoding="utf-8"), filename=relative))
            )
    _register_declared_functions([tree for _path, tree in sources])
    findings: list[Finding] = []
    for relative, tree in sources:
        visitor = _Visitor(relative, module_code=relative.startswith("modules/"))
        visitor.visit(tree)
        findings.extend(visitor.findings)
    return findings


@dataclass(frozen=True)
class AllowEntry:
    """One allow-list entry: a (path, scope) pair with the reason it is exempt."""

    path: str
    scope: str
    reason: str
    #: how many findings the function is expected to have; new SQL in an
    #: allow-listed function changes the count and fails the guard
    findings: int = 0


def load_allowlist(path: Path) -> list[AllowEntry]:
    """Read the allow-list TOML (an empty list when the file does not exist)."""
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    entries: list[AllowEntry] = []
    for raw in data.get("allow", []):
        reason = str(raw.get("reason", "")).strip()
        entries.append(
            AllowEntry(str(raw["path"]), str(raw["scope"]), reason, int(raw.get("findings", 0)))
        )
    return entries


def evaluate(findings: list[Finding], entries: list[AllowEntry]) -> tuple[list[Finding], list[str]]:
    """Split into (unallowed findings, allow-list problems).

    An entry is a problem when it matches no finding (stale), when the
    function's finding count differs from ``findings`` (new or removed SQL
    in an allow-listed function must be reviewed), or when its reason is not
    a full sentence.
    """
    by_key = {(e.path, e.scope): e for e in entries}
    counts: dict[tuple[str, str], int] = {}
    remaining: list[Finding] = []
    for finding in findings:
        key = (finding.path, finding.scope)
        if key in by_key:
            counts[key] = counts.get(key, 0) + 1
        else:
            remaining.append(finding)
    problems: list[str] = []
    for entry in entries:
        where = f"{entry.path} [{entry.scope}]"
        found = counts.get((entry.path, entry.scope), 0)
        if not found:
            problems.append(f"STALE allow-list entry (no finding left): {where}")
        elif found != entry.findings:
            problems.append(
                f"allow-list entry expects {entry.findings} finding(s), found {found}: {where}"
            )
        if not entry.reason.endswith(".") or not entry.reason[:1].isupper():
            problems.append(f"allow-list reason must be a full sentence: {where}")
    return remaining, problems


def _iter_report(remaining: list[Finding], problems: list[str]) -> Iterator[str]:
    for finding in remaining:
        yield f"UNSCOPED {finding.render()}"
    yield from problems


def main(argv: list[str] | None = None) -> int:
    """Scan the tree and print every unscoped query; exit 1 when any remains."""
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
    lines = list(_iter_report(remaining, problems))
    for line in lines:
        print(line)
    if lines:
        print(
            f"\n{len(remaining)} unscoped tenant quer(ies), {len(problems)} allow-list "
            "problem(s). Add the tenant predicate "
            "(alias.tenant_id = $n), or, when the query is provably scoped another way, an "
            f"entry with a reason in {ALLOWLIST.relative_to(ROOT)}.",
            file=sys.stderr,
        )
        return 1
    print(f"tenant SQL guard: {len(findings)} allow-listed finding(s), no unscoped query")
    return 0


if __name__ == "__main__":
    sys.exit(main())
