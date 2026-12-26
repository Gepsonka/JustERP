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
from erp_core.controllers import ControllerRegistry
from erp_core.db import engine_transaction_for_job
from erp_core.hooks import HookRegistry
from erp_core.sdk import EngineHandle, EngineRegistries
from erp_core.testing import index_plan, logged_queries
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
        await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Mine", owner_id=seed["seller"]["user_id"]
        )
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Theirs")
        await make_widget(admin, seed["tenant_b"]["tenant_id"], "Foreign")
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        grouped = {
            "entity": WIDGET,
            "definition": _definition(
                fields=["widget_name"],
                group_by="status",
                measures=[{"measure": "count"}],
            ),
        }
        # The seller's groups count only owned rows (plus the unowned
        # default-status row is hidden, never 403).
        seller_app = app_for(seed["seller"], ("Sales User",))
        seller_groups = (await _post(seller_app, BUILDER, grouped)).json()["groups"]
        assert {group["value"] for group in seller_groups} == {1}
        # The Tenant Admin aggregates everything in the tenant.
        admin_app = app_for(seed["tenant_a"])
        response = await _post(admin_app, BUILDER, grouped)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["total_rows"] == 2
        # Tenant isolation: tenant b's row never appears.
        assert {group["key"] for group in payload["groups"]} == {"Lead"}
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def _ensure_ref_link(admin: asyncpg.Connection, tenant_id: Any) -> str:
    """Add a ``ref`` self-link to ``t99.Widget`` (definition + column)."""
    import json as _json

    await admin.execute("ALTER TABLE t99.widget ADD COLUMN IF NOT EXISTS ref uuid")
    original = await admin.fetchval(
        "SELECT definition::text FROM meta.entity WHERE key = 't99.Widget'"
    )
    definition = _json.loads(original)
    definition["fields"].append({"name": "ref", "type": "link", "label": "Ref", "target": WIDGET})
    await admin.execute(
        "UPDATE meta.entity SET definition = $1::jsonb WHERE key = 't99.Widget'",
        _json.dumps(definition),
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ('t99.Widget', 'ref', 't99', 'link', 'Ref', 'column')"
    )
    from erp_core.metadata.compiler import invalidate_all_cached

    invalidate_all_cached()
    return original


async def _drop_ref_link(admin: asyncpg.Connection, original: str) -> None:
    await admin.execute(
        "UPDATE meta.entity SET definition = $1::jsonb WHERE key = 't99.Widget'", original
    )
    await admin.execute(
        "DELETE FROM meta.field WHERE entity_key = 't99.Widget' AND fieldname = 'ref'"
    )
    await admin.execute("ALTER TABLE t99.widget DROP COLUMN IF EXISTS ref")
    from erp_core.metadata.compiler import invalidate_all_cached

    invalidate_all_cached()


