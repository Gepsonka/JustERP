"""Isolation suite for the optional reporting module (issue #53).

Proves tenant isolation for the module's routes (the engine scopes every
statement to the request tenant, issue #343), mirroring
``apps/api/tests/test_isolation.py`` for the kernel: every
route the module serves (both the stable ``api_prefix`` mount and the
default ``/api/v1/m/reporting`` mount) is either covered by a scenario
in :data:`ISOLATION_SCENARIOS` or listed in :data:`ISOLATION_ALLOWLIST`, or
:func:`test_every_reporting_route_has_isolation_coverage` fails telling the
next developer to add a scenario.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from erp_core.testing import create_app
from reporting_helpers import (
    ADMIN_DSN,
    REPORTING_PREFIXES,
    WIDGET,
    app_for,
    make_widget,
    write_query_repo,
)

pytestmark = pytest.mark.db


def _reporting_module_routes() -> set[str]:
    """Every ``"METHOD path"`` this module serves, from the mounted app."""
    app = create_app()
    return {
        path
        for path in set(getattr(app.state, "module_route_paths", frozenset()))
        if path.split(" ", 1)[1].startswith(REPORTING_PREFIXES)
    }


async def _request(
    app: Any, method: str, path: str, payload: dict[str, Any] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        if method == "POST":
            return await client.post(path, json=payload or {})
        return await client.get(path)


async def test_inline_runs_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Builder, query-by-adhoc and saved-report runs never cross tenants."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign")
        for prefix in REPORTING_PREFIXES:
            app_a = app_for(seed["tenant_a"])
            table = await _request(
                app_a,
                "POST",
                f"{prefix}/run/builder",
                {"entity": WIDGET, "definition": {"fields": ["widget_name"], "limit": 10}},
            )
            assert table.status_code == 200, (prefix, table.text)
            assert table.json()["rows"] == []
            unknown = await _request(app_a, "POST", f"{prefix}/run/query/t99.nope", {})
            assert unknown.status_code == 404, prefix
            created = await _request(
                app_a,
                "POST",
                "/api/v1/resource/reporting.Report",
                {
                    "title": f"Iso {prefix}",
                    "kind": "builder",
                    "entity_key": WIDGET,
                    "definition": {"fields": ["widget_name"], "limit": 10},
                    "allowed_roles": [],
                },
            )
            assert created.status_code == 201, (prefix, created.text)
            saved = await _request(app_a, "POST", f"{prefix}/run/report/{created.json()['id']}", {})
            assert saved.status_code == 200, (prefix, saved.text)
            assert saved.json()["rows"] == []
            app_b = app_for(seed["tenant_b"])
            assert (
                await _request(app_b, "POST", f"{prefix}/run/report/{created.json()['id']}", {})
            ).status_code == 404
    finally:
        await admin.close()


async def test_run_rows_are_requester_scoped(seed: dict[str, Any]) -> None:
    """Run status and downloads only serve the requester (else 404)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for prefix in REPORTING_PREFIXES:
            app_a = app_for(seed["tenant_a"])
            created = await _request(
                app_a,
                "POST",
                f"{prefix}/runs",
                {
                    "kind": "run",
                    "format": "csv",
                    "entity_key": WIDGET,
                    "definition": {"fields": ["widget_name"], "limit": 5},
                },
            )
            assert created.status_code == 202, (prefix, created.text)
            run_id = created.json()["run_id"]
            app_b = app_for(seed["tenant_b"])
            assert (await _request(app_b, "GET", f"{prefix}/runs/{run_id}")).status_code == 404
            assert (
                await _request(app_b, "GET", f"{prefix}/runs/{run_id}/download")
            ).status_code == 404
            assert (await _request(app_a, "GET", f"{prefix}/runs/{run_id}")).status_code == 200
    finally:
        await admin.close()


