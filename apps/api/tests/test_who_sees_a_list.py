"""Whatever its order, page and filter: a list shows only what somebody may see.

How the list is read doesn't matter here, so this must hold after every change to it
(issue #573): the access rule is in one condition for some lists, and in each of
several parts for others.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.read import list_documents
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from scratch import drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WIDGET = "t99.Widget"
OWN, TWO, NOTHING = "T573 only own", "T573 two statuses", "T573 no grant"
#: The rule of the two statuses, and User Permissions for some documents.
BOTH = "T573 both"
ME, SOMEBODY = uuid.uuid4(), uuid.uuid4()
NAMES = {f"W-{number:02d}" for number in range(30)}


def _status(name: str) -> str:
    return ("Lead", "Active", "Inactive")[int(name[2:]) % 3]


def _phone(name: str) -> str | None:
    return f"+{int(name[2:]) % 5}" if int(name[2:]) % 5 else None


#: ``phone`` is empty for some, and an order by it has those last.
SORTS = tuple(
    f"{sign}{column}"
    for column in ("modified_at", "created_at", "name", "widget_name", "status", "phone")
    for sign in ("", "-")
)
#: A filter, and the names it leaves.
FILTERS: tuple[tuple[dict[str, Any] | None, set[str]], ...] = (
    (None, NAMES),
    (
        {"field": "status", "op": "in", "value": ["Lead", "Active"]},
        {name for name in NAMES if _status(name) != "Inactive"},
    ),
    (
        {"field": "status", "op": "!=", "value": "Lead"},
        {name for name in NAMES if _status(name) != "Lead"},
    ),
    (
        {"field": "phone", "op": "is_null", "value": False},
        {name for name in NAMES if _phone(name) is not None},
    ),
)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def seen(request: pytest.FixtureRequest) -> AsyncIterator[tuple[UUID, dict[str, set[str]]]]:
    """A company with widgets of mine, of others and shared with me: who may see which."""
    tenant, shared = uuid.uuid4(), request.param
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    rows = [
        (
            tenant,
            uuid.uuid4(),
            name,
            _status(name),
            ME if number % 4 == 0 else uuid.uuid4(),
            _phone(name),
        )
        for number, name in enumerate(sorted(NAMES))
    ]
    mine = {name for _, _, name, _, owner, _ in rows if owner == ME}
    theirs = [(one, name) for _, one, name, _, owner, _ in rows if owner != ME][::5]
    shares = {name for _, name in theirs} if shared else set()
    two = {name for _, _, name, status, _, _ in rows if status != "Inactive"}
    permitted = rows[::2]
    both = two & {name for _, _, name, _, _, _ in permitted}
    try:
        await admin.execute(
            "create index on t99.widget (tenant_id, status, modified_at desc, id);"
            "create index on t99.widget (tenant_id, owner_id, modified_at desc, id);"
        )
        await admin.execute(
            "insert into core.tenant (id, name, slug) values ($1, 'Seen573', $2)",
            tenant,
            f"seen573-{tenant.hex[:12]}",
        )
        await admin.execute('insert into core."user" (id) values ($1), ($2)', ME, SOMEBODY)
        await admin.executemany(
            "insert into meta.permission (entity_key, role, permlevel, module, can_read, if_owner)"
            " values ($1, $2, 0, 't99', true, $3)",
            [(WIDGET, OWN, True), (WIDGET, TWO, False), (WIDGET, BOTH, False)],
        )
        await admin.execute(
            "insert into meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
            " values ($1, 't99', $2, '{read}', $3::jsonb, true)",
            WIDGET,
            [TWO, BOTH],
            json.dumps({"field": "status", "op": "in", "value": ["Lead", "Active"]}),
        )
        await admin.executemany(
            "insert into t99.widget (tenant_id, id, name, widget_name, status, owner_id, phone)"
            " values ($1, $2, $3, $3, $4, $5, $6)",
            rows,
        )
        await admin.executemany(
            "insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " values ($1, $2, $3, $4)",
            [
                (tenant, WIDGET, one, person)
                for one, name in theirs
                if name in shares
                for person in (ME, SOMEBODY)
            ],
        )
        await admin.executemany(
            "insert into core.user_permission (tenant_id, user_id, entity_key, value)"
            " values ($1, $2, $3, $4)",
            [(tenant, SOMEBODY, WIDGET, one) for _, one, _, _, _, _ in permitted],
        )
        invalidate_all_cached()
        yield (
            tenant,
            {
                OWN: mine | shares,
                TWO: two | shares,
                NOTHING: shares,
                BOTH: both | shares,
            },
        )
    finally:
        await admin.execute("delete from core.doc_share where tenant_id = $1", tenant)
        await admin.execute("delete from core.user_permission where tenant_id = $1", tenant)
        await admin.execute("delete from meta.record_rule where entity_key = $1", WIDGET)
        await drop_widget(admin)
        await admin.execute("delete from core.tenant where id = $1", tenant)
        await admin.execute('delete from core."user" where id in ($1, $2)', ME, SOMEBODY)
        invalidate_all_cached()
        await admin.close()
        await close_pool()


@pytest.mark.parametrize(
    ("seen", "role"),
    [
        (True, OWN),
        (True, TWO),
        (True, NOTHING),
        (True, BOTH),
        (False, OWN),
        (False, TWO),
        (False, BOTH),
    ],
    ids=[
        "own, shares",
        "two statuses, shares",
        "only shares",
        "rule and permissions, shares",
        "own",
        "two statuses",
        "rule and permissions",
    ],
    indirect=["seen"],
)
async def test_a_list_shows_only_what_somebody_may_see(
    seen: tuple[UUID, dict[str, set[str]]], role: str
) -> None:
    tenant, visible = seen
    async with engine_transaction_for_job(tenant_id=tenant) as tx:
        registries = EngineRegistries(
            controllers=ControllerRegistry(), hooks=HookRegistry(), services=get_service_registry()
        )
        person = SOMEBODY if role == BOTH else ME
        engine = EngineHandle(
            tx=tx, registries=registries, tenant_id=tenant, user_id=person, roles=(role,)
        )
        for order_by in (None, *SORTS):
            for node, left in FILTERS:
                found = await _names(engine, order_by, node)
                assert sorted(found) == sorted(visible[role] & left), (order_by, node)


async def _names(
    engine: EngineHandle, order_by: str | None, node: dict[str, Any] | None
) -> list[str]:
    """The names on all pages, a few on each."""
    names: list[str] = []
    cursor: str | None = None
    while True:
        page = await list_documents(
            engine,
            WIDGET,
            filters=None if node is None else json.dumps(node),
            fields="name",
            order_by=order_by,
            limit=7,
            cursor=cursor,
        )
        names += [item["name"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            return names
