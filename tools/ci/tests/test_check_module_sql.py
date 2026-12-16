"""The CI module SQL boundary guard (issue #348): clean on the repository, loud on a violation."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_module_sql as guard  # noqa: E402

_MODULES = guard.Modules(
    schemas=frozenset({"invoicing", "accounting", "sales", "masterdata"}),
    features=frozenset({"masterdata.currency", "sales.invoice_sources"}),
)


def _tables(source: str) -> list[str]:
    findings = guard.check_source(source, "m.py", owner="invoicing", modules=_MODULES)
    return [finding.table for finding in findings]


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


@pytest.mark.parametrize(
    ("source", "tables"),
    [
        ('q = "SELECT id FROM accounting.account WHERE tenant_id = $1"', ["accounting.account"]),
        (
            (
                'q = ("SELECT 1 FROM invoicing.sales_invoice i"\n'
                '     " JOIN accounting.gl_entry g ON g.source_id = i.id")'
            ),
            ["accounting.gl_entry"],
        ),
        (
            'q = "SELECT 1 FROM invoicing.x WHERE id IN (SELECT id FROM sales.sales_order)"',
            ["sales.sales_order"],
        ),
        ('q = "SELECT 1 FROM invoicing.x a, masterdata.currency c"', ["masterdata.currency"]),
        ('q = "UPDATE sales.sales_order SET status = $1"', ["sales.sales_order"]),
        ('q = "INSERT INTO accounting.account (id) VALUES ($1)"', ["accounting.account"]),
        ('q = f"DELETE FROM sales.delivery_note WHERE id = {x}"', ["sales.delivery_note"]),
        (
            'q = "SELECT 1 FROM " + ("sales.sales_order" if a else "invoicing.x")',
            ["sales.sales_order"],
        ),
        # A table name kept in a constant and spliced into an f-string.
        (
            'TABLE = "sales.sales_order_line"\nq = f"SELECT 1 FROM {TABLE}"',
            ["sales.sales_order_line"],
        ),
    ],
)
def test_references_to_another_modules_tables_are_reported(source: str, tables: list[str]) -> None:
    assert _tables(source) == tables


@pytest.mark.parametrize(
    "source",
    [
        'q = "SELECT id FROM invoicing.sales_invoice WHERE tenant_id = $1"',
        'q = "SELECT slug FROM core.tenant WHERE id = $1"',
        'q = "SELECT key FROM meta.entity WHERE is_active"',
        # Feature and service ids share the module prefix but are not tables.
        'FEATURE = "masterdata.currency"',
        'SERVICE = "sales.invoice_sources"',
        # Entity keys are PascalCase, not table names.
        'ENTITY = "sales.SalesOrder"',
        # An unknown schema is not a module's schema.
        'q = "SELECT 1 FROM reporting_tmp.thing"',
        # Prose mentioning a table is not SQL.
        'MESSAGE = "read accounting.account through the service"',
        'def f():\n    """Reads sales.sales_order through the service."""',
    ],
)
def test_own_kernel_feature_and_prose_strings_pass(source: str) -> None:
    assert _tables(source) == []


def test_a_masterdata_table_in_sql_is_reported_although_its_name_is_a_feature() -> None:
    """``masterdata.currency`` is a feature id and a table: SQL still counts."""
    assert _tables('q = "SELECT decimal_places FROM masterdata.currency"') == [
        "masterdata.currency"
    ]


def test_unparseable_sql_falls_back_to_the_keyword_scan() -> None:
    assert guard.sql_tables("SELECT FROM FROM sales.sales_order ((") == {("sales", "sales_order")}


def test_load_modules_reads_names_and_declared_features() -> None:
    modules = guard.load_modules(ROOT)
    assert {"invoicing", "accounting", "sales", "inventory"} <= modules.schemas
    assert {"accounting.accounts", "inventory.items", "sales.invoice_sources"} <= modules.features


def test_a_planted_cross_module_query_fails_the_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutation proof: a payments query on the chart's table fails CI."""
    for name in ("accounting", "payments"):
        shutil.copytree(
            ROOT / "modules" / name,
            tmp_path / "modules" / name,
            ignore=shutil.ignore_patterns("node_modules", "__pycache__", "tests", "frontend"),
        )
    victim = tmp_path / "modules" / "payments" / "src" / "erp_payments" / "documents.py"
    leak = '\n_LEAK = "SELECT is_group FROM accounting.account WHERE tenant_id = $1"\n'
    victim.write_text(victim.read_text(encoding="utf-8") + leak, encoding="utf-8")

    assert guard.main(["--root", str(tmp_path)]) == 1
    report = capsys.readouterr().out
    assert "modules/payments/src/erp_payments/documents.py" in report
    assert "accounting.account" in report
