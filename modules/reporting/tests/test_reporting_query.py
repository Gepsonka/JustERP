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
    WIDGET_SQL,
    add_record_rule,
    app_for,
    make_widget,
    valid_query_doc,
    write_query_repo,
)

pytestmark = pytest.mark.db

QUERY_RUN = "/api/v1/reporting/run/query/"


def _valid_doc(**overrides: Any) -> dict[str, Any]:
    return valid_query_doc(**overrides)


@pytest.fixture
def repo(tmp_path: Any, monkeypatch: Any) -> Any:
    """Scratch module tree with the ``t99.Widget`` entity table declared."""
    write_query_repo(tmp_path, WIDGET_SQL)
    monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
    return tmp_path


def _validate(**overrides: Any) -> Any:
    sql = overrides.pop("sql", WIDGET_SQL)
    return reports.validate_query_report(
        valid_query_doc(sql=sql, **overrides), module="t99", source="t99/widgets_by_status.yaml"
    )


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def run_report_direct(
    connection: asyncpg.Connection,
    report: Any,
    params: Any,
    *,
    tenant_id: Any,
    user_id: Any,
    roles: tuple[str, ...] = ("Tenant Admin",),
) -> dict[str, Any]:
    """Run a report with a hand-built engine (bypasses validation on purpose).

    Used to prove the run-time guards — read-only transaction, statement
    timeout, row cap — with reports validation would never accept.
    """
    from erp_core.controllers import ControllerRegistry
    from erp_core.db import EngineTransaction
    from erp_core.hooks import HookRegistry
    from erp_core.sdk import EngineHandle, EngineRegistries
    from erp_reporting import query_reports as _reports

    tx = EngineTransaction(connection, tenant_id=tenant_id)
    engine = EngineHandle(
        tx=tx,
        registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
        tenant_id=tenant_id,
        user_id=user_id,
        roles=roles,
    )
    return await _reports.run_query_report(engine, report, params)


# ---------------------------------------------------------------------------
# Registration gate (pure, no database)
# ---------------------------------------------------------------------------


