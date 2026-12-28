"""Dashboard tests: layout validation and viewer permissions (issue #53).

Dashboards bind saved reports (or query reports, or ad-hoc definitions)
to number cards and charts. Every widget executes through the same run
path as the report viewer with the VIEWER's engine, so a shared
dashboard shows each viewer only the rows they may read; a widget whose
source the viewer cannot read fails individually without hiding the
other widgets.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from reporting_helpers import (
    ADMIN_DSN,
    WIDGET,
    WIDGET_SQL,
    add_record_rule,
    app_for,
    make_widget,
)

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
        if method == "PATCH":
            return await client.patch(path, json=payload or {})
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


async def test_dashboard_save_through_api(seed: dict[str, Any]) -> None:
    """Layout edits save through the generic API with the document version."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            f"{RESOURCE}/reporting.Dashboard",
            {"title": "Ops", "layout": {"widgets": []}, "allowed_roles": []},
        )
        assert created.status_code == 201, created.text
        dashboard_id = created.json()["id"]
        version = created.json()["version"]
        widget = {
            "id": "w1",
            "title": "Widgets",
            "kind": "number",
            "entity_key": WIDGET,
            "definition": {"fields": ["widget_name"], "limit": 5},
            "params": {},
        }
        saved = await _request(
            app,
            "PATCH",
            f"{RESOURCE}/reporting.Dashboard/{dashboard_id}",
            {"layout": {"widgets": [widget]}, "version": version},
        )
        assert saved.status_code == 200, saved.text
        layout = saved.json()["layout"]
        if isinstance(layout, str):
            import json as _json

            layout = _json.loads(layout)
        assert layout["widgets"][0]["id"] == "w1"
        # Without the version the write is refused (optimistic locking).
        stale = await _request(
            app,
            "PATCH",
            f"{RESOURCE}/reporting.Dashboard/{dashboard_id}",
            {"layout": {"widgets": []}},
        )
        assert stale.status_code == 400, stale.text
        # A stale version conflicts instead of silently overwriting.
        conflict = await _request(
            app,
            "PATCH",
            f"{RESOURCE}/reporting.Dashboard/{dashboard_id}",
            {"layout": {"widgets": []}, "version": version},
        )
        assert conflict.status_code == 409, conflict.text
    finally:
        await admin.close()


async def test_dashboard_widget_bound_to_saved_report(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            f"{RESOURCE}/reporting.Report",
            {
                "title": "Widgets",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 50},
                "allowed_roles": [],
            },
        )
        assert created.status_code == 201, created.text
        report_id = created.json()["id"]
        dashboard_id = await _create_dashboard(
            app, [{"id": "w1", "title": "W", "kind": "number", "report_id": report_id}]
        )
        rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
        assert rendered.status_code == 200, rendered.text
        widgets = rendered.json()["widgets"]
        assert widgets[0]["error"] is None
        assert {row["widget_name"] for row in widgets[0]["result"]["rows"]} == {"Acme"}
    finally:
        await admin.close()


