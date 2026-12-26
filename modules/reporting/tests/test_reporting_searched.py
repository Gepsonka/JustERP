"""Report files that filter or sort by linked records they do not show (issue #512).

Which rows are in such a file tells about the linked records. ``t99.Widget``
links to ``t99.Node`` here, and that to ``t99.Gauge``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from reporting_helpers import ADMIN_DSN, WIDGET, add_record_rule, app_for
from scratch import (
    GAUGE,
    NODE,
    delete_node_rows,
    drop_gauge,
    drop_node,
    ensure_gauge,
    ensure_node,
    link_widgets,
    make_node,
    unlink_widgets,
)
from test_reporting_runs import RUNS, _can_download, _finished_run, _request

pytestmark = pytest.mark.db

SEARCHES: dict[str, tuple[dict[str, Any], str]] = {
    "filter": ({"filters": {"field": "node.title", "op": "=", "value": "North"}}, NODE),
    "filter in a group": (
        {
            "filters": {
                "and": [
                    {"field": "widget_name", "op": "=", "value": "Acme"},
                    {"or": [{"field": "node.title", "op": "=", "value": "North"}]},
                ]
            }
        },
        NODE,
    ),
    "sort": ({"sort": "-node.title"}, NODE),
    "sort over two links": ({"sort": "node.gauge.title"}, GAUGE),
}


@pytest_asyncio.fixture
async def linked(seed: dict[str, Any]) -> AsyncIterator[asyncpg.Connection]:
    """One widget at the node "North"."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        await ensure_node(admin)
        await ensure_gauge(admin)
        await link_widgets(admin, tenant_id)
        invalidate_all_cached()
        node_id = await make_node(admin, tenant_id, "North")
        await admin.execute(
            "INSERT INTO t99.widget (tenant_id, name, widget_name, custom)"
            " VALUES ($1, $2, 'Acme', $3::jsonb)",
            tenant_id,
            f"WDG-{uuid.uuid4().hex[:8]}",
            json.dumps({"node": node_id}),
        )
        yield admin
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        await unlink_widgets(admin, tenant_id)
        await delete_node_rows(admin, tenant_id)
        await drop_node(admin)
        await drop_gauge(admin)
        invalidate_all_cached()
        await admin.close()


def _order(search: dict[str, Any], *fields: str) -> dict[str, Any]:
    return {
        "entity_key": WIDGET,
        "definition": {"fields": [*(fields or ("widget_name",))], "limit": 50, **search},
    }


@pytest.mark.parametrize("name", list(SEARCHES))
async def test_a_file_is_gone_with_the_records_it_was_searched_by(
    seed: dict[str, Any], linked: asyncpg.Connection, name: str
) -> None:
    search, target = SEARCHES[name]
    tenant_id: UUID = seed["tenant_a"]["tenant_id"]
    app = app_for(seed["tenant_a"])
    run_id = await _finished_run(linked, app, tenant_id, _order(search))
    plain = await _finished_run(linked, app, tenant_id, _order({}))
    assert await _can_download(app, run_id)

    hides_north = {"field": "title", "op": "!=", "value": "North"}
    await add_record_rule(linked, roles=["Tenant Admin"], filter=hides_north, entity=target)
    assert not await _can_download(app, run_id)
    assert await _can_download(app, plain)
    # Written under the rule, the file tells nothing the rule hides.
    assert await _can_download(app, await _finished_run(linked, app, tenant_id, _order(search)))


async def test_more_access_does_not_close_a_file(
    seed: dict[str, Any], linked: asyncpg.Connection
) -> None:
    """One more share, or a rule less, on the type it shows and on the one it is sorted by."""
    member = seed["tenant_a"]
    tenant_id: UUID = member["tenant_id"]
    app = app_for(member)
    for entity, field in ((WIDGET, "widget_name"), (NODE, "title")):
        rule = {"field": field, "op": "!=", "value": "Hidden"}
        await add_record_rule(linked, roles=["Tenant Admin"], filter=rule, entity=entity)
    run_id = await _finished_run(linked, app, tenant_id, _order({"sort": "node.title"}))
    assert await _can_download(app, run_id)
    try:
        for entity in (WIDGET, NODE):
            await linked.execute(
                "INSERT INTO core.doc_share"
                " (tenant_id, entity_key, document_id, shared_with_user_id)"
                " VALUES ($1, $2, gen_random_uuid(), $3)",
                tenant_id,
                entity,
                member["user_id"],
            )
            assert await _can_download(app, run_id), entity
        shared_too = await _finished_run(linked, app, tenant_id, _order({"sort": "node.title"}))
    finally:
        await linked.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)
    assert await _can_download(app, run_id)
    assert not await _can_download(app, shared_too)

    # A rule more closes it, whether or not it hides anything.
    await add_record_rule(
        linked,
        roles=["Tenant Admin"],
        filter={"field": "title", "op": "!=", "value": "South"},
        entity=NODE,
    )
    assert not await _can_download(app, run_id)
    await linked.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
    invalidate_all_cached()
    assert await _can_download(app, run_id)
    assert await _can_download(app, shared_too)


@pytest.mark.parametrize("name", list(SEARCHES))
async def test_a_file_is_gone_with_the_field_it_was_searched_by(
    seed: dict[str, Any], linked: asyncpg.Connection, name: str
) -> None:
    search, target = SEARCHES[name]
    app = app_for(seed["tenant_a"], ("Tenant Admin",))
    run_id = await _finished_run(linked, app, seed["tenant_a"]["tenant_id"], _order(search))
    await linked.execute(
        "UPDATE meta.field SET permlevel = 2 WHERE entity_key = $1 AND fieldname = 'title'", target
    )
    invalidate_all_cached()
    assert not await _can_download(app, run_id)


async def test_searching_by_a_record_type_needs_no_right_to_export_it(
    seed: dict[str, Any], linked: asyncpg.Connection
) -> None:
    app = app_for(seed["seller"], ("Sales Manager", "Node Viewer"))
    await linked.execute(
        "UPDATE core.role SET name = 'Sales Manager' WHERE id IN"
        " (SELECT role_id FROM core.user_role WHERE user_id = $1)",
        seed["seller"]["user_id"],
    )
    await linked.execute(
        "WITH viewer AS (INSERT INTO core.role (id, tenant_id, name)"
        " VALUES (gen_random_uuid(), $1, 'Node Viewer') RETURNING id)"
        " INSERT INTO core.user_role (tenant_id, user_id, role_id) SELECT $1, $2, id FROM viewer",
        seed["seller"]["tenant_id"],
        seed["seller"]["user_id"],
    )
    by_title = {"sort": "node.title"}
    run_id = await _finished_run(linked, app, seed["seller"]["tenant_id"], _order(by_title))
    assert await _can_download(app, run_id)
    shown = await _request(
        app,
        "POST",
        RUNS,
        {"kind": "export", "format": "csv", **_order(by_title, "widget_name", "node.title")},
    )
    assert shown.status_code == 403, shown.text
