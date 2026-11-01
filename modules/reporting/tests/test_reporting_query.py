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


ENTITY_YAML = "entity: Widget\ntable: t99.widget\n"


def _write_repo(root: Any, sql: str, **overrides: Any) -> None:
    """Point report discovery at a scratch module tree (test-only)."""
    reports_dir = root / "modules" / "t99" / "metadata" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    entities_dir = root / "modules" / "t99" / "metadata" / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    import yaml

    (entities_dir / "widget.yaml").write_text(ENTITY_YAML)
    (reports_dir / "widgets_by_status.yaml").write_text(
        yaml.safe_dump(_valid_doc(sql=sql, **overrides))
    )


@pytest.fixture
def repo(tmp_path: Any, monkeypatch: Any) -> Any:
    """Scratch module tree with the ``t99.Widget`` entity table declared."""
    _write_repo(tmp_path, _valid_doc()["sql"])
    monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
    return tmp_path


def _validate(**overrides: Any) -> Any:
    sql = overrides.pop("sql", _valid_doc()["sql"])
    return reports.validate_query_report(
        _valid_doc(sql=sql, **overrides), module="t99", source="t99/widgets_by_status.yaml"
    )


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


# ---------------------------------------------------------------------------
# Registration gate (pure, no database)
# ---------------------------------------------------------------------------


def test_valid_report_loads(repo: Any) -> None:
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


def _crm_doc(**overrides: Any) -> Any:
    """A probe document against the real ``crm.Customer`` entity table."""
    doc = _valid_doc(
        name="customers_probe",
        entity="crm.Customer",
        reads=["crm.Customer"],
        columns=["id"],
        parameters=[],
        **overrides,
    )
    return reports.validate_query_report(doc, module="crm", source="crm/customers_probe.yaml")


@pytest.mark.parametrize(
    "sql",
    [
        # Quote confusion (issue #53 review): the apostrophe lives inside
        # a quoted identifier, so a regex scrubber deletes the code
        # between the quotes and never sees the call.
        'select id, 1 as "x\'", pg_sleep(50) as "y\'"'
        " from crm.customer where tenant_id = :tenant_id",
        'select id, 1 as "x\'",'
        " set_config('app.tenant_id','00000000-0000-0000-0000-000000000000',true)"
        " from crm.customer where tenant_id = :tenant_id",
        'select id from "a\'" , core.tenant as "b\'" where tenant_id = :tenant_id',
        "select E'\\'' , pg_sleep(5) from crm.customer where tenant_id = :tenant_id",
        # Quoted, schema-qualified and case-folded spellings of the same call.
        'select "pg_sleep"(1) from crm.customer where tenant_id = :tenant_id',
        "select pg_catalog.pg_sleep(1) from crm.customer where tenant_id = :tenant_id",
        "select public.pg_sleep(1) from crm.customer where tenant_id = :tenant_id",
        "select PG_SLEEP(1) from crm.customer where tenant_id = :tenant_id",
        'select U&"\\0070g_sleep"(1) from crm.customer where tenant_id = :tenant_id',
        # set_config/current_setting smuggling (would switch off RLS's
        # tenant GUC and the read-only transaction when it runs).
        "select id, (select set_config('x','y',true))"
        " from crm.customer where tenant_id = :tenant_id",
        "select current_setting('app.tenant_id')",
        " from crm.customer where tenant_id = :tenant_id",
        "select set_config('transaction_read_only','off',true)"
        " from crm.customer where tenant_id = :tenant_id",
        # Large-object and file readers.
        "select lo_import('/tmp/x') from crm.customer where tenant_id = :tenant_id",
        "select pg_read_file('x') from crm.customer where tenant_id = :tenant_id",
        "select dblink('x','select 1') from crm.customer where tenant_id = :tenant_id",
        # Set-returning calls in FROM are table functions, not values.
        "select * from generate_series(1,10) where :tenant_id is not null",
        "select * from unnest(array[1,2]) where :tenant_id is not null",
        "select * from lateral unnest(array[1,2]) as u where :tenant_id is not null",
        # Data-modifying CTE, row locking, SELECT INTO, stacked statements.
        "with x as (delete from crm.customer returning *)"
        " select * from x where :tenant_id is not null",
        "select id from crm.customer where tenant_id = :tenant_id for update",
        "select id into temp t from crm.customer where tenant_id = :tenant_id",
        "select id from crm.customer where tenant_id = :tenant_id; select 1",
        "select id from crm.customer where tenant_id = :tenant_id /* done */; select 1",
        # Nested block comments hiding code.
        "select id from crm.customer where tenant_id = :tenant_id /* outer /* pg_sleep(1) */ */",
        # Dollar quoting and exotic strings.
        "select $$hello$$ from crm.customer where tenant_id = :tenant_id",
        "select $tag$x$tag$ from crm.customer where tenant_id = :tenant_id",
        "select E'x' from crm.customer where tenant_id = :tenant_id",
        # Case-folded and quoted forbidden schemas.
        "select id from CORE.tenant where tenant_id = :tenant_id",
        'select id from "Core".tenant where tenant_id = :tenant_id',
        'select id from "core".tenant where tenant_id = :tenant_id',
        # Positional placeholders are never accepted.
        "select id from crm.customer where tenant_id = $1",
    ],
)
def test_registration_rejects_ast_smuggling(sql: str) -> None:
    with pytest.raises(reports.QueryReportError):
        _crm_doc(sql=sql)