async def test_dashboard_widget_bound_to_query_name(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    from erp_reporting import query_reports as _queries
    from reporting_helpers import write_query_repo

    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        write_query_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(_queries, "_repo_root", lambda: tmp_path)
        import erp_reporting.service as _service

        monkeypatch.setattr(_service._queries, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        dashboard_id = await _create_dashboard(
            app,
            [
                {
                    "id": "w1",
                    "title": "W",
                    "kind": "number",
                    "query_name": "t99.widgets_by_status",
                }
            ],
        )
        rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
        assert rendered.status_code == 200, rendered.text
        widgets = rendered.json()["widgets"]
        assert widgets[0]["error"] is None, widgets[0]
        assert {row["widget_name"] for row in widgets[0]["result"]["rows"]} == {"Acme"}
    finally:
        await admin.close()


async def _store_layout(dashboard_id: UUID, widgets: list[dict[str, Any]]) -> None:
    """Past the save's check: what an older row or a report deleted since leaves."""
    admin = await _admin()
    try:
        await admin.execute(
            "UPDATE reporting.dashboard SET layout = $2::jsonb WHERE id = $1",
            dashboard_id,
            json.dumps({"widgets": widgets}),
        )
    finally:
        await admin.close()


async def test_dashboard_widget_with_bad_id_fails_cleanly(seed: dict[str, Any]) -> None:
    """A widget with a malformed report_id is a 400, never a 500, saved or run."""
    app = app_for(seed["tenant_a"])
    bad = {"id": "w1", "title": "W", "kind": "number", "report_id": "not-a-uuid", "params": {}}
    refused = await _request(app, "POST", f"{RESOURCE}/reporting.Dashboard", _new_dashboard([bad]))
    assert "UUID" in _refused(refused)
    dashboard_id = await _create_dashboard(app, [_widget()])
    await _store_layout(dashboard_id, [bad])
    rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
    assert rendered.status_code == 200, rendered.text
    widget = rendered.json()["widgets"][0]
    assert widget["result"] is None
    assert "UUID" in widget["error"]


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
            await _request(seller_app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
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


async def test_a_dashboard_and_a_report_without_roles_are_open_to_nobody_in_particular(
    seed: dict[str, Any],
) -> None:
    app = app_for(seed["tenant_a"])
    for entity, values in (
        ("reporting.Dashboard", {"title": "Empty", "layout": {"widgets": []}}),
        (
            "reporting.Report",
            {
                "title": "Plain",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 5},
            },
        ),
    ):
        created = await _request(app, "POST", f"{RESOURCE}/{entity}", values)
        assert created.status_code == 201, created.text
        assert json.loads(created.json()["allowed_roles"]) == []


# -- the report of a widget is checked when the dashboard is saved (#571) -----


async def _saved_report(app: Any, **extra: Any) -> str:
    body = {
        "title": f"Report {uuid.uuid4().hex[:8]}",
        "kind": "builder",
        "entity_key": WIDGET,
        "definition": {"fields": ["widget_name"], "limit": 50},
        "allowed_roles": [],
        **extra,
    }
    response = await _request(app, "POST", f"{RESOURCE}/reporting.Report", body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _bound(report_id: str, wid: str = "w1") -> dict[str, Any]:
    return {"id": wid, "title": "Saved", "kind": "number", "report_id": report_id}


def _new_dashboard(widgets: list[dict[str, Any]]) -> dict[str, Any]:
    return {"title": f"Ops {uuid.uuid4().hex[:8]}", "layout": {"widgets": widgets}}


async def _delete_report(report_id: str) -> None:
    admin = await _admin()
    try:
        await admin.execute(
            "UPDATE reporting.report SET deleted_at = now() WHERE id = $1", UUID(report_id)
        )
    finally:
        await admin.close()


def _refused(response: httpx.Response) -> str:
    assert response.status_code == 400, response.text
    assert [error["field"] for error in response.json()["errors"]] == ["layout"]
    return str(response.json()["errors"][0]["message"])


async def test_a_widget_names_a_report_of_this_company(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    theirs = await _saved_report(app_for(seed["tenant_b"]))
    deleted = await _saved_report(app)
    await _delete_report(deleted)
    for report_id in (str(uuid.uuid4()), theirs, deleted, "not-a-report"):
        _refused(
            await _request(
                app, "POST", f"{RESOURCE}/reporting.Dashboard", _new_dashboard([_bound(report_id)])
            )
        )
    mine = await _saved_report(app)
    dashboard_id = await _create_dashboard(app, [_bound(mine)])
    url = f"{RESOURCE}/reporting.Dashboard/{dashboard_id}"
    stored = (await _request(app, "GET", url)).json()
    _refused(
        await _request(
            app,
            "PATCH",
            url,
            {
                "version": stored["version"],
                "layout": {"widgets": [_bound(mine), _bound(theirs, "w2")]},
            },
        )
    )
    assert (await _request(app, "GET", url)).json()["layout"] == stored["layout"]


async def test_a_dashboard_stays_editable_when_a_report_is_gone(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    first, second = await _saved_report(app), await _saved_report(app)
    dashboard_id = await _create_dashboard(app, [_bound(first)])
    await _delete_report(first)
    url = f"{RESOURCE}/reporting.Dashboard/{dashboard_id}"
    stored = (await _request(app, "GET", url)).json()
    widgets = [_bound(first), _bound(second, "w2")]
    changed = await _request(
        app, "PATCH", url, {"version": stored["version"], "layout": {"widgets": widgets}}
    )
    assert changed.status_code == 200, changed.text


async def test_a_dashboard_with_an_id_that_is_none_can_be_repaired(seed: dict[str, Any]) -> None:
    """Saved before ids were checked: it takes a new name and a good report."""
    app = app_for(seed["tenant_a"])
    mine = await _saved_report(app)
    dashboard_id = await _create_dashboard(app, [_bound(mine)])
    await _store_layout(dashboard_id, [_bound("not-a-report")])
    url = f"{RESOURCE}/reporting.Dashboard/{dashboard_id}"

    async def patch(values: dict[str, Any]) -> httpx.Response:
        version = (await _request(app, "GET", url)).json()["version"]
        return await _request(app, "PATCH", url, {"version": version, **values})

    renamed = await patch({"title": "Renamed"})
    assert renamed.status_code == 200, renamed.text
    kept = [_bound("not-a-report"), _bound(mine, "w2")]
    added = await patch({"layout": {"widgets": kept}})
    assert added.status_code == 200, added.text
    for other in ("not-one-either", str(uuid.uuid4())):
        _refused(await patch({"layout": {"widgets": [_bound(other)]}}))
    repaired = await patch({"layout": {"widgets": [_bound(mine)]}})
    assert repaired.status_code == 200, repaired.text


async def test_a_dead_report_stays_in_any_spelling(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    report = await _saved_report(app)
    dashboard_id = await _create_dashboard(app, [_bound(report)])
    await _delete_report(report)
    url = f"{RESOURCE}/reporting.Dashboard/{dashboard_id}"
    stored = (await _request(app, "GET", url)).json()
    changed = await _request(
        app,
        "PATCH",
        url,
        {"version": stored["version"], "layout": {"widgets": [_bound(report.upper())]}},
    )
    assert changed.status_code == 200, changed.text


async def test_a_widget_names_a_report_its_author_may_open(seed: dict[str, Any]) -> None:
    closed = await _saved_report(app_for(seed["tenant_a"]), allowed_roles=["Sales Manager"])
    response = await _request(
        app_for(seed["tenant_a"]),
        "POST",
        f"{RESOURCE}/reporting.Dashboard",
        _new_dashboard([_bound(closed)]),
    )
    assert "cannot open" in _refused(response)


async def test_a_stored_report_id_opens_nothing_of_another_company(seed: dict[str, Any]) -> None:
    """No save stores one, but a run does not rely on that."""
    app = app_for(seed["tenant_a"])
    theirs = await _saved_report(app_for(seed["tenant_b"]))
    dashboard_id = await _create_dashboard(app, [_bound(await _saved_report(app))])
    await _store_layout(dashboard_id, [_bound(theirs)])
    rendered = await _request(app, "POST", f"/api/v1/reporting/dashboards/{dashboard_id}/run")
    assert rendered.status_code == 200, rendered.text
    [widget] = rendered.json()["widgets"]
    assert widget["result"] is None
    assert widget["error"].startswith("Unknown ")
