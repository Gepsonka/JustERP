"""Query report tests: registration gate plus run-time wrapper (issue #53).

The adversarial battery proves the registration gate rejects hostile
SQL (writes, stacked statements, ``pg_sleep``/``set_config`` smuggling,
comment tricks, cross-schema reads, undeclared parameters, missing
tenant scoping) and hostile shapes (unknown entities, bad types).
The run suite proves the record-rule wrapper: rows the caller cannot
read never appear, parameter values travel only as bound values
(injection strings match nothing instead of executing), aggregate
reports refuse callers with record rules, and tenants never see each
other's rows.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest
from erp_reporting import query_reports as reports
from reporting_helpers import (
    ADMIN_DSN,
    add_record_rule,
    app_for,
    make_widget,
)

pytestmark = pytest.mark.db

QUERY_RUN = "/api/v1/reporting/run/query/"


def _valid_doc(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "name": "widgets_by_status",
        "title": "Widgets by status",
        "entity": "t99.Widget",
        "scope": "rows",
        "record_id_column": "id",
        "reads": ["t99.Widget"],
        "parameters": [{"name": "status", "type": "text", "required": False, "default": None}],
        "columns": ["id", "widget_name", "status"],
        "sql": "SELECT id, widget_name, status FROM t99.widget"
        " WHERE tenant_id = :tenant_id AND (:status IS NULL OR status = :status)",
    }
    doc.update(overrides)
    return doc


def _validate(**overrides: Any) -> Any:
    return reports.validate_query_report(
        _valid_doc(**overrides), module="t99", source="t99/widgets_by_status.yaml"
    )


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


# ---------------------------------------------------------------------------
# Registration gate (pure, no database)
# ---------------------------------------------------------------------------


def test_valid_report_loads() -> None:
    report = _validate()
    assert report.key == "t99.widgets_by_status"
    assert report.record_id_column == "id"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO t99.widget (widget_name) VALUES ('x')",
        "UPDATE t99.widget SET status = 'Active'",
        "DELETE FROM t99.widget",
        "SELECT id FROM t99.widget; DELETE FROM t99.widget",
        "SELECT id FROM t99.widget WHERE tenant_id = :tenant_id; SELECT 1",
        "SELECT pg_sleep(10) FROM t99.widget WHERE tenant_id = :tenant_id",
        "SELECT set_config('app.tenant_id', 'x', true)",
        "SELECT id FROM t99.widget WHERE tenant_id = :tenant_id FOR UPDATE",
        "SELECT id INTO TEMP t FROM t99.widget WHERE tenant_id = :tenant_id",
        "COPY t99.widget TO '/tmp/x'",
        "SELECT id, (SELECT password FROM auth.users LIMIT 1) FROM t99.widget"
        " WHERE tenant_id = :tenant_id",
        "SELECT id FROM core.tenant WHERE id = :tenant_id",
        "SELECT * FROM meta.entity WHERE tenant_id = :tenant_id",
        "SELECT * FROM audit.change_log WHERE tenant_id = :tenant_id",
        "SELECT generate_series(1, 1000000) WHERE :tenant_id IS NOT NULL",
        "/* sneaky */ DELETE FROM t99.widget WHERE tenant_id = :tenant_id",
        "-- comment\nDELETE FROM t99.widget WHERE tenant_id = :tenant_id",
        "WITH moved AS (DELETE FROM t99.widget RETURNING id)"
        " SELECT * FROM moved WHERE :tenant_id IS NOT NULL",
        "SELECT id FROM t99.widget WHERE id = $1 AND tenant_id = :tenant_id",
        "SELECT dblink('x', 'SELECT 1') WHERE :tenant_id IS NOT NULL",
    ],
)
def test_registration_rejects_hostile_sql(sql: str) -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(sql=sql)


def test_registration_rejects_missing_tenant_scope() -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(sql="SELECT id FROM t99.widget")


def test_registration_rejects_undeclared_parameter() -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(
            sql="SELECT id FROM t99.widget WHERE tenant_id = :tenant_id AND status = :other"
        )


def test_registration_rejects_bad_shapes() -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(entity="nope")
    with pytest.raises(reports.QueryReportError):
        _validate(scope="rows", record_id_column=None)
    with pytest.raises(reports.QueryReportError):
        _validate(scope="aggregate", record_id_column="id")
    with pytest.raises(reports.QueryReportError):
        _validate(parameters=[{"name": "status", "type": "nope"}])
    with pytest.raises(reports.QueryReportError):
        _validate(columns=["widget_name"])


def test_parameter_binding_type_checks() -> None:
    report = _validate()
    with pytest.raises(reports.QueryReportError):
        reports._bind_parameters(report, {"status": 42})
    sql, bound = reports._bind_parameters(report, {"status": "Active"})
    assert "$" in sql and ":status" not in sql
    assert bound[1] == "Active"


# ---------------------------------------------------------------------------
# Run-time wrapper (database)
# ---------------------------------------------------------------------------


async def _post(app: Any, path: str, payload: dict[str, Any]) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


WIDGET_SQL = (
    "SELECT id, widget_name, status FROM t99.widget"
    " WHERE tenant_id = :tenant_id AND (:status IS NULL OR status = :status)"
)


async def test_query_run_applies_record_rule_wrapper(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        mine = await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Mine", owner_id=seed["seller"]["user_id"]
        )
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Theirs")
        reports_dir = tmp_path / "modules" / "t99" / "metadata" / "reports"
        reports_dir.mkdir(parents=True)
        import yaml

        (reports_dir / "widgets_by_status.yaml").write_text(
            yaml.safe_dump(_valid_doc(sql=WIDGET_SQL))
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        seller_app = app_for(seed["seller"], ("Sales User",))
        response = await _post(
            seller_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}}
        )
        assert response.status_code == 200, response.text
        names = {row["widget_name"] for row in response.json()["rows"]}
        assert names == {"Mine"}
        assert str(mine) in {row["id"] for row in response.json()["rows"]}
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_query_injection_string_matches_nothing(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Real", status="Active")
        reports_dir = tmp_path / "modules" / "t99" / "metadata" / "reports"
        reports_dir.mkdir(parents=True)
        import yaml

        (reports_dir / "widgets_by_status.yaml").write_text(
            yaml.safe_dump(_valid_doc(sql=WIDGET_SQL))
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        admin_app = app_for(seed["tenant_a"])
        response = await _post(
            admin_app,
            f"{QUERY_RUN}t99.widgets_by_status",
            {"params": {"status": "Active' OR '1'='1"}},
        )
        assert response.status_code == 200, response.text
        assert response.json()["rows"] == []
    finally:
        await admin.close()


async def test_aggregate_scope_refuses_record_ruled_callers(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        reports_dir = tmp_path / "modules" / "t99" / "metadata" / "reports"
        reports_dir.mkdir(parents=True)
        import yaml

        (reports_dir / "widgets_by_status.yaml").write_text(
            yaml.safe_dump(
                _valid_doc(
                    scope="aggregate",
                    record_id_column=None,
                    columns=["status", "n"],
                    sql="SELECT status, COUNT(*) AS n FROM t99.widget"
                    " WHERE tenant_id = :tenant_id GROUP BY status",
                )
            )
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        seller_app = app_for(seed["seller"], ("Sales User",))
        refused = await _post(seller_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert refused.status_code == 403, refused.text
        admin_app = app_for(seed["tenant_a"])
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "One", status="Active")
        allowed = await _post(admin_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert allowed.status_code == 200, allowed.text
        assert {row["status"] for row in allowed.json()["rows"]} == {"Active"}
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_query_run_is_tenant_scoped(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign")
        reports_dir = tmp_path / "modules" / "t99" / "metadata" / "reports"
        reports_dir.mkdir(parents=True)
        import yaml

        (reports_dir / "widgets_by_status.yaml").write_text(
            yaml.safe_dump(_valid_doc(sql=WIDGET_SQL))
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        response = await _post(app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert response.status_code == 200, response.text
        assert response.json()["rows"] == []
    finally:
        await admin.close()


async def test_query_unknown_key_reads_404(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    response = await _post(app, f"{QUERY_RUN}t99.nope", {"params": {}})
    assert response.status_code == 404
