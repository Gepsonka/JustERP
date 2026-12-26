"""Builder reports come in the engine's order, read from its index (issue #481)."""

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
from reporting_helpers import ADMIN_DSN, WIDGET, app_for, make_widget

pytestmark = pytest.mark.db

DEFINITION = {"fields": ["widget_name", "status"], "limit": 50}


async def _run(seed: dict[str, Any], definition: dict[str, Any]) -> list[dict[str, Any]]:
    transport = httpx.ASGITransport(app=app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/reporting/run/builder", json={"entity": WIDGET, "definition": definition}
        )
    assert response.status_code == 200, response.text
    return list(response.json()["rows"])


async def test_builder_rows_come_in_the_order_of_the_list(seed: dict[str, Any]) -> None:
    """The order is the engine's: NULLs last, and by default from the index (issue #481)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        for name, email in (("Ann", None), ("Bea", "b@test.example"), ("Cid", "c@test.example")):
            widget = await make_widget(admin, tenant_id, name)
            await admin.execute("UPDATE t99.widget SET email = $2 WHERE id = $1", widget, email)
    finally:
        await admin.close()
    for sort, names in (("email", ["Bea", "Cid", "Ann"]), ("-email", ["Cid", "Bea", "Ann"])):
        rows = await _run(seed, {**DEFINITION, "sort": sort})
        assert [row["widget_name"] for row in rows] == names, sort

    async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
        engine = EngineHandle(
            tx=tx,
            registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
            tenant_id=tenant_id,
            user_id=seed["tenant_a"]["user_id"],
            roles=("Tenant Admin",),
        )
        async with logged_queries(tx.connection) as queries:
            await reporting_builder.run_builder(engine, WIDGET, DEFINITION)
        [query] = [query for query in queries if 'AS "_base"' in query.sql]
        plan = await index_plan(tx.connection.unscoped, query)
    assert [step["Node Type"] for step in plan] == ["Limit", "Index Scan"]


@pytest.mark.parametrize("sort", ["phone", "-phone"])
async def test_builder_rows_with_the_same_value_come_in_the_order_of_their_ids(
    seed: dict[str, Any], sort: str
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        names = {
            await make_widget(admin, tenant_id, name, phone="+36-1"): name
            for name in ("Ann", "Bea")
        }
        # Stored against the order of the ids, so that reading the table does not give it.
        for widget in sorted(names, reverse=True):
            await admin.execute("UPDATE t99.widget SET notes = 'moved' WHERE id = $1", widget)
    finally:
        await admin.close()
    rows = await _run(seed, {**DEFINITION, "sort": sort})
    assert [row["widget_name"] for row in rows] == [names[widget] for widget in sorted(names)]
