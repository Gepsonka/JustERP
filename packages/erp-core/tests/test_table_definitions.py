"""One write-layer ``Table`` definition per physical table (issue #356).

Kernel tables written by several packages live in ``erp_core.tables``;
a table with one writer is declared next to it, and a module declares only
its own tables. This test reads every runtime source (kernel, apps, CLI,
modules) and fails when the same table name is constructed literally in
two places, so a second, drifting definition cannot come back. Tables
built from a computed name (one per entity or ledger spec) are skipped.
"""

from __future__ import annotations

import ast
import importlib
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

#: Source roots of runtime code (tests are not scanned: they may declare
#: throwaway tables of their own).
SOURCE_ROOTS: tuple[str, ...] = (
    "packages/*/src",
    "apps/*/src",
    "tools/erp-cli/src",
    "modules/*/src",
)

#: Directories never scanned (vendored or generated trees).
_SKIPPED_PARTS = frozenset({"node_modules", ".venv", "__pycache__"})


def _source_files() -> Iterator[tuple[Path, Path]]:
    for pattern in SOURCE_ROOTS:
        for root in sorted(REPO_ROOT.glob(pattern)):
            for path in sorted(root.rglob("*.py")):
                if _SKIPPED_PARTS.isdisjoint(path.parts):
                    yield root, path


def _is_table_call(node: ast.Call) -> bool:
    func = node.func
    return (isinstance(func, ast.Name) and func.id == "Table") or (
        isinstance(func, ast.Attribute) and func.attr == "Table"
    )


def _literal_tables(path: Path) -> Iterator[tuple[str, int]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_table_call(node) or not node.args:
            continue
        name = node.args[0]
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            yield name.value, node.lineno


def _definitions() -> dict[str, list[str]]:
    found: dict[str, list[str]] = defaultdict(list)
    for _, path in _source_files():
        for name, line in _literal_tables(path):
            found[name].append(f"{path.relative_to(REPO_ROOT)}:{line}")
    return found


def _defining_modules() -> list[str]:
    modules: list[str] = []
    for root, path in _source_files():
        if any(True for _ in _literal_tables(path)):
            parts = path.relative_to(root).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            modules.append(".".join(parts))
    return modules


def test_sources_define_tables() -> None:
    """The scan finds the kernel home (a guard against a silently empty walk)."""
    found = _definitions()
    homes = [place.rpartition(":")[0] for place in found["core.role"]]
    assert homes == ["packages/erp-core/src/erp_core/tables.py"]
    assert len(found) > 20


def test_each_table_is_defined_once() -> None:
    """No table name is constructed literally in two places."""
    duplicates = {name: places for name, places in _definitions().items() if len(places) > 1}
    assert not duplicates, (
        "tables defined more than once (import the one definition):\n"
        + "\n".join(f"  {name}: {', '.join(places)}" for name, places in sorted(duplicates.items()))
    )


@pytest.mark.parametrize("module", _defining_modules())
def test_defining_module_imports(module: str) -> None:
    """Every module that defines tables imports (the registry accepts its definitions)."""
    importlib.import_module(module)