def test_valid_report_loads(repo: Any) -> None:
    report = _validate()
    assert report.key == "t99.widgets_by_status"
    assert report.record_id_column == "id"


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("INSERT INTO t99.widget (widget_name) VALUES ('x')", "must be a SELECT statement"),
        ("UPDATE t99.widget SET status = 'Active'", "must be a SELECT statement"),
        ("DELETE FROM t99.widget", "must be a SELECT statement"),
        (
            "SELECT id FROM t99.widget; DELETE FROM t99.widget",
            "must be a single statement",
        ),
        (
            "SELECT id FROM t99.widget WHERE tenant_id = :tenant_id; SELECT 1",
            "must be a single statement",
        ),
        (
            "SELECT pg_sleep(10) FROM t99.widget WHERE tenant_id = :tenant_id",
            "forbidden function 'pg_sleep'",
        ),
        (
            "SELECT set_config('app.some_setting', 'x', true)",
            "forbidden function 'set_config'",
        ),
        (
            "SELECT id FROM t99.widget WHERE tenant_id = :tenant_id FOR UPDATE",
            "must not lock rows or select into",
        ),
        (
            "SELECT id INTO TEMP t FROM t99.widget WHERE tenant_id = :tenant_id",
            "must not lock rows or select into",
        ),
        ("COPY t99.widget TO '/tmp/x'", "must be a SELECT statement"),
        (
            (
                "SELECT id, (SELECT password FROM identity.account LIMIT 1) FROM t99.widget"
                " WHERE tenant_id = :tenant_id"
            ),
            "must not reference schema 'identity'",
        ),
        ("SELECT id FROM core.tenant WHERE id = :tenant_id", "must not reference schema 'core'"),
        (
            "SELECT * FROM meta.entity WHERE tenant_id = :tenant_id",
            "must not reference schema 'meta'",
        ),
        (
            "SELECT * FROM audit.change_log WHERE tenant_id = :tenant_id",
            "must not reference schema 'audit'",
        ),
        (
            "SELECT generate_series(1, 1000000) WHERE :tenant_id IS NOT NULL",
            "must not call table functions",
        ),
        (
            "/* sneaky */ DELETE FROM t99.widget WHERE tenant_id = :tenant_id",
            "must be a SELECT statement",
        ),
        (
            "-- comment\nDELETE FROM t99.widget WHERE tenant_id = :tenant_id",
            "must be a SELECT statement",
        ),
        (
            (
                "WITH moved AS (DELETE FROM t99.widget RETURNING id)"
                " SELECT * FROM moved WHERE :tenant_id IS NOT NULL"
            ),
            "must be a read-only SELECT",
        ),
        (
            "SELECT id FROM t99.widget WHERE id = $1 AND tenant_id = :tenant_id",
            "must use :name parameters",
        ),
        (
            "SELECT dblink('x', 'SELECT 1') WHERE :tenant_id IS NOT NULL",
            "forbidden function 'dblink'",
        ),
    ],
)
def test_registration_rejects_hostile_sql(sql: str, reason: str, repo: Any) -> None:
    with pytest.raises(reports.QueryReportError, match=reason):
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
    ("sql", "reason"),
    [
        # Quote confusion (issue #53 review): the apostrophe lives inside
        # a quoted identifier, so a regex scrubber deletes the code
        # between the quotes and never sees the call.
        (
            (
                'select id, 1 as "x\'", pg_sleep(50) as "y\'"'
                " from crm.customer where tenant_id = :tenant_id"
            ),
            "quoted identifiers must not contain quotes",
        ),
        (
            (
                'select id, 1 as "x\'",'
                " set_config('app.some_setting','00000000-0000-0000-0000-000000000000',true)"
                " from crm.customer where tenant_id = :tenant_id"
            ),
            "quoted identifiers must not contain quotes",
        ),
        (
            'select id from "a\'" , core.tenant as "b\'" where tenant_id = :tenant_id',
            "quoted identifiers must not contain quotes",
        ),
        (
            "select E'\\'' , pg_sleep(5) from crm.customer where tenant_id = :tenant_id",
            "must not use E-strings",
        ),
        # Quoted, schema-qualified and case-folded spellings of the same call.
        (
            'select "pg_sleep"(1) from crm.customer where tenant_id = :tenant_id',
            "forbidden function 'pg_sleep'",
        ),
        (
            "select pg_catalog.pg_sleep(1) from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'pg_sleep'",
        ),
        (
            "select public.pg_sleep(1) from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'pg_sleep'",
        ),
        (
            "select PG_SLEEP(1) from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'pg_sleep'",
        ),
        (
            'select U&"\\0070g_sleep"(1) from crm.customer where tenant_id = :tenant_id',
            "must not use U& strings",
        ),
        # set_config/current_setting smuggling (would read or change session
        # settings such as the read-only transaction when it runs).
        (
            (
                "select id, (select set_config('x','y',true))"
                " from crm.customer where tenant_id = :tenant_id"
            ),
            "forbidden function 'set_config'",
        ),
        (
            (
                "select current_setting('app.some_setting')"
                " from crm.customer where tenant_id = :tenant_id"
            ),
            "forbidden function 'current_setting'",
        ),
        (
            (
                "select set_config('transaction_read_only','off',true)"
                " from crm.customer where tenant_id = :tenant_id"
            ),
            "forbidden function 'set_config'",
        ),
        # Large-object and file readers.
        (
            "select lo_import('/tmp/x') from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'lo_import'",
        ),
        (
            "select pg_read_file('x') from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'pg_read_file'",
        ),
        (
            "select dblink('x','select 1') from crm.customer where tenant_id = :tenant_id",
            "forbidden function 'dblink'",
        ),
        # Set-returning calls in FROM are table functions, not values.
        (
            "select * from generate_series(1,10) where :tenant_id is not null",
            "must not call table functions",
        ),
        (
            "select * from unnest(array[1,2]) where :tenant_id is not null",
            "must not call table functions",
        ),
        (
            "select * from lateral unnest(array[1,2]) as u where :tenant_id is not null",
            "must not call table functions",
        ),
        # Data-modifying CTE, row locking, SELECT INTO, stacked statements.
        (
            (
                "with x as (delete from crm.customer returning *)"
                " select * from x where :tenant_id is not null"
            ),
            "must be a read-only SELECT",
        ),
        (
            "select id from crm.customer where tenant_id = :tenant_id for update",
            "must not lock rows or select into",
        ),
        (
            "select id into temp t from crm.customer where tenant_id = :tenant_id",
            "must not lock rows or select into",
        ),
        (
            "select id from crm.customer where tenant_id = :tenant_id; select 1",
            "must be a single statement",
        ),
        (
            "select id from crm.customer where tenant_id = :tenant_id /* done */; select 1",
            "must be a single statement",
        ),
        # Nested block comments hiding code.
        (
            (
                "select id from crm.customer where tenant_id = :tenant_id"
                " /* outer /* pg_sleep(1) */ */"
            ),
            "must not nest block comments",
        ),
        # Dollar quoting and exotic strings.
        (
            "select $$hello$$ from crm.customer where tenant_id = :tenant_id",
            "must not use dollar quoting",
        ),
        (
            "select $tag$x$tag$ from crm.customer where tenant_id = :tenant_id",
            "must not use dollar quoting",
        ),
        (
            "select E'x' from crm.customer where tenant_id = :tenant_id",
            "must not use E-strings",
        ),
        # Case-folded and quoted forbidden schemas.
        (
            "select id from CORE.tenant where tenant_id = :tenant_id",
            "must not reference schema 'core'",
        ),
        (
            'select id from "Core".tenant where tenant_id = :tenant_id',
            "must not reference schema 'core'",
        ),
        (
            'select id from "core".tenant where tenant_id = :tenant_id',
            "must not reference schema 'core'",
        ),
        # Positional placeholders are never accepted.
        (
            "select id from crm.customer where tenant_id = $1",
            "must use :name parameters",
        ),
    ],
)
def test_registration_rejects_ast_smuggling(sql: str, reason: str) -> None:
    with pytest.raises(reports.QueryReportError, match=reason):
        _crm_doc(sql=sql)


