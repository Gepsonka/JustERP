"""The CI raw-write guard (issue #356): it passes on the repository and fails on planted writes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_raw_writes as guard  # noqa: E402
from check_tenant_sql import AllowEntry, evaluate  # noqa: E402


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO sales.sales_order (tenant_id) VALUES ($1)",
        "insert into sales.sales_order (tenant_id) values ($1)",
        "UPDATE sales.sales_order SET status = $2 WHERE tenant_id = $1",
        "UPDATE ONLY sales.sales_order AS o SET status = $2 WHERE o.tenant_id = $1",
        "DELETE FROM sales.sales_order WHERE tenant_id = $1",
        "MERGE INTO sales.sales_order o USING x ON true WHEN MATCHED THEN DELETE",
        "TRUNCATE sales.sales_order",
        "TRUNCATE ONLY sales.sales_order",
        "TRUNCATE TABLE ONLY sales.sales_order",
        "DELETE FROM ONLY sales.sales_order WHERE tenant_id = $1",
        "DELETE FROM ONLY sales.sales_order AS o USING a.b WHERE o.id = b.id",
        "DELETE FROM sales.sales_order o WHERE o.tenant_id = $1",
        "MERGE INTO ONLY sales.sales_order t USING x ON true WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.sales_order AS t USING x ON true WHEN MATCHED THEN DELETE",
        "INSERT INTO sales.sales_order AS o (tenant_id) VALUES ($1)",
        "COPY sales.sales_order (tenant_id) FROM STDIN",
        "WITH gone AS (DELETE FROM a.b WHERE tenant_id = $1 RETURNING id) SELECT 1 FROM gone",
        "WITH src AS (SELECT 1 AS n) INSERT INTO a.b (n) SELECT n FROM src",
        "UPDATE a.b SET n=n+1 WHERE tenant_id = $1",
        "UPDATE a.b SET n=coalesce(n,0) WHERE tenant_id = $1",
        "UPDATE a.b SET n=NULL WHERE tenant_id = $1",
        "UPDATE a.b SET (x, y) = ($2, $3) WHERE tenant_id = $1",
        'UPDATE "a"."my table" t SET n = 1',
        "UPDATE %s SET n = 1 WHERE tenant_id = $1",
        "UPDATE {table} SET {sets} WHERE tenant_id = $1",
        "-- bump the counter\nUPDATE a.b SET n = n + 1",
        "/* bump\n the counter */ UPDATE a.b SET n = n + 1",
        "  -- one\n  /* two */ (DELETE FROM a.b)",
        "\n    UPDATE a.b\n       SET n = n + 1\n     WHERE tenant_id = $1\n",
    ],
)
def test_write_statements_are_reported(statement: str) -> None:
    source = f"async def save(conn):\n    await conn.execute({statement!r})\n"
    (finding,) = guard.check_source(source, "modules/x/src/x/a.py")
    assert finding.scope == "save"
    assert "outside the data layer" in finding.message


def test_dynamic_and_concatenated_writes_are_reported() -> None:
    source = (
        "async def save(conn, table, where):\n"
        '    await conn.execute(f"UPDATE {table} SET a = $1 " + where)\n'
        "    await conn.copy_records_to_table('order', records=[])\n"
    )
    findings = guard.check_source(source, "apps/api/src/erp_api/x.py")
    assert len(findings) == 2


@pytest.mark.parametrize(
    "call",
    [
        'conn.execute(f"UPDATE x.y SET {sets} WHERE tenant_id = $1")',
        'conn.execute(f"UPDATE {schema}.{table} SET n = n + 1")',
        'conn.execute("UPDATE %s SET n = $2 WHERE tenant_id = $1" % table)',
        'conn.execute("UPDATE {} SET n = $2 WHERE tenant_id = $1".format(table))',
        'conn.execute("-- reset\\n" + f"UPDATE a.b SET n = {value}")',
        "conn.copy_to_table('order', source=data)",
        "conn.copy_records_to_table('order', records=[])",
    ],
)
def test_templated_writes_and_copy_helpers_are_reported(call: str) -> None:
    source = f"async def save(conn, sets, schema, table, value, data):\n    await {call}\n"
    (finding,) = guard.check_source(source, "modules/x/src/x/a.py")
    assert finding.scope == "save"


@pytest.mark.parametrize(
    "text",
    [
        "SELECT id FROM sales.sales_order WHERE tenant_id = $1 FOR UPDATE SKIP LOCKED",
        "truncate",
        "Update the order set",
        "update the order set ",
        "Updated the order set = 3",
        "-- UPDATE a.b SET n = 1\nSELECT 1",
        "/* DELETE FROM a.b */ SELECT 1",
        "Please insert into the form",
        "Delete from the list",
        "delete from the list.",
        "Delete from tmp. The rest stays.",
        "Update the plan set up",
        "Update the plan set up so that it runs",
        "Insert into the queue",
        "Insert into a table of your choice",
        "Truncate the log",
        "Truncate table names longer than 63 bytes",
        "Copy it from the archive",
        "Merge into one",
        "SELECT updated_at FROM a.b WHERE settings = $1",
    ],
)
def test_reads_and_prose_are_not_writes(text: str) -> None:
    source = f"def f(conn):\n    return conn.fetch({text!r})\n"
    assert guard.check_source(source, "modules/x/src/x/a.py") == []


def test_docstrings_are_not_writes() -> None:
    source = 'def f():\n    """INSERT INTO sales.sales_order (a) VALUES ($1) as an example."""\n'
    assert guard.check_source(source, "modules/x/src/x/a.py") == []


def test_the_data_layer_is_exempt(tmp_path: Path) -> None:
    layer = tmp_path / "packages/erp-core/src/erp_core/data"
    layer.mkdir(parents=True)
    (layer / "writes.py").write_text('SQL = "DELETE FROM a.b WHERE tenant_id = $1"\n')
    other = tmp_path / "packages/erp-core/src/erp_core/other.py"
    other.write_text('SQL = "DELETE FROM a.b WHERE tenant_id = $1"\n')
    findings = guard.scan(tmp_path)
    assert [finding.path for finding in findings] == ["packages/erp-core/src/erp_core/other.py"]


def test_allow_list_needs_exact_counts_and_reasons(tmp_path: Path) -> None:
    source = (
        "async def purge(conn):\n"
        '    await raw_write(conn, T, "DELETE FROM a.b WHERE tenant_id = $1", op="delete")\n'
    )
    findings = guard.check_source(source, "modules/x/src/x/a.py")
    ok = AllowEntry("modules/x/src/x/a.py", "purge", "A purge with a sub-select.", 1)
    assert evaluate(findings, [ok]) == ([], [])
    wrong_count = AllowEntry("modules/x/src/x/a.py", "purge", "A purge with a sub-select.", 2)
    assert "expects 2" in evaluate(findings, [wrong_count])[1][0]
    stale = AllowEntry("modules/x/src/x/b.py", "purge", "Gone.", 1)
    remaining, problems = evaluate(findings, [stale])
    assert remaining == findings
    assert problems[0].startswith("STALE")
