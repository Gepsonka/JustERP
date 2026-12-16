"""Fail when module code imports the API app or a private kernel name.

Modules build on the module SDK (``erp_core.sdk``, issue #347) and the
public kernel modules, never on the API app's internals: those change
with every engine refactor, and a module in its own repository
(``ARCHITECTURE.md`` §9.9) has nothing stable to pin there. This guard
reads every Python file under ``modules/`` (sources and tests) and
reports:

- any ``import erp_api`` / ``from erp_api... import ...``, and any
  ``importlib.import_module("erp_api...")`` / ``__import__("erp_api...")``;
- any import from ``erp_core`` of a ``_private`` name or through a
  ``_private`` module (``erp_core.x._y``); dunder names are public.

Module tests that need the app take it from ``erp_core.testing``
(``create_app``); engine internals are tested in the engine's own suite.
There is no allow-list: nothing in a module has a reason to reach around
the SDK.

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
#: Calls that import a module named by a string.
DYNAMIC_IMPORTS = frozenset({"import_module", "__import__"})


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


def _module_findings(module: str) -> Iterator[str]:
    if _within(module, APP_PACKAGE):
        yield "modules never import the API app; use erp_core.sdk"
    elif _within(module, KERNEL_PACKAGE) and any(_is_private(part) for part in module.split(".")):
        yield "private kernel module; use a public erp_core name"


def _names_findings(module: str, names: list[ast.alias]) -> Iterator[tuple[str, str]]:
    yield from ((module, reason) for reason in _module_findings(module))
    if _within(module, APP_PACKAGE) or not _within(module, KERNEL_PACKAGE):
        return
    for alias in names:
        if _is_private(alias.name):
            yield f"{module}.{alias.name}", "private kernel name; use a public erp_core name"


def _dynamic_target(node: ast.Call) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if name not in DYNAMIC_IMPORTS or not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def check_source(source: str, path: str) -> list[Finding]:
    """Every forbidden import in one module file."""
    findings: list[Finding] = []
    for node in ast.walk(ast.parse(source, filename=path)):
        hits: list[tuple[str, str]] = []
        if isinstance(node, ast.Import):
            for alias in node.names:
                hits.extend((alias.name, reason) for reason in _module_findings(alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            hits.extend(_names_findings(node.module, node.names))
        elif isinstance(node, ast.Call) and (target := _dynamic_target(node)) is not None:
            hits.extend((target, reason) for reason in _module_findings(target))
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
        findings.extend(check_source(path.read_text(encoding="utf-8"), relative))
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