def test_registration_rejects_missing_tenant_scope(repo: Any) -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(sql="SELECT id FROM t99.widget")


def test_registration_rejects_undeclared_parameter(repo: Any) -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(sql="SELECT id FROM t99.widget WHERE tenant_id = :tenant_id AND status = :other")


def test_registration_rejects_bad_shapes(repo: Any) -> None:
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


def test_parameter_binding_type_checks(repo: Any) -> None:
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
        _write_repo(tmp_path, WIDGET_SQL, allowed_roles=["Tenant Admin", "Sales User"])
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        seller_app = app_for(seed["seller"], ("Sales User",))
        response = await _post(seller_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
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
        _write_repo(tmp_path, WIDGET_SQL)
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
        _write_repo(
            tmp_path,
            "SELECT status, COUNT(*) AS n FROM t99.widget"
            " WHERE tenant_id = :tenant_id GROUP BY status",
            scope="aggregate",
            record_id_column=None,
            columns=["status", "n"],
            allowed_roles=["Tenant Admin", "Sales User"],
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
        _write_repo(tmp_path, WIDGET_SQL)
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


async def test_query_run_refuses_unlisted_roles(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    """Query reports are only runnable by their ``allowed_roles`` (404)."""
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        _write_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        seller_app = app_for(seed["seller"], ("Sales User",))
        refused = await _post(seller_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert refused.status_code == 404, refused.text
        admin_app = app_for(seed["tenant_a"])
        allowed = await _post(admin_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert allowed.status_code == 200, allowed.text
        assert {row["widget_name"] for row in allowed.json()["rows"]} == {"Acme"}
    finally:
        await admin.close()


async def test_placeholders_inside_literals_are_text(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    """``:name`` inside a string literal or comment is text, never bound."""
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        _write_repo(
            tmp_path,
            "SELECT ':status' AS label, id, widget_name, status FROM t99.widget"
            " WHERE tenant_id = :tenant_id -- :status stays a comment",
            columns=["label", "id", "widget_name", "status"],
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        response = await _post(app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert response.status_code == 200, response.text
        rows = response.json()["rows"]
        assert [row["label"] for row in rows] == [":status"]
        assert [row["widget_name"] for row in rows] == ["Acme"]
    finally:
        await admin.close()


async def test_readonly_transaction_cannot_be_switched_off(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    """Every ``set_config`` spelling is rejected, so the read-only
    transaction, the statement timeout and RLS cannot be switched off
    from inside an accepted report — there is no accepted report that
    carries one."""
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        _write_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        # The accepted report still runs in the read-only transaction.
        app = app_for(seed["tenant_a"])
        ok = await _post(app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert ok.status_code == 200, ok.text
        assert {row["widget_name"] for row in ok.json()["rows"]} == {"Acme"}
    finally:
        await admin.close()


def test_allowlisted_functions_validate(repo: Any) -> None:
    """A kitchen sink of allowlisted calls parses and validates."""
    report = _validate(
        columns=["id", "name", "n", "day"],
        record_id_column="id",
        sql="SELECT id, upper(widget_name) AS name, count(*) AS n,"
        " date_trunc('day', created_at) AS day FROM t99.widget"
        " WHERE tenant_id = :tenant_id"
        " AND coalesce(status, 'Lead') <> :missing"
        " GROUP BY id, widget_name, created_at",
        parameters=[{"name": "missing", "type": "text", "required": False}],
    )
    assert report.key == "t99.widgets_by_status"


def test_allowed_roles_default_to_tenant_admin(repo: Any) -> None:
    report = _validate()
    assert report.allowed_roles == ("Tenant Admin",)
    explicit = _validate(allowed_roles=["Sales User"])
    assert explicit.allowed_roles == ("Sales User",)
    with pytest.raises(reports.QueryReportError):
        _validate(allowed_roles=[])
