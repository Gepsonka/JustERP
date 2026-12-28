"""The CI row access guard (issue #415): it passes on the repository and fails on planted reads."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_row_access as guard  # noqa: E402
from check_tenant_sql import AllowEntry, evaluate  # noqa: E402

CHILDREN = guard.ChildTypes(
    keys=frozenset({"sales.SalesOrderLine"}),
    tables=frozenset({"sales.sales_order_line"}),
    attributes=frozenset({"line_table"}),
)


def _messages(source: str) -> list[str]:
    return [f.message for f in guard.check_source(source, "modules/x/src/x/a.py", CHILDREN)]


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


def test_the_repository_ships_child_types() -> None:
    children, orphans = guard.child_types(ROOT)
    assert "sales.sales_order_line" in children.tables
    assert "line_table" in children.attributes
    assert orphans == []


@pytest.mark.parametrize(
    "body",
    [
        'return await c.fetch("SELECT qty FROM sales.sales_order_line WHERE tenant_id = $1")',
        'return await c.fetch("SELECT 1 FROM a.b JOIN sales.sales_order_line l ON true")',
        'return await c.fetch(f"SELECT qty FROM {LINES} WHERE tenant_id = $1")',
        'return await c.fetch(f"SELECT qty FROM {kind.line_table} WHERE tenant_id = $1")',
        'return await c.fetch(f"SELECT * FROM {table} WHERE tenant_id = $1 AND parent_id = $2")',
        "return await EntityStore.for_entity(c, LINE_KEY, tenant_id=t)",
        'return await EntityStore.for_entity(c, "sales.SalesOrderLine", tenant_id=t)',
    ],
)
def test_reads_of_child_rows_are_reported(body: str) -> None:
    source = (
        'LINES = "sales.sales_order_line"\nLINE_KEY = "sales.SalesOrderLine"\n'
        f"async def lines(c, t, kind, table):\n    {body}\n"
    )
    (message,) = _messages(source)
    assert "without asking about their document" in message


def test_an_entity_table_needs_the_record_clause() -> None:
    read = 'return await c.fetch(f"SELECT id FROM {qualified(spec)} WHERE tenant_id = $1")'
    bare = f"async def rows(c, spec):\n    {read}\n"
    assert _messages(bare) == ["queries an entity table without the record clause"]
    direct = f"async def rows(c, spec):\n    clause = await record_clause(c)\n    {read}\n"
    assert _messages(direct) == []
    assert _messages(direct.replace("record_clause", "list_parts")) == []
    through_a_helper = (
        "async def _where(c):\n    return await record_clause(c)\n"
        f"async def rows(c, spec):\n    clause = await _where(c)\n    {read}\n"
    )
    assert _messages(through_a_helper) == []


@pytest.mark.parametrize("name", ["record_filter", "user_permission_filter"])
def test_rules_of_one_entity_alone_are_reported(name: str) -> None:
    (message,) = _messages(f"def rows(bundle):\n    return {name}(bundle)\n")
    assert "ignores the parent" in message


@pytest.mark.parametrize(
    "source",
    [
        'SQL = "SELECT qty FROM sales.sales_order_line WHERE tenant_id = $1"\n',
        'SQL: str = "SELECT qty " "FROM sales.sales_order_line WHERE tenant_id = $1"\n',
        'T = "sales.sales_order_line"\nSQL = f"SELECT qty FROM {T} WHERE tenant_id = $1"\n',
        'class Q:\n    LINES = "SELECT qty FROM sales.sales_order_line"\n',
        'QUERIES = {"a": "SELECT qty FROM sales.sales_order_line"}\n',
        'if True:\n    SQL = "SELECT qty FROM sales.sales_order_line"\n',
    ],
)
def test_sql_kept_in_a_constant_is_reported(source: str) -> None:
    (message,) = _messages(source + "async def f(c):\n    return await c.fetch(SQL)\n")
    assert "sales.sales_order_line" in message


def test_other_tables_pass() -> None:
    source = 'async def f(c):\n    return await c.fetch("SELECT 1 FROM sales.sales_order")\n'
    assert _messages(source) == []


def _write_entity(root: Path, name: str, body: str) -> None:
    folder = root / "modules" / "demo" / "metadata" / "entities"
    folder.mkdir(parents=True, exist_ok=True)
    (root / "modules" / "demo" / "module.yaml").touch()
    (folder / f"{name.lower()}.yaml").write_text(
        f"entity: {name}\nmodule: demo\ntable: demo.{name.lower()}\nlabel: {name}\n{body}",
        encoding="utf-8",
    )


def test_a_child_type_without_a_parent_is_reported(tmp_path: Path) -> None:
    nested = "is_child: true\nfields:\n  - {name: more, type: table, target: demo.Line}\n"
    _write_entity(tmp_path, "Line", nested)
    (finding,) = guard.scan(tmp_path)
    assert finding.scope == "demo.Line"
    assert "no table field holds this child type" in finding.message
    _write_entity(tmp_path, "Doc", "fields:\n  - {name: lines, type: table, target: demo.Line}\n")
    assert guard.scan(tmp_path) == []


def test_allow_list_entries_cannot_rot() -> None:
    source = 'async def f(c):\n    return await c.fetch("SELECT 1 FROM sales.sales_order_line")\n'
    findings = guard.check_source(source, "a.py", CHILDREN)
    assert evaluate(findings, [AllowEntry("a.py", "f", "Posting reads its own lines.", 1)]) == (
        [],
        [],
    )
    _, problems = evaluate([], [AllowEntry("a.py", "f", "Posting reads its own lines.", 1)])
    assert problems