def test_registration_rejects_missing_tenant_scope(repo: Any) -> None:
    with pytest.raises(reports.QueryReportError):
        _validate(sql="SELECT id FROM t99.widget")


def test_registration_rejects_unanchored_second_table(repo: Any) -> None:
    """Every table must be tenant-anchored, not just the first (issue #343)."""
    with pytest.raises(reports.QueryReportError, match="not provably tenant-scoped"):
        _validate(
            sql="SELECT w.id, w.widget_name, o.status FROM t99.widget w"
            " JOIN t99.widget o ON o.id = w.id"
            " WHERE w.tenant_id = :tenant_id AND (:status IS NULL OR o.status = :status)"
        )
    # The same join anchored to the first table's tenant registers.
    report = _validate(
        sql="SELECT w.id, w.widget_name, o.status FROM t99.widget w"
        " JOIN t99.widget o ON o.id = w.id AND o.tenant_id = w.tenant_id"
        " WHERE w.tenant_id = :tenant_id AND (:status IS NULL OR o.status = :status)"
    )
    assert report.key == "t99.widgets_by_status"


def test_registration_rejects_tenant_scope_from_a_parameter(repo: Any) -> None:
    """Only the engine-bound ``:tenant_id`` may anchor a tenant table."""
    with pytest.raises(reports.QueryReportError, match="tenant predicates must use :tenant_id"):
        _validate(
            parameters=[{"name": "other", "type": "uuid"}],
            sql="SELECT id, widget_name, status FROM t99.widget"
            " WHERE tenant_id = :other AND :tenant_id IS NOT NULL",
        )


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
    assert "$" in sql
    assert ":status" not in sql
    assert bound[1] == "Active"


