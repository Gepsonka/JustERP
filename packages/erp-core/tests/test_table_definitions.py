"""One write-layer ``Table`` definition per physical table (issue #356).

A kernel table is derived from its definition (``kernel_table("core.role")``,
issue #365), in ``erp_core.tables`` when several packages write it and next to
its writer otherwise; a module declares only its own tables. This test reads
every runtime source (kernel, apps, CLI, modules) and fails when the same table
name is constructed literally in two places, so a second, drifting definition
cannot come back. Tables
built from a computed name (one per entity or ledger spec) are invisible to
that scan, so the builders of the sales and invoicing document tables and of
the invoicing tax tables are imported and their names checked here, and the
registry rejects a second definition of any of them at import time.
"""

from __future__ import annotations

import ast
import importlib
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

import pytest
from erp_core.data import Table, WriteError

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


#: Schemas whose tables have a definition to derive from.
_KERNEL_SCHEMAS = frozenset({"core", "meta", "events", "queue", "audit"})


def _is_table_call(node: ast.Call, names: tuple[str, ...] = ("Table", "kernel_table")) -> bool:
    func = node.func
    return (isinstance(func, ast.Name) and func.id in names) or (
        isinstance(func, ast.Attribute) and func.attr in names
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


def test_no_kernel_table_is_written_out() -> None:
    """The columns of a kernel table are in its definition, and nowhere else."""
    written_out = [
        f"{path.relative_to(REPO_ROOT)}:{node.lineno}"
        for _, path in _source_files()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and _is_table_call(node, ("Table",))
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and str(node.args[0].value).partition(".")[0] in _KERNEL_SCHEMAS
    ]
    assert not written_out, f"use kernel_table(...) instead: {written_out}"


def _runtime_named_tables() -> dict[str, list[Table]]:
    """The tables whose names are computed (one per document kind), by builder."""
    documents = importlib.import_module("erp_invoicing.documents")
    tax_module = importlib.import_module("erp_invoicing.tax")
    sales = importlib.import_module("erp_sales.documents")
    invoice_tables: dict[str, Table] = documents.INVOICE_WRITE_TABLES

    class _Kind:
        def __init__(self, receivable: bool) -> None:
            self.receivable = receivable

    tax = {tax_module.tax_write_table(_Kind(receivable)) for receivable in (True, False)}
    assert {table.name for table in tax} == {
        tax_module.SALES_INVOICE_TAX,
        tax_module.PURCHASE_INVOICE_TAX,
    }
    return {
        "erp_sales.documents.WRITE_TABLES": list(sales.WRITE_TABLES.values()),
        "erp_invoicing.documents.INVOICE_WRITE_TABLES": list(invoice_tables.values()),
        "erp_invoicing.tax tax tables": sorted(tax, key=lambda table: table.name),
    }


def test_runtime_named_tables_clash_with_no_literal_definition() -> None:
    """A computed name is not defined a second time, literally or by another builder."""
    literal = _definitions()
    owners: dict[str, list[str]] = defaultdict(list)
    for builder, tables in _runtime_named_tables().items():
        assert tables, builder
        for table in tables:
            owners[table.name].append(builder)
    assert len(owners) > 8  # sales and invoicing documents, their lines and the tax tables
    duplicates = {
        name: [*places, *literal.get(name, [])]
        for name, places in owners.items()
        if len(places) > 1 or name in literal
    }
    assert not duplicates, f"runtime-named tables defined twice: {duplicates}"


def test_the_registry_rejects_a_second_definition_of_a_runtime_named_table() -> None:
    """The import-time registry is what guards the computed names."""
    for tables in _runtime_named_tables().values():
        for table in tables:
            same = Table(table.name, columns=table.columns, key=table.key)
            assert same.columns == table.columns  # the same definition is accepted again
            with pytest.raises(WriteError, match="already declared"):
                Table(table.name, columns=(*table.columns, "drifted_column"), key=table.key)


@pytest.mark.parametrize("module", _defining_modules())
def test_defining_module_imports(module: str) -> None:
    """Every module that defines tables imports (the registry accepts its definitions)."""
    importlib.import_module(module)
