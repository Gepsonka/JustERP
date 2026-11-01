"""Dashboard tests: layout validation and viewer permissions (issue #53).

Dashboards bind saved reports (or query reports, or ad-hoc definitions)
to number cards and charts. Every widget executes through the same run
path as the report viewer with the VIEWER's engine, so a shared
dashboard shows each viewer only the rows they may read; a widget whose
source the viewer cannot read fails individually without hiding the
other widgets.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from reporting_helpers import ADMIN_DSN, WIDGET, add_record_rule, app_for, make_widget

pytestmark = pytest.mark.db

RESOURCE = "/api/v1/resource"


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _request(
    app: Any, method: str, path: str, payload: dict[str, Any] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        if method == "POST":
            return await client.post(path, json=payload or {})
        if method == "GET":
            return await client.get(path)
        raise AssertionError(method)


def _widget(**overrides: Any) -> dict[str, Any]:
    widget: dict[str, Any] = {
        "id": "w1",
        "title": "Widgets",
        "kind": "number",
        "entity_key": WIDGET,
        "definition": {"fields": ["widget_name"], "limit": 50},
        "params": {},
    }
    widget.update(overrides)
    return widget


async def _create_dashboard(app: Any, widgets: list[dict[str, Any]], **extra: Any) -> UUID:
    # NOTE: the generic write path stores missing JSON fields as NULL,
    # so JSON columns (layout, allowed_roles) always ride explicitly.
    body = {"title": "Ops", "layout": {"widgets": widgets}, "allowed_roles": [], **extra}
    response = await _request(app, "POST", f"{RESOURCE}/reporting.Dashboard", body)
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


async def test_dashboard_renders_widgets_live(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        app = app_for(seed["tenant_a"])
        dashboard_id = await _create_dashboard(app, [_widget()])
        rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
        assert rendered.status_code == 200, rendered.text
        widgets = rendered.json()["widgets"]
        assert len(widgets) == 1
        assert widgets[0]["error"] is None
        assert {row["widget_name"] for row in widgets[0]["result"]["rows"]} == {"Acme"}
    finally:
        await admin.close()


async def test_dashboard_shows_viewer_only_visible_rows(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Mine", owner_id=seed["seller"]["user_id"]
        )
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Theirs")
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        admin_app = app_for(seed["tenant_a"])
        dashboard_id = await _create_dashboard(admin_app, [_widget()])
        seller_app = app_for(seed["seller"], ("Sales User",))
        rendered = await _request(
            seller_app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run"
        )
        assert rendered.status_code == 200, rendered.text
        names = {row["widget_name"] for row in rendered.json()["widgets"][0]["result"]["rows"]}
        assert names == {"Mine"}
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_dashboard_widget_failure_is_per_widget(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        app = app_for(seed["tenant_a"])
        dashboard_id = await _create_dashboard(
            app, [_widget(id="bad", title="Bad", entity_key="nope.Nope"), _widget(id="good")]
        )
        rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
        assert rendered.status_code == 200, rendered.text
        by_id = {widget["id"]: widget for widget in rendered.json()["widgets"]}
        assert by_id["bad"]["error"] is not None
        assert by_id["bad"]["result"] is None
        assert {row["widget_name"] for row in by_id["good"]["result"]["rows"]} == {"Acme"}
    finally:
        await admin.close()


async def test_dashboard_layout_validation(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        dashboard_id = await _create_dashboard(app, [_widget()])
        bad_layouts = [
            {"widgets": [{"id": "w1", "kind": "gauge", "entity_key": WIDGET, "definition": {}}]},
            {
                "widgets": [
                    {"id": "w1", "kind": "number", "entity_key": WIDGET, "definition": {}},
                    {"id": "w1", "kind": "number", "entity_key": WIDGET, "definition": {}},
                ]
            },
            {"widgets": [{"id": "w1", "kind": "number"}]},
        ]
        for layout in bad_layouts:
            await admin.execute(
                "UPDATE reporting.dashboard SET layout = $1::jsonb WHERE id = $2",
                __import__("json").dumps(layout),
                dashboard_id,
            )
            rendered = await _request(
                app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run"
            )
            assert rendered.status_code == 400, layout
    finally:
        await admin.close()


async def test_dashboard_allowed_roles_gate(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        response = await _request(
            app,
            "POST",
            f"{RESOURCE}/reporting.Dashboard",
            {
                "title": "Admins only",
                "layout": {"widgets": []},
                "allowed_roles": ["Tenant Admin"],
            },
        )
        assert response.status_code == 201, response.text
        dashboard_id = UUID(response.json()["id"])
        seller_app = app_for(seed["seller"], ("Sales User",))
        assert (
            await _request(seller_app, "GET", f"/api/v1/reporting/dashboards/{dashboard_id}")
        ).status_code == 404
        assert (
            await _request(
                seller_app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run"
            )
        ).status_code == 404
    finally:
        await admin.close()


async def test_saved_report_allowed_roles_gate(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            f"{RESOURCE}/reporting.Report",
            {
                "title": "Admins only",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 10},
                "allowed_roles": ["Tenant Admin"],
            },
        )
        assert created.status_code == 201, created.text
        report_id = UUID(created.json()["id"])
        seller_app = app_for(seed["seller"], ("Sales User",))
        assert (
            await _request(seller_app, "POST", f"/api/v1/reporting/run/report/{report_id}", {})
        ).status_code == 404
    finally:
        await admin.close()