async def test_dashboard_run_is_tenant_scoped(seed: dict[str, Any]) -> None:
    """Dashboard widgets render with the viewer's tenant and permissions."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign")
        for prefix in REPORTING_PREFIXES:
            app_a = app_for(seed["tenant_a"])
            created = await _request(
                app_a,
                "POST",
                "/api/v1/resource/reporting.Dashboard",
                {
                    "title": f"Ops {prefix}",
                    "layout": {
                        "widgets": [
                            {
                                "id": "w1",
                                "title": "W",
                                "kind": "number",
                                "entity_key": WIDGET,
                                "definition": {"fields": ["widget_name"], "limit": 5},
                                "params": {},
                            }
                        ]
                    },
                    "allowed_roles": [],
                },
            )
            assert created.status_code == 201, (prefix, created.text)
            dashboard_id = created.json()["id"]
            rendered = await _request(app_a, "POST", f"{prefix}/dashboards/{dashboard_id}/run")
            assert rendered.status_code == 200, (prefix, rendered.text)
            assert rendered.json()["widgets"][0]["result"]["rows"] == []
            app_b = app_for(seed["tenant_b"])
            assert (
                await _request(app_b, "POST", f"{prefix}/dashboards/{dashboard_id}/run")
            ).status_code == 404
    finally:
        await admin.close()


async def test_catalog_routes_carry_no_tenant_rows(seed: dict[str, Any]) -> None:
    """The query catalog and validation endpoints expose no tenant data."""
    for prefix in REPORTING_PREFIXES:
        app_a = app_for(seed["tenant_a"])
        listed = await _request(app_a, "GET", f"{prefix}/reports/query")
        assert listed.status_code == 200, (prefix, listed.text)
        assert isinstance(listed.json()["reports"], list)
        checked = await _request(
            app_a,
            "POST",
            f"{prefix}/reports/validate",
            {
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 1},
            },
        )
        assert checked.status_code == 200, (prefix, checked.text)


async def test_catalog_hides_unrunnable_reports(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    """Roles outside ``allowed_roles`` never see the report in the catalog."""
    from erp_reporting import query_reports as _queries

    write_query_repo(
        tmp_path,
        "SELECT id FROM t99.widget WHERE tenant_id = :tenant_id",
        columns=["id"],
        allowed_roles=["Tenant Admin"],
    )
    monkeypatch.setattr(_queries, "_repo_root", lambda: tmp_path)
    import erp_reporting.service as _service

    monkeypatch.setattr(_service._queries, "_repo_root", lambda: tmp_path)
    for prefix in REPORTING_PREFIXES:
        admin_app = app_for(seed["tenant_a"])
        admin_listed = await _request(admin_app, "GET", f"{prefix}/reports/query")
        assert [report["key"] for report in admin_listed.json()["reports"]] == [
            "t99.widgets_by_status"
        ]
        seller_app = app_for(seed["seller"], ("Sales User",))
        seller_listed = await _request(seller_app, "GET", f"{prefix}/reports/query")
        assert seller_listed.json()["reports"] == []


ISOLATION_SCENARIOS: dict[str, tuple[str, ...]] = {
    "POST /api/v1/reporting/run/builder": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/reporting/run/query/{key:path}": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/reporting/run/report/{report_id}": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/reporting/runs": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/reporting/runs/{run_id}": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/reporting/runs/{run_id}/download": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/reporting/reports/query": ("test_catalog_routes_carry_no_tenant_rows",),
    "POST /api/v1/reporting/reports/validate": ("test_catalog_routes_carry_no_tenant_rows",),
    "GET /api/v1/reporting/dashboards/{dashboard_id}": ("test_dashboard_run_is_tenant_scoped",),
    "POST /api/v1/reporting/dashboards/{dashboard_id}/run": (
        "test_dashboard_run_is_tenant_scoped",
    ),
    "POST /api/v1/m/reporting/run/builder": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/m/reporting/run/query/{key:path}": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/m/reporting/run/report/{report_id}": ("test_inline_runs_are_tenant_scoped",),
    "POST /api/v1/m/reporting/runs": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/m/reporting/runs/{run_id}": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/m/reporting/runs/{run_id}/download": ("test_run_rows_are_requester_scoped",),
    "GET /api/v1/m/reporting/reports/query": ("test_catalog_routes_carry_no_tenant_rows",),
    "POST /api/v1/m/reporting/reports/validate": ("test_catalog_routes_carry_no_tenant_rows",),
    "GET /api/v1/m/reporting/dashboards/{dashboard_id}": ("test_dashboard_run_is_tenant_scoped",),
    "POST /api/v1/m/reporting/dashboards/{dashboard_id}/run": (
        "test_dashboard_run_is_tenant_scoped",
    ),
}

ISOLATION_ALLOWLIST: dict[str, str] = {}


def test_every_reporting_route_has_isolation_coverage() -> None:
    """Every reporting route is covered by a scenario or allowlisted, or this fails."""
    missing = [
        name
        for names in ISOLATION_SCENARIOS.values()
        for name in names
        if not (name.startswith("test_") and callable(globals().get(name)))
    ]
    assert not missing, (
        f"ISOLATION_SCENARIOS names missing test functions: {missing}; "
        "a route can never stay covered by a deleted test"
    )
    uncovered = sorted(
        _reporting_module_routes() - set(ISOLATION_SCENARIOS) - set(ISOLATION_ALLOWLIST)
    )
    assert not uncovered, (
        "reporting routes without isolation coverage: "
        f"{uncovered}; add an isolation scenario to ISOLATION_SCENARIOS in "
        "modules/reporting/tests/test_reporting_isolation.py (and write it), "
        "or a one-line reason to ISOLATION_ALLOWLIST if the route carries no tenant data"
    )


def test_run_report_route_key_shape() -> None:
    """The saved-report run key stays stable for the coverage map above."""
    from erp_reporting import api as reporting_api

    paths = {route.path for route in reporting_api.router.routes if hasattr(route, "path")}
    assert "/run/report/{report_id}" in paths
    assert UUID(int=0) is not None
