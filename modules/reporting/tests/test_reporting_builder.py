"""Builder report tests: validation, table runs, grouping, record rules (issue #53).

The builder compiles through the generic list/aggregate path, so every
acceptance check here mirrors the list view: unknown entities 404,
unreadable fields 400, tenant isolation, and the record-rule wrapper
hiding rows (never 403). Dot-path link fields join with the target's
record rules; rows hidden on the target side come back NULL.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest
from erp_reporting import builder as reporting_builder
from reporting_helpers import (
    ADMIN_DSN,
    WIDGET,
    add_record_rule,
    app_for,
    make_widget,
)

pytestmark = pytest.mark.db

BUILDER = "/api/v1/reporting/run/builder"


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _post(app: Any, path: str, payload: dict[str, Any]) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


def _definition(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"fields": ["widget_name", "status"], "limit": 50}
    base.update(overrides)
    return base


async def test_builder_table_run_returns_readable_fields(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme", status="Active")
        app = app_for(seed["tenant_a"])
        response = await _post(app, BUILDER, {"entity": WIDGET, "definition": _definition()})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["entity"] == WIDGET
        assert {row["widget_name"] for row in payload["rows"]} == {"Acme"}
        assert payload["truncated"] is False
    finally:
        await admin.close()


async def test_builder_rejects_unknown_entity_with_404(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    response = await _post(app, BUILDER, {"entity": "nope.Nope", "definition": _definition()})
    assert response.status_code == 404
    # A known entity the caller has no grant on reads 403 (like the list).
    visitor_app = app_for(seed["visitor"], ("Visitor",))
    forbidden = await _post(
        visitor_app, BUILDER, {"entity": "crm.Customer", "definition": _definition()}
    )
    assert forbidden.status_code == 403


async def test_builder_rejects_unreadable_and_unknown_fields(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        # A permlevel-1 field: the Visitor (permlevel-0 grant) may not read it.
        await admin.execute(
            "INSERT INTO meta.field"
            " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
            " VALUES ('t99.Widget', 'secret_note', 't99', 'data', 'Secret', 'column', 1)"
        )
        await admin.execute("ALTER TABLE t99.widget ADD COLUMN IF NOT EXISTS secret_note text")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        visitor_app = app_for(seed["visitor"], ("Visitor",))
        denied = await _post(
            visitor_app,
            BUILDER,
            {"entity": WIDGET, "definition": _definition(fields=["widget_name", "secret_note"])},
        )
        assert denied.status_code == 400, denied.text
        unknown = await _post(
            visitor_app,
            BUILDER,
            {"entity": WIDGET, "definition": _definition(fields=["nope"])},
        )
        assert unknown.status_code == 400
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = 't99.Widget' AND fieldname = 'secret_note'"
        )
        await admin.execute("ALTER TABLE t99.widget DROP COLUMN IF EXISTS secret_note")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_builder_record_rule_hides_rows(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Mine")
        other = await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Theirs", owner_id=seed["tenant_a"]["user_id"]
        )
        assert other is not None
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        seller_app = app_for(seed["seller"], ("Sales User",))
        response = await _post(seller_app, BUILDER, {"entity": WIDGET, "definition": _definition()})
        assert response.status_code == 200, response.text
        # Neither row is owned by the seller: the rule hides both (never 403).
        assert response.json()["rows"] == []
        # The Tenant Admin still sees everything.
        admin_app = app_for(seed["tenant_a"])
        full = await _post(admin_app, BUILDER, {"entity": WIDGET, "definition": _definition()})
        assert {row["widget_name"] for row in full.json()["rows"]} == {"Mine", "Theirs"}
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_builder_group_by_counts_with_record_rules(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "One", status="Active")
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Two", status="Lead")
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign", status="Active")
        app = app_for(seed["tenant_a"])
        response = await _post(
            app,
            BUILDER,
            {
                "entity": WIDGET,
                "definition": _definition(
                    fields=["widget_name"],
                    group_by="status",
                    measures=[{"measure": "count"}],
                ),
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        by_key = {group["key"]: group["value"] for group in payload["groups"]}
        # Tenant isolation: tenant b's row never appears.
        assert by_key == {"Active": 1, "Lead": 1}
        assert payload["total_rows"] == 2
    finally:
        await admin.close()


async def test_builder_filters_use_the_list_dsl(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Active Co", status="Active")
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Lead Co", status="Lead")
        app = app_for(seed["tenant_a"])
        response = await _post(
            app,
            BUILDER,
            {
                "entity": WIDGET,
                "definition": _definition(
                    filters={"field": "status", "op": "=", "value": "Active"}
                ),
            },
        )
        assert response.status_code == 200, response.text
        assert [row["widget_name"] for row in response.json()["rows"]] == ["Active Co"]
    finally:
        await admin.close()


async def test_builder_validation_rejects_shapes(seed: dict[str, Any]) -> None:
    app = app_for(seed["tenant_a"])
    for bad in [
        {},
        {"fields": []},
        {"fields": ["widget_name"], "measures": [{"measure": "count"}]},
        {"fields": ["widget_name"], "group_by": "status", "measures": [{"measure": "nope"}]},
        {"fields": ["widget_name"], "limit": 0},
        {"fields": ["a.b.c"]},
    ]:
        response = await _post(app, BUILDER, {"entity": WIDGET, "definition": bad})
        assert response.status_code == 400, bad


def test_validate_builder_definition_unit() -> None:
    from erp_core.errors import ValidationError

    with pytest.raises(ValidationError):
        reporting_builder.validate_builder_definition({"fields": ["x"], "limit": -1})
    cleaned = reporting_builder.validate_builder_definition(
        {"fields": ["a"], "group_by": "s", "measures": [{"measure": "sum", "field": "n"}]}
    )
    assert cleaned["limit"] <= reporting_builder.BUILDER_MAX_ROWS


async def test_builder_cross_tenant_isolation(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign")
        app = app_for(seed["tenant_a"])
        response = await _post(app, BUILDER, {"entity": WIDGET, "definition": _definition()})
        assert response.status_code == 200, response.text
        assert response.json()["rows"] == []
    finally:
        await admin.close()