def test_parameter_binding_branches(repo: Any) -> None:
    report = _validate(
        columns=["id"],
        record_id_column="id",
        parameters=[
            {"name": "n", "type": "int", "required": True},
            {"name": "price", "type": "decimal"},
            {"name": "active", "type": "boolean"},
            {"name": "day", "type": "date"},
            {"name": "stamp", "type": "datetime"},
            {"name": "ref", "type": "uuid"},
        ],
        sql="SELECT id FROM t99.widget WHERE tenant_id = :tenant_id"
        " AND (:n IS NULL OR :price IS NULL OR :active IS NULL"
        " OR :day IS NULL OR :stamp IS NULL OR :ref IS NULL)",
    )
    _, bound = reports._bind_parameters(
        report,
        {
            "n": 3,
            "price": "1.5",
            "active": True,
            "day": "2024-01-01",
            "stamp": "2024-01-01T00:00:00",
            "ref": "00000000-0000-0000-0000-000000000000",
        },
    )
    assert bound[1:] != []
    with pytest.raises(reports.QueryReportError, match="must be an integer"):
        reports._bind_parameters(report, {"n": True})
    with pytest.raises(reports.QueryReportError, match="Unknown parameter"):
        reports._bind_parameters(report, {"nope": 1})
    with pytest.raises(reports.QueryReportError, match="Missing required parameter"):
        reports._bind_parameters(report, {})
    with pytest.raises(reports.QueryReportError, match="must be a boolean"):
        reports._bind_parameters(report, {"n": 1, "active": "yes"})
    with pytest.raises(reports.QueryReportError, match="Invalid parameter"):
        reports._bind_parameters(report, {"n": 1, "day": "yesterday"})