async def test_builder_groups_truncate(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        # 55 distinct links: the run keeps 50 groups and folds the tail.
        original = await _ensure_ref_link(admin, seed["tenant_a"]["tenant_id"])
        try:
            for index in range(55):
                target = await make_widget(admin, seed["tenant_a"]["tenant_id"], f"T-{index:02d}")
                source = await make_widget(admin, seed["tenant_a"]["tenant_id"], f"W-{index:02d}")
                await admin.execute("UPDATE t99.widget SET ref = $1 WHERE id = $2", target, source)
            app = app_for(seed["tenant_a"])
            response = await _post(
                app,
                BUILDER,
                {
                    "entity": WIDGET,
                    "definition": _definition(
                        fields=["widget_name"],
                        group_by="ref",
                        measures=[{"measure": "count"}],
                    ),
                },
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["truncated"] is True
            assert len(payload["groups"]) == reporting_builder.BUILDER_MAX_GROUPS + 1
            assert payload["groups"][-1]["key"] == "__other__"
            # 55 linked sources plus 55 unlinked targets.
            assert payload["total_rows"] == 110
        finally:
            await _drop_ref_link(admin, original)
    finally:
        await admin.close()


async def test_builder_group_by_unreadable_field_rejected(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.field"
            " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
            " VALUES ('t99.Widget', 'secret_note', 't99', 'data', 'Secret', 'column', 1)"
        )
        await admin.execute("ALTER TABLE t99.widget ADD COLUMN IF NOT EXISTS secret_note text")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        visitor_app = app_for(seed["visitor"], ("Visitor",))
        for definition in (
            _definition(group_by="secret_note", measures=[{"measure": "count"}]),
            _definition(
                fields=["widget_name"],
                group_by="status",
                measures=[{"measure": "sum", "field": "secret_note"}],
            ),
        ):
            response = await _post(
                visitor_app, BUILDER, {"entity": WIDGET, "definition": definition}
            )
            assert response.status_code == 400, (definition, response.text)
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = 't99.Widget' AND fieldname = 'secret_note'"
        )
        await admin.execute("ALTER TABLE t99.widget DROP COLUMN IF EXISTS secret_note")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_builder_dot_path_link_field(seed: dict[str, Any]) -> None:
    """Single-level ``link.leaf`` fields resolve through the target's rules."""
    admin = await _admin()
    try:
        original = await _ensure_ref_link(admin, seed["tenant_a"]["tenant_id"])
        target = await make_widget(admin, seed["tenant_a"]["tenant_id"], "Target")
        source = await make_widget(admin, seed["tenant_a"]["tenant_id"], "Source")
        await admin.execute("UPDATE t99.widget SET ref = $1 WHERE id = $2", target, source)
        app = app_for(seed["tenant_a"])
        response = await _post(
            app,
            BUILDER,
            {
                "entity": WIDGET,
                "definition": _definition(fields=["widget_name", "ref.widget_name"]),
            },
        )
        assert response.status_code == 200, response.text
        rows = {row["widget_name"]: row for row in response.json()["rows"]}
        assert rows["Source"]["ref.widget_name"] == "Target"
        assert rows["Target"]["ref.widget_name"] is None
    finally:
        await _drop_ref_link(admin, original)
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
    # Server-side bounds: limits clamp, measure lists are capped.
    assert (
        reporting_builder.validate_builder_definition({"fields": ["a"], "limit": 5000})["limit"]
        == reporting_builder.BUILDER_MAX_ROWS
    )
    with pytest.raises(ValidationError):
        reporting_builder.validate_builder_definition(
            {
                "fields": ["a"],
                "group_by": "s",
                "measures": [{"measure": "count"}] * (reporting_builder.BUILDER_MAX_MEASURES + 1),
            }
        )


async def test_builder_filter_on_hidden_field_rejected(seed: dict[str, Any]) -> None:
    """Filtering by an unreadable field is a 400, exactly like the list.

    The builder compiles filters through the generic list path, so a
    filter that names a field above the caller's permlevel is refused
    the same way the list refuses it: no value oracle, and the hidden
    value itself never renders.
    """
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.field"
            " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
            " VALUES ('t99.Widget', 'secret_note', 't99', 'data', 'Secret', 'column', 1)"
        )
        await admin.execute("ALTER TABLE t99.widget ADD COLUMN IF NOT EXISTS secret_note text")
        row_id = await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        await admin.execute("UPDATE t99.widget SET secret_note = 's3cr3t' WHERE id = $1", row_id)
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        visitor_app = app_for(seed["visitor"], ("Visitor",))
        response = await _post(
            visitor_app,
            BUILDER,
            {
                "entity": WIDGET,
                "definition": _definition(
                    filters={"field": "secret_note", "op": "=", "value": "s3cr3t"}
                ),
            },
        )
        assert response.status_code == 400, response.text
        assert "not readable for your roles" in response.text
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = 't99.Widget' AND fieldname = 'secret_note'"
        )
        await admin.execute("ALTER TABLE t99.widget DROP COLUMN IF EXISTS secret_note")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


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


async def test_builder_rows_come_in_the_order_of_the_list(seed: dict[str, Any]) -> None:
    """The order is the engine's: NULLs last, and by default from the index (issue #481)."""
    admin = await _admin()
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        for name, email in (("Ann", None), ("Bea", "b@test.example"), ("Cid", "c@test.example")):
            widget = await make_widget(admin, tenant_id, name)
            await admin.execute("UPDATE t99.widget SET email = $2 WHERE id = $1", widget, email)
    finally:
        await admin.close()
    app = app_for(seed["tenant_a"])
    for sort, names in (("email", ["Bea", "Cid", "Ann"]), ("-email", ["Cid", "Bea", "Ann"])):
        response = await _post(
            app, BUILDER, {"entity": WIDGET, "definition": _definition(sort=sort)}
        )
        assert [row["widget_name"] for row in response.json()["rows"]] == names, sort

    async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
        engine = EngineHandle(
            tx=tx,
            registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
            tenant_id=tenant_id,
            user_id=seed["tenant_a"]["user_id"],
            roles=("Tenant Admin",),
        )
        async with logged_queries(tx.connection) as queries:
            await reporting_builder.run_builder(engine, WIDGET, _definition())
        [query] = [query for query in queries if 'AS "_base"' in query.sql]
        plan = await index_plan(tx.connection.unscoped, query)
    assert [step["Node Type"] for step in plan] == ["Limit", "Index Scan"]
