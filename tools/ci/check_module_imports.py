"""Fail when module code imports the API app or a private kernel name.

Modules build on the module SDK (``erp_core.sdk``, issue #347) and the
public kernel modules, never on the API app's internals: those change
with every engine refactor, and a module in its own repository
(``ARCHITECTURE.md`` §9.9) has nothing stable to pin there. This guard
reads every Python file under ``modules/`` (sources and tests) and
reports:

- any ``import erp_api`` / ``from erp_api... import ...``, and any
  string import of it: ``importlib.import_module``, ``__import__``,
  ``pytest.importorskip``, ``pkgutil.resolve_name`` (positional or
  ``name=``/``modname=``, also through a local alias such as
  ``from importlib import import_module as im``);
- any import from ``erp_core`` of a ``_private`` name or through a
  ``_private`` module (``erp_core.x._y``), and attribute access to a
  ``_private`` name on anything bound from ``erp_core``
  (``sdk.backend._x``, ``import erp_core as c; c._x``); dunder names are
  public;
- ``erp_core.testing`` outside a ``tests`` directory: module tests use it,
  module sources never do.

Module tests that need the app take it from ``erp_core.testing``
(``create_app``); engine internals are tested in the engine's own suite.
There is no allow-list: nothing in a module has a reason to reach around
the SDK.

This is a lint, not a sandbox: computed module names, ``sys.modules``,
``getattr`` with a computed name and ``exec`` are out of its reach. That is
deliberate: in-process modules are trusted code (``ARCHITECTURE.md``
§9.15); the guard keeps honest code on the stable API.

Standard library only::

    uv run python tools/ci/check_module_imports.py

Exit codes: ``0`` clean, ``1`` at least one forbidden import.
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: The API app: modules reach it only through ``erp_core.sdk``.
APP_PACKAGE = "erp_api"
#: The kernel: modules may import its public names only.
KERNEL_PACKAGE = "erp_core"
#: Directories never scanned (vendored or generated trees).
SKIPPED_PARTS = frozenset({"node_modules", ".venv", "dist", "build", "__pycache__"})
#: Kernel test helpers: allowed in module tests, never in module sources.
TESTING_PACKAGE = "erp_core.testing"
#: Calls that import a module named by a string (also under a local alias).
DYNAMIC_IMPORTS = frozenset({"import_module", "__import__", "importorskip", "resolve_name"})
#: Keyword arguments those calls take the module name from.
NAME_KEYWORDS = frozenset({"name", "modname"})


@dataclass(frozen=True, slots=True)
class Finding:
    """One forbidden import: where, and what it reached for."""

    path: str
    line: int
    target: str
    reason: str

    def render(self) -> str:
        """One report line, ``path:line: target (reason)``."""
        return f"{self.path}:{self.line}: {self.target} ({self.reason})"


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _module_findings(module: str, *, tests: bool) -> Iterator[str]:
    if _within(module, APP_PACKAGE):
        yield "modules never import the API app; use erp_core.sdk"
    elif _within(module, KERNEL_PACKAGE):
        if any(_is_private(part) for part in module.split(".")):
            yield "private kernel name; use a public erp_core name"
        elif not tests and _within(module, TESTING_PACKAGE):
            yield "erp_core.testing is for module tests only, never module sources"


def _names_findings(
    module: str, names: list[ast.alias], *, tests: bool
) -> Iterator[tuple[str, str]]:
    found = list(_module_findings(module, tests=tests))
    yield from ((module, reason) for reason in found)
    if found or not _within(module, KERNEL_PACKAGE):
        return
    for alias in names:
        qualified = f"{module}.{alias.name}"
        yield from ((qualified, reason) for reason in _module_findings(qualified, tests=tests))


def _string_argument(node: ast.Call) -> str | None:
    """The module name a dynamic import call receives (positional or keyword)."""
    candidates = [*node.args[:1], *(kw.value for kw in node.keywords if kw.arg in NAME_KEYWORDS)]
    for candidate in candidates:
        if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str):
            # ``pkgutil.resolve_name`` takes ``package.module:attr.path``.
            return candidate.value.replace(":", ".")
    return None


class _Bindings(ast.NodeVisitor):
    """Names bound to kernel objects, and local aliases of dynamic importers."""

    def __init__(self) -> None:
        self.kernel: set[str] = set()
        self.importers: set[str] = set(DYNAMIC_IMPORTS)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if _within(alias.name, KERNEL_PACKAGE):
                self.kernel.add(alias.asname or alias.name.partition(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not node.module or node.level:
            return
        for alias in node.names:
            local = alias.asname or alias.name
            if _within(node.module, KERNEL_PACKAGE):
                self.kernel.add(local)
            elif alias.name in DYNAMIC_IMPORTS:
                self.importers.add(local)


def _root_name(node: ast.expr) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _dotted(node: ast.expr) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    parts.append(node.id if isinstance(node, ast.Name) else "?")
    return ".".join(reversed(parts))


def _call_target(node: ast.Call, importers: set[str]) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        is_importer = func.attr in DYNAMIC_IMPORTS
    else:
        is_importer = isinstance(func, ast.Name) and func.id in importers
    return _string_argument(node) if is_importer else None


def check_source(source: str, path: str, *, tests: bool = False) -> list[Finding]:
    """Every forbidden import in one module file (``tests``: a module test file)."""
    tree = ast.parse(source, filename=path)
    bindings = _Bindings()
    bindings.visit(tree)
    findings: list[Finding] = []
    for node in ast.walk(tree):
        hits: list[tuple[str, str]] = []
        if isinstance(node, ast.Import):
            for alias in node.names:
                hits.extend(
                    (alias.name, reason) for reason in _module_findings(alias.name, tests=tests)
                )
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            hits.extend(_names_findings(node.module, node.names, tests=tests))
        elif (
            isinstance(node, ast.Call)
            and (target := _call_target(node, bindings.importers)) is not None
        ):
            hits.extend((target, reason) for reason in _module_findings(target, tests=tests))
        elif (
            isinstance(node, ast.Attribute)
            and _is_private(node.attr)
            and _root_name(node) in bindings.kernel
        ):
            hits.append((_dotted(node), "private kernel name; use a public erp_core name"))
        findings.extend(
            Finding(path=path, line=getattr(node, "lineno", 0), target=target, reason=reason)
            for target, reason in hits
        )
    return findings


def module_sources(root: Path) -> Iterator[Path]:
    """Python files under ``modules/`` (sources, tests, scripts), sorted."""
    for path in sorted((root / "modules").rglob("*.py")):
        if not SKIPPED_PARTS.intersection(path.relative_to(root).parts):
            yield path


def scan(root: Path) -> list[Finding]:
    """Every forbidden import in the repository's modules."""
    findings: list[Finding] = []
    for path in module_sources(root):
        relative = path.relative_to(root).as_posix()
        tests = "tests" in path.relative_to(root).parts
        findings.extend(check_source(path.read_text(encoding="utf-8"), relative, tests=tests))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan ``--root`` and print every forbidden import; 1 when there is any."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if not findings:
        print("module imports: clean (no erp_api, no private erp_core names)")
        return 0
    for finding in findings:
        print(finding.render())
    print(f"module imports: {len(findings)} forbidden import(s); see erp_core.sdk")
    return 1


if __name__ == "__main__":
    sys.exit(main())
