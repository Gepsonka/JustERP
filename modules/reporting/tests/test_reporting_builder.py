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
from erp_core.metadata.compiler import invalidate_all_cached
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
        invalidate_all_cached()
        await admin.close()


async def test_more_shared_records_than_a_filter_may_name_are_in_a_report(
    seed: dict[str, Any],
) -> None:
    """The access rule names them all (issue #602)."""
    tenant_id, seller = seed["tenant_a"]["tenant_id"], seed["seller"]["user_id"]
    count = 501
    admin = await _admin()
    try:
        await make_widget(admin, tenant_id, "Hidden")
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        await admin.execute(
            "WITH made AS (INSERT INTO t99.widget (tenant_id, name, widget_name)"
            " SELECT $1, 'W-' || n, 'W-' || n FROM generate_series(1, $3::int) AS n RETURNING id)"
            " INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " SELECT $1, $4, id, $2 FROM made",
            tenant_id,
            seller,
            count,
            WIDGET,
        )
        app = app_for(seed["seller"], ("Sales User",))
        rows = await _post(app, BUILDER, {"entity": WIDGET, "definition": _definition(limit=50)})
        assert len(rows.json()["rows"]) == 50, rows.text
        grouping = _definition(
            fields=["widget_name"], group_by="status", measures=[{"measure": "count"}]
        )
        groups = await _post(app, BUILDER, {"entity": WIDGET, "definition": grouping})
        assert groups.json()["total_rows"] == count, groups.text
    finally:
        await admin.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        invalidate_all_cached()
        await admin.close()


async def test_builder_groups_custom_numbers_and_dates_beside_another_tenants_text(
    seed: dict[str, Any],
) -> None:
    """The tenant is part of a custom value's cast, also under the builder's alias (#474)."""
    tenant_a, tenant_b = seed["tenant_a"]["tenant_id"], seed["tenant_b"]["tenant_id"]
    admin = await _admin()
    try:
        for name, fieldtype in (("score", "decimal"), ("due", "date")):
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field',"
                " jsonb_build_object('name', $3::text, 'type', $4::text, 'label', $3::text))",
                tenant_a,
                WIDGET,
                name,
                fieldtype,
            )
        for tenant_id, custom in (
            (tenant_a, '{"score": "7.50", "due": "2026-03-01"}'),
            (tenant_b, '{"score": "gold", "due": "soon"}'),
        ):
            widget_id = await make_widget(admin, tenant_id, "Scored")
            await admin.execute(
                "UPDATE t99.widget SET custom = $2::jsonb WHERE id = $1", widget_id, custom
            )
        invalidate_all_cached()
        response = await _post(
            app_for(seed["tenant_a"]),
            BUILDER,
            {
                "entity": WIDGET,
                "definition": _definition(
                    fields=["widget_name"],
                    filters={"field": "score", "op": ">", "value": 1},
                    group_by="due",
                    bucket="month",
                    measures=[{"measure": "sum", "field": "score"}],
                ),
            },
        )
        assert response.status_code == 200, response.text
        assert [group["value"] for group in response.json()["groups"]] == ["7.5"]
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_a)
        invalidate_all_cached()
        await admin.close()


@pytest.mark.parametrize("group_by", [None, "due"])
async def test_a_custom_value_that_does_not_fit_fails_no_report(
    seed: dict[str, Any], group_by: str | None
) -> None:
    """It counts as empty, in a table and in a total (#482)."""
    tenant = seed["tenant_a"]["tenant_id"]
    admin = await _admin()
    try:
        for name, fieldtype in (("score", "decimal"), ("due", "date")):
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field',"
                " jsonb_build_object('name', $3::text, 'type', $4::text, 'label', $3::text))",
                tenant,
                WIDGET,
                name,
                fieldtype,
            )
        for name, custom in (
            ("Good", '{"score": "7.50", "due": "2026-03-01"}'),
            ("Bad", '{"score": "gold", "due": "soon"}'),
        ):
            await admin.execute(
                "UPDATE t99.widget SET custom = $2::jsonb WHERE id = $1",
                await make_widget(admin, tenant, name),
                custom,
            )
        invalidate_all_cached()
        grouping = {
            "group_by": group_by,
            "bucket": "month",
            "measures": [{"measure": "sum", "field": "score"}],
        }
        definition = _definition(
            fields=["widget_name", "score", "due"], **(grouping if group_by else {})
        )
        response = await _post(
            app_for(seed["tenant_a"]), BUILDER, {"entity": WIDGET, "definition": definition}
        )
        assert response.status_code == 200, response.text
        if group_by is None:
            rows = {row["widget_name"]: row for row in response.json()["rows"]}
            assert (rows["Bad"]["score"], rows["Bad"]["due"]) == (None, None)
            assert float(rows["Good"]["score"]) == 7.5
        else:
            values = [group["value"] for group in response.json()["groups"]]
            assert sorted(float(value or 0) for value in values) == [0, 7.5]
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant)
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
        *(
            {"fields": ["widget_name"], "group_by": "status", "measures": [measure]}
            for measure in (
                {"measure": ["count"]},
                {"measure": {"a": 1}},
                {"measure": None},
                {"measure": "sum", "field": ["score"]},
                {"measure": "sum", "field": {"a": 1}},
                {"measure": "sum", "field": 7},
            )
        ),
        *(
            {"fields": ["widget_name"], "filters": {"field": "widget_name", "op": op, "value": v}}
            for op, v in (("=", "a\x00b"), ("like", "a\\"))
        ),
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