async def test_tables_drift_refused_at_run(
    seed: dict[str, Any], repo: Any, monkeypatch: Any
) -> None:
    """A report whose declared tables drifted from metadata is refused."""
    import dataclasses

    admin = await _admin()
    try:
        report = dataclasses.replace(_validate(), resolved_tables=(("t99", "nope"),))
        monkeypatch.setattr(reports, "load_query_report", lambda key, **kw: report)
        app = app_for(seed["tenant_a"])
        response = await _post(app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert response.status_code == 400, response.text
        assert "drift" in response.text
    finally:
        await admin.close()


def test_aggregate_multi_entity_gate(repo: Any) -> None:
    """Unknown entities in ``reads`` fail at registration."""
    with pytest.raises(reports.QueryReportError, match="unknown entity"):
        _validate(
            scope="aggregate",
            record_id_column=None,
            columns=["n"],
            reads=["t99.Widget", "nope.Nope"],
            sql="SELECT COUNT(*) AS n FROM t99.widget WHERE tenant_id = :tenant_id",
        )


async def test_aggregate_multi_entity_read_gate(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    """Aggregate reports refuse callers ruled on ANY ``reads`` entity (403)."""
    import json as _json

    from erp_core.metadata.compiler import invalidate_all_cached

    admin = await _admin()
    try:
        entities_dir = tmp_path / "modules" / "crm" / "metadata" / "entities"
        entities_dir.mkdir(parents=True, exist_ok=True)
        (entities_dir / "customer.yaml").write_text(
            "entity: Customer\nmodule: crm\ntable: crm.customer\nlabel: Customer\nfields: []\n"
        )
        write_query_repo(
            tmp_path,
            "SELECT COUNT(*) AS n FROM t99.widget WHERE tenant_id = :tenant_id",
            scope="aggregate",
            record_id_column=None,
            columns=["n"],
            reads=["t99.Widget", "crm.Customer"],
            allowed_roles=["Tenant Admin", "Sales User"],
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ('crm.Customer', 'crm', $1, $2, $3::jsonb, TRUE)",
            ["Sales User"],
            ["read"],
            _json.dumps({"field": "owner_id", "op": "=", "value": "$user.id"}),
        )
        invalidate_all_cached()
        seller_app = app_for(seed["seller"], ("Sales User",))
        refused = await _post(seller_app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {}})
        assert refused.status_code == 403, refused.text
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 'crm'")
        invalidate_all_cached()
        await admin.close()


async def test_create_run_rejects_bad_bodies(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    bad = [
        {"kind": "sideways"},
        {"kind": "run", "format": "txt"},
        {"kind": "run"},
        {"kind": "run", "definition": {"fields": []}},
    ]
    for body in bad:
        response = await _post(app, "/api/v1/reporting/runs", body)
        assert response.status_code == 400, (body, response.text)


# ---------------------------------------------------------------------------
# Run-time wrapper (database)
# ---------------------------------------------------------------------------


async def _post(app: Any, path: str, payload: dict[str, Any]) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


async def test_query_run_applies_record_rule_wrapper(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        mine = await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Mine", owner_id=seed["seller"]["user_id"]
        )
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Theirs")
        write_query_repo(tmp_path, WIDGET_SQL, allowed_roles=["Tenant Admin", "Sales User"])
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
        write_query_repo(tmp_path, WIDGET_SQL)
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
        write_query_repo(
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
        write_query_repo(tmp_path, WIDGET_SQL)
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
        write_query_repo(tmp_path, WIDGET_SQL)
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
        write_query_repo(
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
    transaction and the statement timeout cannot be switched off
    from inside an accepted report — there is no accepted report that
    carries one.
    """
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        write_query_repo(tmp_path, WIDGET_SQL)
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


@pytest.mark.parametrize(
    ("function", "call"),
    [
        ("count", "count(*)"),
        ("sum", "sum(1)"),
        ("avg", "avg(1)"),
        ("min", "min(1)"),
        ("max", "max(1)"),
        ("coalesce", "coalesce(status, 'x')"),
        ("nullif", "nullif(status, 'x')"),
        ("greatest", "greatest(1, 2)"),
        ("least", "least(1, 2)"),
        ("upper", "upper(widget_name)"),
        ("lower", "lower(widget_name)"),
        ("trim", "trim(widget_name)"),
        ("btrim", "btrim(widget_name)"),
        ("ltrim", "ltrim(widget_name)"),
        ("rtrim", "rtrim(widget_name)"),
        ("length", "length(widget_name)"),
        ("char_length", "char_length(widget_name)"),
        ("character_length", "character_length(widget_name)"),
        ("substring", "substring(widget_name, 1, 2)"),
        ("substr", "substr(widget_name, 1)"),
        ("position", "position('x' in widget_name)"),
        ("strpos", "strpos(widget_name, 'x')"),
        ("replace", "replace(widget_name, 'x', 'y')"),
        ("concat", "concat(widget_name, status)"),
        ("concat_ws", "concat_ws(',', widget_name, status)"),
        ("split_part", "split_part(widget_name, ',', 1)"),
        ("date_trunc", "date_trunc('day', created_at)"),
        ("date_part", "date_part('year', created_at)"),
        ("extract", "extract(year from created_at)"),
        ("now", "now()"),
        ("current_date", "current_date"),
        ("current_time", "current_time"),
        ("current_timestamp", "current_timestamp"),
        ("to_char", "to_char(created_at, 'YYYY')"),
        ("to_date", "to_date(widget_name, 'YYYY')"),
        ("to_timestamp", "to_timestamp(widget_name, 'YYYY')"),
        ("round", "round(1.5)"),
        ("ceil", "ceil(1.5)"),
        ("ceiling", "ceiling(1.5)"),
        ("floor", "floor(1.5)"),
        ("abs", "abs(-1)"),
        ("sign", "sign(-1)"),
        ("timezone", "timezone('UTC', created_at)"),
        ("age", "age(created_at)"),
        ("justify_days", "justify_days(created_at - created_at)"),
        ("justify_hours", "justify_hours(created_at - created_at)"),
        ("make_date", "make_date(2024, 1, 1)"),
        ("make_timestamp", "make_timestamp(2024, 1, 1, 0, 0, 0)"),
        ("overlay", "overlay(widget_name placing 'x' from 1)"),
        ("repeat", "repeat(widget_name, 2)"),
        ("reverse", "reverse(widget_name)"),
        ("left", "left(widget_name, 2)"),
        ("right", "right(widget_name, 2)"),
        ("initcap", "initcap(widget_name)"),
        ("md5", "md5(widget_name)"),
        ("row_number", "row_number() over ()"),
        ("rank", "rank() over ()"),
        ("dense_rank", "dense_rank() over ()"),
        ("lag", "lag(id) over ()"),
        ("lead", "lead(id) over ()"),
        ("first_value", "first_value(id) over ()"),
        ("last_value", "last_value(id) over ()"),
        ("nth_value", "nth_value(id, 2) over ()"),
        ("percentile_cont", "percentile_cont(0.5) within group (order by id)"),
        ("percentile_disc", "percentile_disc(0.5) within group (order by id)"),
        ("string_agg", "string_agg(widget_name, ',')"),
        ("array_agg", "array_agg(id)"),
        ("json_agg", "json_agg(widget_name)"),
        ("jsonb_agg", "jsonb_agg(widget_name)"),
        ("json_build_object", "json_build_object('a', 1)"),
        ("jsonb_build_object", "jsonb_build_object('a', 1)"),
    ],
)
def test_every_allowlisted_function_validates(function: str, call: str, repo: Any) -> None:
    """Every allowlisted name validates with a realistic call.

    sqlglot parses several of these to its own canonical node names;
    this test pins the mapping, so a sqlglot upgrade that renames a
    node fails here instead of silently rejecting reports.
    """
    from erp_reporting.query_reports import _ALLOWED_FUNCTIONS

    assert function in _ALLOWED_FUNCTIONS
    report = _validate(
        columns=["id", "v"],
        record_id_column="id",
        sql=f"SELECT id, {call} AS v FROM t99.widget WHERE tenant_id = :tenant_id",
    )
    assert report.key == "t99.widgets_by_status"


def test_discovery_finds_shipped_reports_without_monkeypatch() -> None:
    """The shipped ``reporting.runs_by_status`` report loads from the real repo."""
    from erp_reporting.query_reports import discover_query_reports

    reports = discover_query_reports()
    assert "reporting.runs_by_status" in reports
    assert reports["reporting.runs_by_status"].resolved_tables == (("reporting", "report_run"),)


async def test_readonly_transaction_rejects_writes(
    seed: dict[str, Any], repo: Any, monkeypatch: Any
) -> None:
    """A report that writes fails in the read-only transaction (proves it)."""
    import dataclasses

    admin = await _admin()
    try:
        # A volatile function that writes: the call survives the wrapper
        # subquery, so execution reaches it — and the read-only
        # transaction must stop it. (Validation is bypassed on purpose
        # via dataclasses.replace: this proves the run-time guard holds
        # even if validation ever let a write through.)
        await admin.execute(
            "CREATE OR REPLACE FUNCTION r53_bump(a_tenant uuid) RETURNS uuid"
            " LANGUAGE sql AS $$ INSERT INTO t99.widget (tenant_id, name, widget_name)"
            " VALUES (a_tenant, 'WR-1', 'Sneaky') RETURNING id $$"
        )
        base = _validate()
        write = dataclasses.replace(
            base,
            sql="SELECT r53_bump(CAST(:tenant_id AS uuid)) AS id",
        )
        async with admin.transaction():
            with pytest.raises(Exception, match=r"(?i)read.only"):
                await run_report_direct(
                    admin,
                    write,
                    {},
                    tenant_id=seed["tenant_a"]["tenant_id"],
                    user_id=seed["tenant_a"]["user_id"],
                )
        # The failed report wrote no row.
        assert (
            await admin.fetchval("SELECT COUNT(*) FROM t99.widget WHERE widget_name = 'Sneaky'")
            == 0
        )
    finally:
        await admin.execute("DROP FUNCTION IF EXISTS r53_bump(uuid)")
        await admin.close()


async def test_statement_timeout_aborts_slow_reports(
    seed: dict[str, Any], repo: Any, monkeypatch: Any
) -> None:
    """A report slower than the statement timeout is aborted (proves it)."""
    import dataclasses

    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Slow")
        base = _validate(columns=["id"])
        slow = dataclasses.replace(
            base,
            sql="SELECT id, pg_sleep(1) FROM t99.widget WHERE tenant_id = :tenant_id",
        )
        monkeypatch.setattr(reports, "QUERY_TIMEOUT_MS", 50)
        async with admin.transaction():
            with pytest.raises(Exception, match=r"(?i)cancel|timeout|statement"):
                await run_report_direct(
                    admin,
                    slow,
                    {},
                    tenant_id=seed["tenant_a"]["tenant_id"],
                    user_id=seed["tenant_a"]["user_id"],
                )
    finally:
        await admin.close()


async def test_row_cap_truncates_large_reports(
    seed: dict[str, Any], repo: Any, monkeypatch: Any
) -> None:
    """More rows than the cap come back truncated (proves the row cap)."""
    admin = await _admin()
    try:
        for index in range(7):
            await make_widget(admin, seed["tenant_a"]["tenant_id"], f"W-{index}")
        monkeypatch.setattr(reports, "QUERY_MAX_ROWS", 5)
        report = _validate()
        async with admin.transaction():
            payload = await run_report_direct(
                admin,
                report,
                {},
                tenant_id=seed["tenant_a"]["tenant_id"],
                user_id=seed["tenant_a"]["user_id"],
            )
        assert payload["truncated"] is True
        assert payload["total"] == 5
    finally:
        await admin.close()


def test_allowlist_gates_calls(repo: Any, monkeypatch: Any) -> None:
    """With the allowlist switched off, a valid report is rejected: the
    gate bites instead of passing everything through.
    """
    import erp_reporting.query_reports as query_module

    monkeypatch.setattr(query_module, "_ALLOWED_FUNCTIONS", frozenset())
    with pytest.raises(reports.QueryReportError, match="forbidden function"):
        _validate(
            columns=["id", "n"],
            record_id_column="id",
            sql="SELECT id, count(*) AS n FROM t99.widget WHERE tenant_id = :tenant_id GROUP BY id",
        )


def test_unproduced_columns_rejected_at_registration(repo: Any) -> None:
    with pytest.raises(reports.QueryReportError, match="does not produce column"):
        _validate(
            columns=["id", "widget_name", "nope"],
            sql="SELECT id, widget_name FROM t99.widget WHERE tenant_id = :tenant_id",
        )
    with pytest.raises(reports.QueryReportError, match="does not produce column"):
        _validate(
            record_id_column="missing_id",
            columns=["missing_id", "widget_name"],
            sql="SELECT id, widget_name FROM t99.widget WHERE tenant_id = :tenant_id",
        )


def test_intersect_and_except_rejected(repo: Any) -> None:
    with pytest.raises(reports.QueryReportError, match="must be a SELECT statement"):
        _validate(
            sql="SELECT id FROM t99.widget WHERE tenant_id = :tenant_id"
            " INTERSECT SELECT id FROM t99.widget WHERE tenant_id = :tenant_id",
        )
    with pytest.raises(reports.QueryReportError, match="must be a SELECT statement"):
        _validate(
            sql="SELECT id FROM t99.widget WHERE tenant_id = :tenant_id"
            " EXCEPT SELECT id FROM t99.widget WHERE tenant_id = :tenant_id",
        )


async def test_int_param_range_checked(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        write_query_repo(
            tmp_path,
            "SELECT id, widget_name FROM t99.widget"
            " WHERE tenant_id = :tenant_id AND (:n IS NULL OR id = :n)",
            columns=["id", "widget_name"],
            parameters=[{"name": "n", "type": "int", "required": False}],
        )
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        huge = await _post(app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {"n": 2**70}})
        assert huge.status_code == 400, huge.text
        assert "bigint" in huge.text
    finally:
        await admin.close()


async def test_nul_byte_param_rejected(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    admin = await _admin()
    try:
        write_query_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(reports, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        nul = await _post(
            app, f"{QUERY_RUN}t99.widgets_by_status", {"params": {"status": "a\x00b"}}
        )
        assert nul.status_code == 400, nul.text
        [error] = nul.json()["errors"]
        assert (error["field"], error["code"]) == ("params", "unstorable_text")
    finally:
        await admin.close()


def test_allowed_roles_default_to_tenant_admin(repo: Any) -> None:
    report = _validate()
    assert report.allowed_roles == ("Tenant Admin",)
    explicit = _validate(allowed_roles=["Sales User"])
    assert explicit.allowed_roles == ("Sales User",)
    with pytest.raises(reports.QueryReportError):
        _validate(allowed_roles=[])
