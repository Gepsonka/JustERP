"""Fail when module code imports the API app, a private kernel name or another module.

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
  module sources never do;
- in module sources, any import of **another module's package** (issue
  #348): a module reaches another module's functionality through the
  service or feature that module provides (``ctx.services``,
  ``ctx.features``), never through its code. Module packages are the
  ``modules/<name>/src/<package>`` directories. Module tests may import
  other modules: they compose modules in the workspace on purpose
  (parity checks, enabling a country pack).

- in module sources, a ``skip_workflow=`` whose value is not a literal
  reason, or a ``**`` spread on ``submit_document`` or ``cancel_document``
  that could carry it (issue #410): the option lets system code submit past an approval
  workflow, so nothing a user sent may ever reach it.

Module tests that need the app take it from ``erp_core.testing``
(``create_app``); engine internals are tested in the engine's own suite.
There is no allow-list: nothing in a module has a reason to reach around
the SDK or into another module.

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
#: The SDK option that submits or cancels past an approval workflow.
SYSTEM_OPTION = "skip_workflow"
SYSTEM_OPTION_REASON = "takes a literal reason only, so no user input can skip a workflow"
#: The calls that take it: their keywords are written out, never spread.
SYSTEM_OPTION_CALLS = frozenset({"submit_document", "cancel_document"})
#: Why another module's package is out of reach.
CROSS_MODULE_REASON = (
    "another module's package; use the service or feature it provides (ctx.services, ctx.features)"
)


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


@dataclass(frozen=True, slots=True)
class Boundary:
    """Which packages are other modules' code for the file being checked."""

    own: str | None = None
    modules: frozenset[str] = frozenset()

    def foreign(self, module: str) -> bool:
        """Whether ``module`` lives in another module's package."""
        top = module.partition(".")[0]
        return top in self.modules and top != self.own


_NO_BOUNDARY = Boundary()


def _module_findings(
    module: str, *, tests: bool, boundary: Boundary = _NO_BOUNDARY
) -> Iterator[str]:
    if not tests and boundary.foreign(module):
        yield CROSS_MODULE_REASON
    elif _within(module, APP_PACKAGE):
        yield "modules never import the API app; use erp_core.sdk"
    elif _within(module, KERNEL_PACKAGE):
        if any(_is_private(part) for part in module.split(".")):
            yield "private kernel name; use a public erp_core name"
        elif not tests and _within(module, TESTING_PACKAGE):
            yield "erp_core.testing is for module tests only, never module sources"


def _names_findings(
    module: str, names: list[ast.alias], *, tests: bool, boundary: Boundary
) -> Iterator[tuple[str, str]]:
    found = list(_module_findings(module, tests=tests, boundary=boundary))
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
        self.system_calls: set[str] = set()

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
                if alias.name in SYSTEM_OPTION_CALLS:
                    self.system_calls.add(local)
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


def _is_reason(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(node.value.strip())
    )


def _system_option_findings(node: ast.Call, bindings: _Bindings) -> Iterator[tuple[str, str]]:
    """``skip_workflow=`` without a literal reason, or a spread that could hide one."""
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    takes_option = name in SYSTEM_OPTION_CALLS or name in bindings.system_calls
    for keyword in node.keywords:
        if keyword.arg == SYSTEM_OPTION and not _is_reason(keyword.value):
            yield SYSTEM_OPTION, SYSTEM_OPTION_REASON
        elif keyword.arg is None and takes_option:
            yield (
                f"{name}(**...)",
                f"write its arguments out: {SYSTEM_OPTION} {SYSTEM_OPTION_REASON}",
            )


def check_source(
    source: str, path: str, *, tests: bool = False, boundary: Boundary = _NO_BOUNDARY
) -> list[Finding]:
    """Every forbidden import in one module file.

    ``tests`` marks a module test file; ``boundary`` names the file's own
    package and every module package (for the cross-module rule).
    """
    tree = ast.parse(source, filename=path)
    bindings = _Bindings()
    bindings.visit(tree)
    findings: list[Finding] = []
    for node in ast.walk(tree):
        hits: list[tuple[str, str]] = []
        if isinstance(node, ast.Import):
            for alias in node.names:
                hits.extend(
                    (alias.name, reason)
                    for reason in _module_findings(alias.name, tests=tests, boundary=boundary)
                )
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            hits.extend(_names_findings(node.module, node.names, tests=tests, boundary=boundary))
        elif (
            isinstance(node, ast.Call)
            and (target := _call_target(node, bindings.importers)) is not None
        ):
            hits.extend(
                (target, reason)
                for reason in _module_findings(target, tests=tests, boundary=boundary)
            )
        elif (
            isinstance(node, ast.Attribute)
            and _is_private(node.attr)
            and _root_name(node) in bindings.kernel
        ):
            hits.append((_dotted(node), "private kernel name; use a public erp_core name"))
        if isinstance(node, ast.Call) and not tests:
            hits.extend(_system_option_findings(node, bindings))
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


def module_packages(root: Path) -> dict[str, str]:
    """Each module's Python package, keyed by module directory (``modules/<dir>/src/<pkg>``)."""
    packages: dict[str, str] = {}
    for init in sorted((root / "modules").glob("*/src/*/__init__.py")):
        packages[init.parents[2].name] = init.parent.name
    return packages


def scan(root: Path) -> list[Finding]:
    """Every forbidden import in the repository's modules."""
    packages = module_packages(root)
    every = frozenset(packages.values())
    findings: list[Finding] = []
    for path in module_sources(root):
        parts = path.relative_to(root).parts
        relative = path.relative_to(root).as_posix()
        boundary = Boundary(own=packages.get(parts[1]), modules=every)
        findings.extend(
            check_source(
                path.read_text(encoding="utf-8"),
                relative,
                tests="tests" in parts,
                boundary=boundary,
            )
        )
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan ``--root`` and print every forbidden import; 1 when there is any."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if not findings:
        print(
            "module imports: clean (no erp_api, no private erp_core names, "
            "no other module's package, no computed skip_workflow)"
        )
        return 0
    for finding in findings:
        print(finding.render())
    print(
        f"module imports: {len(findings)} forbidden import(s); see erp_core.sdk and "
        "the module services (ctx.services, ctx.features)"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
