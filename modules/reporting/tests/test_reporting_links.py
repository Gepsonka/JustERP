"""Reports reach the fields of linked documents as the list does (issue #497)."""

from __future__ import annotations

import json
import random
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.controllers import ControllerRegistry
from erp_core.db import engine_transaction_for_job
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import EngineHandle, EngineRegistries, permission_bundle
from erp_core.sdk.query import (
    compile_list_filter,
    offset_placeholders,
    qualified,
    read_spec,
    record_clause,
    resolve_link_column,
    resolve_sort,
)
from links_world import (
    LINE,
    PLACE,
    VISIT,
    add_custom_fields,
    clear_tenant,
    create_world,
    drop_world,
    fill,
    insert,
)
from reporting_helpers import ADMIN_DSN, app_for

pytestmark = pytest.mark.db

BUILDER = "/api/v1/reporting/run/builder"

#: Every way to reach a place from a visit, and its row.
VISIT_LINKS = ("place", "other_place", "custom_place")


@pytest_asyncio.fixture
async def world(seed: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        await create_world(admin)
        await add_custom_fields(admin, tenant_id)
        ids = await fill(admin, tenant_id)
        await fill(admin, seed["tenant_b"]["tenant_id"])
        yield {**seed, "admin": admin, "ids": ids, "app": app_for(seed["tenant_a"])}
    finally:
        await clear_tenant(admin, tenant_id)
        await drop_world(admin)
        await admin.close()


async def _call(app: Any, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def report(app: Any, entity: str, **definition: Any) -> httpx.Response:
    body = {"entity": entity, "definition": {"fields": ["id"], **definition}}
    return await _call(app, "POST", BUILDER, json=body)


async def listed(
    app: Any, entity: str, *, filters: Any = None, sort: str | None = None
) -> httpx.Response:
    params = {"limit": "200"}
    if filters is not None:
        params["filters"] = json.dumps(filters)
    if sort is not None:
        params["order_by"] = sort
    return await _call(app, "GET", f"/api/v1/resource/{entity}", params=params)


async def same_answer(
    app: Any, entity: str, *, filters: Any = None, sort: str | None = None
) -> list[str]:
    """The ids of the report's rows, which are those of the list in its order."""
    expected = await listed(app, entity, filters=filters, sort=sort)
    got = await report(app, entity, filters=filters, sort=sort)
    asked = f"{entity} {filters} {sort}"
    assert got.status_code == expected.status_code, f"{asked}: {expected.text} / {got.text}"
    assert got.status_code == 200, f"{asked}: {got.text}"
    ids = [row["id"] for row in got.json()["rows"]]
    assert ids == [item["id"] for item in expected.json()["items"]], asked
    counted = await report(app, entity, filters=filters, group_by=_GROUP[entity])
    assert counted.status_code == 200, f"{asked}: {counted.text}"
    groups = counted.json()
    assert groups["total_rows"] == len(ids) == sum(group["value"] for group in groups["groups"])
    return ids


_GROUP = {VISIT: "kind", LINE: "place", PLACE: "region"}

CONDITIONS: list[tuple[str, str, Any]] = [
    ("title", "=", "Mill"),
    ("title", "!=", "Mill"),
    ("title", "like", "%o%"),
    ("city", "in", ["Oslo", "Bergen"]),
    ("size", "between", [3, 5]),
    ("opened", "between", ["2024-01-01", "2024-12-31"]),
    ("city", "is_null", True),
    ("city", "is_null", False),
    ("region.title", "=", "North"),
    ("region.size", ">", 5),
    ("rating", ">", 3),
    ("custom_region.title", "=", "North"),
    ("name", "like", "D-%"),
]


@pytest.mark.parametrize(
    ("entity", "links"),
    [(VISIT, VISIT_LINKS), (LINE, ("place",)), (PLACE, ("region", "custom_region"))],
)
async def test_filters_on_a_linked_field_find_the_rows_of_the_list(
    world: dict[str, Any], entity: str, links: tuple[str, ...]
) -> None:
    found = 0
    for link in links:
        for field, op, value in CONDITIONS:
            if field.count(".") and entity == PLACE:
                continue
            condition = {"field": f"{link}.{field}", "op": op, "value": value}
            found += bool(await same_answer(world["app"], entity, filters=condition))
    assert found > len(links) * 3, "the data must meet the conditions"


async def test_nested_conditions_mix_own_and_linked_fields(world: dict[str, Any]) -> None:
    """Two links to one type, a link to the visit's own type, and the visit's own fields."""
    ids = world["ids"]
    at_mill = {"field": "place.title", "op": "=", "value": "Mill"}
    other_dock = {"field": "other_place.title", "op": "=", "value": "Dock"}
    after_call = {"field": "previous.kind", "op": "=", "value": "Call"}
    after_mill = {"field": "previous.place.title", "op": "=", "value": "Mill"}
    big = {"field": "amount", "op": ">", "value": 20}
    for filters, expected in (
        ({"and": [at_mill, other_dock]}, {"v1"}),
        ({"or": [at_mill, other_dock]}, {"v1", "v5"}),
        ({"and": [after_call, big]}, {"v3", "v5"}),
        ({"and": [{"or": [after_mill, other_dock]}, {"or": [big, after_call]}]}, {"v2", "v5"}),
    ):
        found = await same_answer(world["app"], VISIT, filters=filters)
        assert set(found) == {str(ids[name]) for name in expected}, filters


@pytest.mark.parametrize("direction", ["", "-"])
async def test_sorts_by_a_linked_field_give_the_order_of_the_list(
    world: dict[str, Any], direction: str
) -> None:
    for entity, paths in (
        (VISIT, [f"{link}.{leaf}" for link in VISIT_LINKS for leaf in ("title", "size", "name")]),
        (VISIT, ["place.region.title", "custom_place.region.size", "previous.place.opened"]),
        (VISIT, ["previous.amount", "previous.day", "amount", "modified_at"]),
        (LINE, ["place.title", "place.custom_region.title", "idx", "qty"]),
        (PLACE, ["region.title", "custom_region.size", "size"]),
    ):
        for path in paths:
            await same_answer(world["app"], entity, sort=f"{direction}{path}")
    both = {"field": "place.title", "op": "in", "value": ["Mill", "Dock"]}
    ordered = await same_answer(
        world["app"], VISIT, filters=both, sort=f"{direction}previous.place.title"
    )
    assert len(ordered) == 3


async def _columns(app: Any, entity: str, *names: str) -> dict[str, dict[str, Any]]:
    got = await report(app, entity, fields=[_LABEL[entity], *names])
    assert got.status_code == 200, got.text
    return {row[_LABEL[entity]]: row for row in got.json()["rows"]}


_LABEL = {VISIT: "label", LINE: "note", PLACE: "title"}


async def test_columns_show_the_linked_documents_values(world: dict[str, Any]) -> None:
    app = world["app"]
    visits = await _columns(
        app,
        VISIT,
        *("place.title", "other_place.title", "custom_place.title", "custom_place.rating"),
        *("previous.label", "previous.amount", "place.id"),
    )
    assert {name: visits["v1"][name] for name in visits["v1"] if "." in name} == {
        "place.title": "Mill",
        "other_place.title": "Dock",
        "custom_place.title": "North",
        "custom_place.rating": "4.5",
        "previous.label": None,
        "previous.amount": None,
        "place.id": str(world["ids"]["mill"]),
    }
    assert visits["v2"]["previous.label"] == "v1"
    assert visits["v2"]["previous.amount"] == "10"
    assert visits["v4"]["place.title"] is None
    rows = await _columns(app, LINE, "place.title", "place.rating")
    assert (rows["v3 row"]["place.title"], rows["v3 row"]["place.rating"]) == ("North", "4.5")
    places = await _columns(app, PLACE, "region.title", "custom_region.title")
    assert (places["Mill"]["region.title"], places["Mill"]["custom_region.title"]) == ("North",) * 2


async def test_a_linked_value_that_does_not_fit_is_empty(world: dict[str, Any]) -> None:
    """The stored text of a number field is not shown as its value (issue #482)."""
    await world["admin"].execute(
        'UPDATE t97.place SET custom = custom || \'{"rating": "gold"}\' WHERE id = $1',
        world["ids"]["mill"],
    )
    visits = await _columns(world["app"], VISIT, "place.title", "place.rating")
    assert (visits["v1"]["place.title"], visits["v1"]["place.rating"]) == ("Mill", None)


async def test_groups_and_totals_count_the_rows_a_linked_condition_leaves(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    big_place = {"field": "place.size", "op": "<", "value": 9}
    measures = [{"measure": "count"}, {"measure": "sum", "field": "amount"}]
    for group_by, expected in (
        ("other_place", {"Dock": [1, 10.0], "Mill": [1, 20.0], "Not set": [1, 50.0]}),
        ("custom_place", {"North": [1, 10.0], "Not set": [2, 70.0]}),
        ("previous", {"v1": [2, 70.0], "Not set": [1, 10.0]}),
        ("day", {"Jan 2026": [1, 10.0], "Feb 2026": [1, 20.0], "May 2026": [1, 50.0]}),
    ):
        got = await report(app, VISIT, filters=big_place, group_by=group_by, measures=measures)
        assert got.status_code == 200, got.text
        groups = {group["label"]: group["values"] for group in got.json()["groups"]}
        assert groups == expected, group_by
        assert got.json()["total_rows"] == 3


#: Definitions that name a field no report can use, and the name.
IMPOSSIBLE: list[tuple[dict[str, Any], str]] = [
    ({"filters": {"field": "about.title", "op": "=", "value": "Mill"}}, "about.title"),
    ({"sort": "about.title"}, "about.title"),
    ({"sort": "-about.title"}, "about.title"),
    ({"fields": ["about.title"]}, "about.title"),
    ({"group_by": "about"}, "about"),
    ({"group_by": "about.title"}, "about.title"),
    ({"group_by": "place.title"}, "place.title"),
    ({"group_by": "place.opened", "bucket": "month"}, "place.opened"),
    (
        {"group_by": "kind", "measures": [{"measure": "sum", "field": "place.size"}]},
        "place.size",
    ),
    ({"filters": {"field": "label.title", "op": "=", "value": "x"}}, "label.title"),
    ({"fields": ["label.title"]}, "label.title"),
    ({"fields": ["place.nothing"]}, "place.nothing"),
    ({"fields": ["place."]}, "place."),
    ({"fields": [".title"]}, ".title"),
    ({"fields": ['place."x']}, "place."),
    ({"fields": ["lines.note"]}, "lines.note"),
    ({"filters": {"field": "lines.note", "op": "=", "value": "x"}}, "lines.note"),
    ({"filters": {"field": "place.nothing", "op": "=", "value": "x"}}, "place.nothing"),
    ({"filters": {"field": "place.size", "op": "=", "value": "wide"}}, "size"),
    ({"filters": {"field": "place.opened", "op": "between", "value": ["2026-01-01"]}}, "between"),
    ({"filters": {"field": "done", "op": "<", "value": True}}, "done"),
    ({"filters": {"field": "previous.done", "op": ">=", "value": False}}, "done"),
    ({"sort": "place.rating"}, "rating"),
    ({"sort": "custom_place"}, "custom_place"),
    ({"sort": "place.region.region.title"}, "place.region.region.title"),
]


@pytest.mark.parametrize(("definition", "named"), IMPOSSIBLE)
async def test_a_field_no_report_can_use_is_named_in_a_400(
    world: dict[str, Any], definition: dict[str, Any], named: str
) -> None:
    got = await report(world["app"], VISIT, **definition)
    assert got.status_code == 400, got.text
    assert named in got.json()["detail"]


# ---------------------------------------------------------------------------
# Rights
# ---------------------------------------------------------------------------


async def _place_rule(world: dict[str, Any], *cities: str) -> None:
    """Sales users read only places in ``cities``."""
    await world["admin"].execute(
        "INSERT INTO meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 't97', ARRAY['Sales User'], ARRAY['read'], $2::jsonb, TRUE)",
        PLACE,
        json.dumps({"field": "city", "op": "in", "value": list(cities)}),
    )
    invalidate_all_cached()


async def _share(world: dict[str, Any], entity: str, name: str) -> None:
    await world["admin"].execute(
        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " VALUES ($1, $2, $3, $4)",
        world["tenant_a"]["tenant_id"],
        entity,
        world["ids"][name],
        world["seller"]["user_id"],
    )


async def test_a_place_the_caller_may_not_see_has_no_values(world: dict[str, Any]) -> None:
    """Its fields match nothing, sort last, and stay out of columns and group labels."""
    ids, seller = world["ids"], app_for(world["seller"], ("Sales User",))
    await _place_rule(world, "Bergen")

    async def titled(*titles: str) -> set[str]:
        condition = {"field": "place.title", "op": "in", "value": list(titles)}
        found = await same_answer(seller, VISIT, filters=condition)
        return {name for name, value in ids.items() if str(value) in found}

    assert await titled("Mill", "Dock", "North") == {"v1", "v5"}
    for sort in ("place.title", "-place.title", "custom_place.title", "-place.region.title"):
        await same_answer(seller, VISIT, sort=sort)
    columns = ("place.title", "custom_place.title", "place.region")
    visits = await _columns(seller, VISIT, *columns)
    assert {name: row["place.title"] for name, row in visits.items()} == {
        "v1": "Mill",
        "v2": None,
        "v3": None,
        "v4": None,
        "v5": "Mill",
    }
    assert [name for name, row in visits.items() if row["custom_place.title"]] == ["v3"]
    grouped = await report(seller, VISIT, group_by="place")
    labels = {group["label"] for group in grouped.json()["groups"]}
    assert labels == {"Mill", str(ids["dock"]), str(ids["north"]), "Not set"}
    # Through a hidden region a visible place leads nowhere either.
    region = {"field": "place.region.title", "op": "=", "value": "North"}
    assert await same_answer(seller, VISIT, filters=region) == []

    await _share(world, PLACE, "dock")
    assert await titled("Mill", "Dock", "North") == {"v1", "v2", "v5"}
    assert (await _columns(seller, VISIT, *columns))["v2"]["place.title"] == "Dock"


async def test_a_user_permission_on_the_linked_type_narrows_the_report(
    world: dict[str, Any],
) -> None:
    ids, seller = world["ids"], app_for(world["seller"], ("Sales User",))
    await world["admin"].execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, $3, $4)",
        world["tenant_a"]["tenant_id"],
        world["seller"]["user_id"],
        PLACE,
        str(ids["mill"]),
    )
    invalidate_all_cached()
    condition = {"field": "place.city", "op": "is_null", "value": False}
    found = set(await same_answer(seller, VISIT, filters=condition, sort="-place.title"))
    assert found <= {str(ids["v1"]), str(ids["v5"])}


@pytest.mark.parametrize(
    "path", ["place.secret", "custom_place.secret", "hidden_place.title", "previous.hidden_place"]
)
async def test_a_hidden_field_can_not_be_asked_for(world: dict[str, Any], path: str) -> None:
    """Not as a column, and not by the rows, the order or the groups it would give."""
    seller = app_for(world["seller"], ("Sales User",))
    condition = {"field": path, "op": "is_null", "value": False}
    for definition in (
        {"fields": [path]},
        {"filters": condition},
        {"filters": {"or": [{"field": "amount", "op": ">", "value": 1}, condition]}},
        {"filters": condition, "group_by": "kind"},
        {"sort": path},
        {"sort": f"-{path}"},
        {"group_by": path},
        {"group_by": "kind", "measures": [{"measure": "max", "field": path}]},
    ):
        got = await report(seller, VISIT, **definition)
        assert got.status_code == 400, f"{definition}: {got.text}"
        assert path in got.json()["detail"]


async def test_without_a_right_on_the_linked_type_its_fields_are_refused(
    world: dict[str, Any],
) -> None:
    await world["admin"].execute(
        "DELETE FROM meta.permission WHERE entity_key = $1 AND role = 'Sales User'", PLACE
    )
    invalidate_all_cached()
    seller = app_for(world["seller"], ("Sales User",))
    condition = {"field": "place.title", "op": "=", "value": "Mill"}
    assert (await listed(seller, VISIT, filters=condition)).status_code == 403
    for definition in (
        {"filters": condition},
        {"sort": "place.title"},
        {"fields": ["place.title"]},
    ):
        assert (await report(seller, VISIT, **definition)).status_code == 403


@pytest.mark.parametrize("sort", ["-amount", "place.title"])
async def test_a_query_may_join_the_table_it_renames(world: dict[str, Any], sort: str) -> None:
    """Every condition names the spec's alias, so a second visit in the query confuses nothing."""
    tenant_id, admin = world["tenant_a"]["tenant_id"], world["admin"]
    small = {"field": "amount", "op": "<", "value": 50}
    await admin.execute(
        "INSERT INTO meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 't97', ARRAY['Sales User'], ARRAY['read'], $2::jsonb, TRUE)",
        VISIT,
        json.dumps(small),
    )
    invalidate_all_cached()
    own = {"field": "kind", "op": "=", "value": "Call"}
    linked = {"field": "place.size", "op": ">", "value": 1}
    async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
        engine = EngineHandle(
            tx=tx,
            registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
            tenant_id=tenant_id,
            user_id=world["seller"]["user_id"],
            roles=("Sales User",),
        )
        spec, _ = await read_spec(tx, tenant_id, VISIT, alias="mine")
        grants = await permission_bundle(engine, VISIT)
        params: list[Any] = [tenant_id]
        filters, values = await compile_list_filter(
            engine, bundle=spec, grants=grants, filters=json.dumps({"and": [own, linked]})
        )
        where = offset_placeholders(str(filters), len(params))
        params += values
        rule, values = await record_clause(
            *(engine, grants, spec.spec, VISIT, "read"),
            offset=len(params),
            table_alias=spec.alias,
        )
        params += values
        title, values = await resolve_link_column(
            engine, bundle=spec, grants=grants, name="other_place.title"
        )
        title = offset_placeholders(title, len(params))
        params += values
        plan = await resolve_sort(engine, bundle=spec, grants=grants, order_by=sort)
        order = offset_placeholders(plan.order_sql, len(params))
        params += plan.expr_params
        rows = await tx.connection.fetch(
            f"SELECT mine.label, {title} AS title FROM {qualified(spec)} AS mine"  # noqa: S608
            f" LEFT JOIN {qualified(spec)} AS before"
            " ON before.id = mine.previous AND before.tenant_id = $1"
            f" WHERE mine.tenant_id = $1 AND {where} AND {rule} ORDER BY {order}",
            *params,
        )
    assert [tuple(row) for row in rows] == [("v2", "Mill"), ("v1", "Dock")]


# ---------------------------------------------------------------------------
# Saved reports and dashboards
# ---------------------------------------------------------------------------

_LINKED = {
    "fields": ["label", "custom_place.title"],
    "filters": {"field": "place.title", "op": "=", "value": "Mill"},
    "sort": "-other_place.title",
    "limit": 10,
}


async def test_a_saved_report_is_checked_and_runs(world: dict[str, Any]) -> None:
    app = world["app"]
    draft = {"kind": "builder", "entity_key": VISIT, "definition": _LINKED}
    checked = await _call(app, "POST", "/api/v1/reporting/reports/validate", json=draft)
    assert checked.status_code == 200, checked.text
    body = {**draft, "title": "At the mill", "allowed_roles": []}
    saved = await _call(app, "POST", "/api/v1/resource/reporting.Report", json=body)
    assert saved.status_code == 201, saved.text
    path = f"/api/v1/reporting/run/report/{saved.json()['id']}"
    ran = await _call(app, "POST", path, json={})
    assert ran.status_code == 200, ran.text
    assert [row["label"] for row in ran.json()["rows"]] == ["v1", "v5"]


async def test_a_file_needs_the_export_right_on_a_type_reached_by_a_custom_link(
    world: dict[str, Any],
) -> None:
    allow = (
        "UPDATE meta.permission SET can_export = TRUE WHERE role = 'Sales User' AND entity_key = $1"
    )
    seller = app_for(world["seller"], ("Sales User",))
    order = {"kind": "export", "format": "csv", "entity_key": VISIT}
    order["definition"] = {"fields": ["label", "custom_place.title"]}
    for entity, status in ((VISIT, 403), (PLACE, 202)):
        await world["admin"].execute(allow, entity)
        invalidate_all_cached()
        answer = await _call(seller, "POST", "/api/v1/reporting/runs", json=order)
        assert answer.status_code == status, answer.text


async def test_a_dashboard_shows_the_widget_that_works_beside_one_that_cannot(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    impossible = {**_LINKED, "sort": "about.title"}
    grouped = {**_LINKED, "group_by": "custom_place"}
    widgets = [
        {"id": str(index), "title": "W", "kind": "number", "entity_key": VISIT, "params": {}}
        | {"definition": definition}
        for index, definition in enumerate((_LINKED, impossible, grouped))
    ]
    body = {"title": "Ops", "layout": {"widgets": widgets}, "allowed_roles": []}
    saved = await _call(app, "POST", "/api/v1/resource/reporting.Dashboard", json=body)
    assert saved.status_code == 201, saved.text
    path = f"/api/v1/reporting/dashboards/{saved.json()['id']}/run"
    shown = await _call(app, "POST", path)
    assert shown.status_code == 200, shown.text
    table, refused, groups = shown.json()["widgets"]
    assert [row["label"] for row in table["result"]["rows"]] == ["v1", "v5"]
    assert "about.title" in refused["error"]
    assert groups["result"]["total_rows"] == 2


# ---------------------------------------------------------------------------
# Buckets of the first and the last day (issue #500)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bucket", ["day", "week", "month", "year"])
async def test_the_first_and_last_day_group_with_the_other_dates(
    world: dict[str, Any], bucket: str
) -> None:
    """``9999-12-31``, "until further notice", is stored as ``infinity`` by the driver."""
    admin, tenant_id = world["admin"], world["tenant_a"]["tenant_id"]
    for day in (date.max, date(9999, 12, 31), date(9999, 12, 30), date.min, date(1, 1, 2)):
        await insert(admin, VISIT, tenant_id, label="edge", day=day)
    got = await report(world["app"], VISIT, group_by="day", bucket=bucket)
    assert got.status_code == 200, got.text
    groups = [(group["key"], group["value"]) for group in got.json()["groups"]]
    assert groups[-1] == (None, 1)
    keys = [key for key, _ in groups[:-1]]
    assert keys == sorted(set(keys))
    last = [("9999-12-30", 1), ("9999-12-31", 2)]
    first = [("0001-01-01", 1), ("0001-01-02", 1)]
    if bucket != "day":
        starts = {"week": "9999-12-27", "month": "9999-12-01", "year": "9999-01-01"}
        last, first = [(starts[bucket], 3)], [("0001-01-01", 2)]
    assert groups[: len(first)] == first
    assert groups[-1 - len(last) : -1] == last
    # The summary of the list groups with the same code.
    params = {"group_by": "day", "bucket": bucket, "limit": "50"}
    card = await _call(world["app"], "GET", f"/api/v1/resource/{VISIT}/aggregate", params=params)
    assert card.status_code == 200, card.text
    assert [(group["key"], group["value"]) for group in card.json()["groups"]] == groups


# ---------------------------------------------------------------------------
# Random definitions
# ---------------------------------------------------------------------------

_VALUES: dict[str, list[Any]] = {
    "title": ["Mill", "Dock", "North", "%o%", ""],
    "city": ["Oslo", "Bergen", None],
    "size": [3, 5, 9, "x"],
    "opened": ["2025-02-03", "2024-07-01", "later"],
    "secret": ["m", "d"],
    "rating": [2, "4.5", 9],
    "label": ["v1", "v3"],
    "amount": [10, 30, 50],
    "kind": ["Call", "Audit"],
    "day": ["2026-01-07", "2026-05-07"],
    "nothing": ["x"],
}
_PATHS = [
    *(f"{link}.{leaf}" for link in VISIT_LINKS for leaf in ("title", "city", "size", "opened")),
    *("place.secret", "custom_place.rating", "hidden_place.title", "about.title", "place.nothing"),
    *("previous.label", "previous.amount", "previous.kind", "previous.day", "previous.nothing"),
    *("place.region.title", "previous.place.size", "previous.custom_place.city"),
    *("place.custom_region.rating", "previous.previous.label", "label", "amount", "kind", "day"),
]


def _random_filter(rng: random.Random, depth: int = 0) -> dict[str, Any]:
    if depth < 3 and rng.random() < 0.45:
        parts = [_random_filter(rng, depth + 1) for _ in range(rng.randint(1, 3))]
        return {rng.choice(["and", "or"]): parts}
    path = rng.choice(_PATHS)
    values = _VALUES[path.rpartition(".")[2]]
    op = rng.choice(["=", "!=", "<", ">=", "in", "not_in", "like", "between", "is_null"])
    value: Any = rng.choice(values)
    if op in ("in", "not_in", "between"):
        value = [rng.choice(values) for _ in range(2)]
    elif op == "is_null":
        value = rng.random() < 0.5
    return {"field": path, "op": op, "value": value}


@pytest.mark.parametrize("who", ["admin", "seller"])
async def test_random_definitions_get_the_answer_of_the_list(
    world: dict[str, Any], who: str
) -> None:
    app = world["app"]
    if who == "seller":
        app = app_for(world["seller"], ("Sales User",))
        await _place_rule(world, "Bergen")
        await _share(world, PLACE, "dock")
    rng = random.Random(497)
    answered = 0
    for _ in range(120):
        filters = _random_filter(rng) if rng.random() < 0.8 else None
        sort = rng.choice(["", "-"]) + rng.choice(_PATHS) if rng.random() < 0.7 else None
        expected = await listed(app, VISIT, filters=filters, sort=sort)
        got = await report(app, VISIT, filters=filters, sort=sort)
        asked = f"{filters} {sort}"
        assert expected.status_code in (200, 400), f"{asked}: {expected.text}"
        assert got.status_code == expected.status_code, f"{asked}: {got.text}"
        if got.status_code == 200:
            assert [row["id"] for row in got.json()["rows"]] == [
                item["id"] for item in expected.json()["items"]
            ], asked
            answered += 1
    assert answered > 30
