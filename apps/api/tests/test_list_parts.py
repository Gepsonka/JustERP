"""A list read in parts is the list read as one, whoever looks at it (issue #573).

The list as one query is what is compared with: the same endpoint, with
:mod:`erp_api.resource.parts` dividing nothing. Both walk through all
pages, so the order, the ties and the places between two pages are compared too.
"""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource import parts, read
from erp_api.resource.compiled import _bundle_for, _read_spec, _record_clause
from erp_api.resource.filters import _resolve_sort
from erp_api.resource.read import list_documents
from erp_core.controllers import ControllerRegistry
from erp_core.data.pages import Reached
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from erp_core.testing import index_plan, logged_queries
from scratch import drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WIDGET = "t99.Widget"
#: "Old" is a choice the field no longer has, and a document may have none.
STATUSES = ("Lead", "Active", "Active", "Active", "Inactive", "Old", None)
OWNERS = tuple(uuid.uuid4() for _ in range(5))
ME = OWNERS[0]
NEWEST = datetime(2026, 1, 9, tzinfo=UTC)

pytestmark = pytest.mark.db


@dataclass(frozen=True, slots=True)
class Caller:
    """A person: the grants of their role, its rule, and what is shared with them."""

    name: str
    grant: str | None = "all"  # "own": if_owner
    rule: dict[str, Any] | None = None
    shares: int = 0
    permitted: int = 0  # User Permissions for so many single documents
    level: int = 0  # of the fields that the role reads
    user_id: UUID = field(default_factory=uuid.uuid4)

    @property
    def role(self) -> str:
        return f"T573 {self.name}"


def _where(name: str, op: str, value: Any) -> dict[str, Any]:
    return {"field": name, "op": op, "value": value}


OWN_OR_LEAD = {"or": [_where("owner_id", "=", "$user.id"), _where("status", "=", "Lead")]}
CALLERS = (
    Caller("all"),
    Caller("all, shares", shares=12),
    Caller("only shares", grant=None, shares=40),
    Caller("own", grant="own", user_id=ME),
    Caller("own, shares", grant="own", shares=25, user_id=OWNERS[1]),
    Caller("own none, shares", grant="own", shares=25),
    Caller("own, some permitted, shares", "own", None, 25, 60, user_id=OWNERS[2]),
    Caller(
        "own of a status, shares", "own", _where("status", "!=", "Active"), 25, user_id=OWNERS[3]
    ),
    Caller("two statuses", rule=_where("status", "in", ["Lead", "Old"])),
    Caller("two statuses, shares", rule=_where("status", "in", ["Lead", "Old"]), shares=25),
    Caller("all but, shares", rule=_where("status", "not_in", ["Active", "Old"]), shares=25),
    Caller("two owners, shares", "all", _where("owner_id", "in", [*map(str, OWNERS[:2])]), 25),
    Caller("own or a status, shares", rule=OWN_OR_LEAD, shares=25),
    # Level 0 is the switch for all fields, and a share opens it for its document.
    Caller("own without fields, shares", grant="own", shares=25, level=1, user_id=OWNERS[4]),
)
#: With them every list has a second condition or no index to divide by.
UNDIVIDED = ("only shares", "own", "own or a status, shares")
FILTERS: tuple[dict[str, Any] | None, ...] = (
    None,
    _where("status", "=", "Inactive"),
    _where("status", "in", ["Inactive"]),
    _where("status", "in", ["Lead", "Old", "Lead"]),
    _where("status", "in", ["Active", "Lead", "Nothing"]),
    _where("status", "!=", "Active"),
    _where("status", "!=", "Nothing"),
    _where("status", "not_in", ["Active", "Lead", "Lead"]),
    _where("status", "is_null", True),
    # Two spellings of one id.
    _where("owner_id", "in", [str(ME), str(ME).upper(), str(OWNERS[3])]),
    _where("owner_id", "!=", str(ME)),
    {"or": [_where("status", "=", "Lead"), _where("owner_id", "=", str(ME))]},
    {
        "and": [
            _where("status", "in", ["Lead", "Inactive"]),
            {"and": [_where("owner_id", "in", [*map(str, OWNERS[1:4])])]},
            _where("widget_name", "like", "%1%"),
        ]
    },
    {"and": [_where("status", "!=", "Lead"), _where("status", "not_in", ["Active"])]},
)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()
        await close_pool()


@pytest_asyncio.fixture
async def tenant_id(admin: asyncpg.Connection) -> AsyncIterator[UUID]:
    """A company with 160 widgets of random status, owner and time, and the callers."""
    parts._index_answers.clear()
    tenant, foreign = uuid.uuid4(), uuid.uuid4()
    chance = random.Random(573)
    await ensure_widget(admin)
    try:
        await admin.execute(
            "alter table t99.widget drop constraint ck_widget_status, alter status drop not null;"
            "create index on t99.widget (tenant_id, status, modified_at desc, id);"
            "create index on t99.widget (tenant_id, owner_id, modified_at desc, id);"
            # Only the roles that may see more than level 0 are shown the notes.
            "update meta.field set permlevel = 1"
            " where entity_key = 't99.Widget' and fieldname = 'notes'"
        )
        for company in (tenant, foreign):
            await admin.execute(
                "insert into core.tenant (id, name, slug) values ($1, 'Parts573', $2)",
                company,
                f"parts573-{company.hex[:12]}",
            )
            await admin.executemany(
                "insert into t99.widget (tenant_id, id, name, widget_name, notes, status,"
                " owner_id, modified_at, deleted_at) values ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                [
                    (
                        company,
                        uuid.uuid4(),
                        f"W-{number:03d}",
                        f"Widget {number}",
                        f"note {number}",
                        chance.choice(STATUSES),
                        chance.choice(OWNERS),
                        # Few different times: ties decide most of the order.
                        NEWEST - timedelta(hours=chance.randrange(12)),
                        NEWEST if chance.random() < 0.1 else None,
                    )
                    for number in range(160)
                ],
            )
        ids = [
            row["id"]
            for row in await admin.fetch("select id from t99.widget where tenant_id = $1", tenant)
        ]
        for caller in CALLERS:
            await admin.execute('insert into core."user" (id) values ($1)', caller.user_id)
            await _add_caller(admin, tenant, caller, ids, chance)
        invalidate_all_cached()
        yield tenant
    finally:
        for company in (tenant, foreign):
            for table in ("core.doc_share", "core.user_permission", "audit.change_log"):
                await admin.execute(f"delete from {table} where tenant_id = $1", company)  # noqa: S608 fixed names
        await admin.execute("delete from meta.record_rule where entity_key = $1", WIDGET)
        await drop_widget(admin)
        await admin.execute("delete from core.tenant where id = any($1)", [tenant, foreign])
        await admin.execute(
            'delete from core."user" where id = any($1)', [caller.user_id for caller in CALLERS]
        )
        invalidate_all_cached()


async def _add_caller(
    admin: asyncpg.Connection,
    tenant: UUID,
    caller: Caller,
    ids: Sequence[UUID],
    chance: random.Random,
) -> None:
    if caller.grant is not None:
        await admin.execute(
            "insert into meta.permission (entity_key, role, permlevel, module, can_read, if_owner)"
            " values ($1, $2, $3, 't99', true, $4)",
            WIDGET,
            caller.role,
            caller.level,
            caller.grant == "own",
        )
    if caller.rule is not None:
        await admin.execute(
            "insert into meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
            " values ($1, 't99', $2, '{read}', $3::jsonb, true)",
            WIDGET,
            [caller.role],
            json.dumps(caller.rule),
        )
    await admin.executemany(
        "insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " values ($1, $2, $3, $4)",
        [(tenant, WIDGET, one, caller.user_id) for one in chance.sample(ids, caller.shares)],
    )
    await admin.executemany(
        "insert into core.user_permission (tenant_id, user_id, entity_key, value)"
        " values ($1, $2, $3, $4)",
        [(tenant, caller.user_id, WIDGET, one) for one in chance.sample(ids, caller.permitted)],
    )


@asynccontextmanager
async def _engine(tenant: UUID, caller: Caller) -> AsyncIterator[EngineHandle]:
    async with engine_transaction_for_job(tenant_id=tenant) as tx:
        yield EngineHandle(
            tx=tx,
            registries=EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            ),
            tenant_id=tenant,
            user_id=caller.user_id,
            roles=(caller.role,),
        )


async def _page(
    engine: EngineHandle, node: dict[str, Any] | None, limit: int, **more: Any
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"fields": None, "order_by": None, "cursor": None, **more}
    filters = None if node is None else json.dumps(node)
    return await list_documents(engine, WIDGET, filters=filters, limit=limit, **arguments)


async def _walk(
    engine: EngineHandle, node: dict[str, Any] | None, limit: int, cursor: str | None = None
) -> list[dict[str, Any]]:
    """Every document of the list as the caller sees it, from ``cursor`` on."""
    seen: list[dict[str, Any]] = []
    for _ in range(200):
        page = await _page(engine, node, limit, cursor=cursor)
        seen += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return seen
    raise AssertionError("the pages do not end")


@pytest.fixture
def divided(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many parts each page was read in."""
    counts: list[int] = []

    async def counted(*args: Any, **kwargs: Any) -> Reached:
        found = await parts.list_parts(*args, **kwargs)
        counts.append(len(found.parts))
        return found

    monkeypatch.setattr(read, "list_parts", counted)
    return counts


def _as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parts, "_newest_first", lambda _: False)


@pytest.mark.parametrize("caller", CALLERS, ids=lambda caller: caller.name)
async def test_the_parts_together_are_the_list(
    tenant_id: UUID, caller: Caller, divided: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _engine(tenant_id, caller) as engine:
        in_parts = {
            (number, limit): await _walk(engine, node, limit)
            for number, node in enumerate(FILTERS)
            for limit in (17, 200)
        }
        assert any(divided) is (caller.name not in UNDIVIDED)
        _as_one(monkeypatch)
        for (number, limit), found in in_parts.items():
            assert found == await _walk(engine, FILTERS[number], limit), FILTERS[number]
    assert in_parts[0, 200], "a caller who sees nothing shows nothing"


async def test_random_filters_give_the_same_list_in_parts(
    tenant_id: UUID, divided: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """For every caller: own documents, shares, User Permissions, record rules."""
    chance = random.Random(601)
    for caller in CALLERS:
        async with _engine(tenant_id, caller) as engine:
            for _ in range(5):
                node, limit = _random_filter(chance), chance.choice((9, 50))
                found = await _walk(engine, node, limit)
                with monkeypatch.context() as patched:
                    _as_one(patched)
                    assert found == await _walk(engine, node, limit), (caller.name, node)
    assert sum(count > 0 for count in divided) > 50


def _random_filter(chance: random.Random, depth: int = 0) -> dict[str, Any]:
    if depth < 2 and chance.random() < 0.4:
        children = [_random_filter(chance, depth + 1) for _ in range(chance.randint(1, 3))]
        return {chance.choice(("and", "or")): children}
    name, values = chance.choice(
        (
            ("status", ["Lead", "Active", "Inactive", "Old", "Nothing"]),
            ("owner_id", [*map(str, OWNERS), str(ME).upper()]),
        )
    )
    op = chance.choice(("=", "!=", "in", "in", "not_in", "is_null"))
    if op == "is_null":
        return _where(name, op, chance.random() < 0.5)
    several = chance.choices(values, k=chance.randint(1, 4))
    return _where(name, op, several if op in ("in", "not_in") else several[0])


async def test_whoever_reaches_nothing_gets_a_condition_that_says_so(tenant_id: UUID) -> None:
    """``None`` would mean that nothing is hidden from them."""
    async with _engine(tenant_id, Caller("nothing", grant=None)) as engine:
        bundle, _ = await _read_spec(engine.tx, tenant_id, WIDGET)
        grants = await _bundle_for(engine, WIDGET)
        clause = await _record_clause(engine, grants, bundle.spec, WIDGET, "read", offset=1)
        assert clause == ("FALSE", [])
        for order_by in (None, "name"):
            sort = await _resolve_sort(engine, bundle=bundle, grants=grants, order_by=order_by)
            reached = await parts.list_parts(
                engine,
                bundle=bundle,
                grants=grants,
                sort=sort,
                filter_node=_where("status", "in", ["Lead", "Old"]),
                limit=20,
                params=[tenant_id],
            )
            assert reached.where == "FALSE"


def _named(name: str) -> Caller:
    return next(caller for caller in CALLERS if caller.name == name)


async def test_the_levels_of_the_fields_hold_in_every_part(
    admin: asyncpg.Connection, tenant_id: UUID
) -> None:
    caller = _named("own without fields, shares")
    shares = await admin.fetch(
        "select document_id from core.doc_share where shared_with_user_id = $1", caller.user_id
    )
    async with _engine(tenant_id, caller) as engine:
        items = await _walk(engine, None, 20)
    with_fields = {item["id"] for item in items if "status" in item}
    assert with_fields == {item["id"] for item in items} & {str(row[0]) for row in shares}
    without = [item for item in items if "status" not in item]
    assert without
    assert {item["owner_id"] for item in without} == {str(caller.user_id)}


async def test_changes_between_two_pages_neither_hide_nor_repeat_the_others(
    admin: asyncpg.Connection, tenant_id: UUID, divided: list[int]
) -> None:
    caller, node = _named("own, shares"), _where("status", "in", ["Active", "Lead", "Inactive"])
    async with _engine(tenant_id, caller) as engine:
        before = [item["id"] for item in await _walk(engine, node, 200)]
        first = await _page(engine, node, 7)
    chance = random.Random(1)
    changed = {
        "new owner": chance.sample(before, 4),
        "new status": chance.sample(before, 4),
        "deleted": chance.sample(before, 4),
    }
    for what, change in (
        ("new owner", f"owner_id = '{OWNERS[0]}', modified_at = now()"),
        ("new status", "status = 'Old', modified_at = now()"),
        ("deleted", "deleted_at = now()"),
    ):
        await admin.execute(
            f"update t99.widget set {change} where id = any($1::uuid[])",  # noqa: S608 fixed text
            changed[what],
        )
    async with _engine(tenant_id, caller) as engine:
        rest = await _walk(engine, node, 7, first["next_cursor"])
    seen = [item["id"] for item in (*first["items"], *rest)]
    touched = {one for ids in changed.values() for one in ids}
    assert all(divided)
    assert len(seen) == len(set(seen))
    assert [one for one in seen if one not in touched] == [
        one for one in before if one not in touched
    ]


OF_ME_OR_LEAD = {"or": [_where("owner_id", "=", str(ME)), _where("status", "=", "Lead")]}
#: A caller, a filter, other arguments, and the number of parts.
DIVISIONS: tuple[tuple[str, dict[str, Any] | None, dict[str, Any], int], ...] = (
    ("all", None, {}, 0),
    ("all, shares", None, {}, 0),
    ("own", None, {}, 0),
    ("own, shares", None, {}, 2),
    # With a second condition no status is a part: none of its documents may fit.
    ("own, shares", _where("status", "in", ["Lead", "Old", "Lead"]), {}, 2),
    ("own, shares", _where("status", "!=", "Old"), {}, 2),
    ("own or a status, shares", None, {}, 0),
    ("own or a status, shares", _where("status", "in", ["Lead", "Old"]), {}, 0),
    ("own", _where("status", "in", ["Lead", "Old"]), {}, 0),
    ("own", _where("status", "!=", "Lead"), {}, 0),
    ("two statuses", None, {}, 2),
    ("two statuses", _where("status", "!=", "Lead"), {}, 0),
    ("two statuses, shares", None, {}, 3),
    ("two statuses, shares", _where("owner_id", "=", str(ME)), {}, 2),
    ("all but, shares", None, {}, 2),
    ("only shares", _where("status", "in", ["Lead", "Old"]), {}, 0),
    ("all", _where("status", "in", ["Lead", "Old"]), {}, 2),
    ("all", {"and": [_where("status", "in", ["Lead", "Old"])]}, {}, 2),
    ("all", {"and": [_where("status", "!=", "Lead"), _where("phone", "=", "1")]}, {}, 0),
    ("all", {"and": [_where("status", "in", ["Lead", "Old"]), OF_ME_OR_LEAD]}, {}, 0),
    ("all", _where("status", "=", "Lead"), {}, 0),
    ("all", _where("status", "!=", "Lead"), {}, 1),
    # An owner can be anybody: a part for each could be thousands.
    ("all", _where("owner_id", "!=", str(ME)), {}, 0),
    # Without an index for the order there is nothing to gain.
    ("all", _where("phone", "in", ["1", "2"]), {}, 0),
    ("all", _where("status", "in", ["Lead", "Old"]), {"order_by": "name"}, 0),
    ("all", _where("status", "in", ["Lead", "Old"]), {"order_by": "modified_at"}, 0),
    ("all", _where("status", "in", [*map(str, range(20))]), {}, 20),
    ("all", _where("status", "in", [*map(str, range(21))]), {}, 0),
)


async def test_what_a_list_is_divided_by(tenant_id: UUID, divided: list[int]) -> None:
    for caller, node, more, _ in DIVISIONS:
        async with _engine(tenant_id, _named(caller)) as engine:
            await _page(engine, node, 5, **more)
    expected = [count for *_, count in DIVISIONS]
    assert divided == expected


@pytest.mark.parametrize(
    ("caller", "node", "times"),
    [
        ("all", _where("status", "in", ["Lead", "Old"]), 1),
        ("all", _where("status", "!=", "Lead"), 1),
        # The rule stays beside its parts.
        ("two statuses", None, 2),
        # Nor do parts that say something else replace the filter.
        ("own, shares", _where("status", "!=", "Lead"), 1),
        ("own", _where("status", "in", ["Lead", "Old"]), 1),
    ],
)
async def test_parts_made_from_the_filter_replace_it(
    tenant_id: UUID, caller: str, node: dict[str, Any] | None, times: int
) -> None:
    """Beside it Postgres would expect far too few rows, and may read the whole table."""
    async with (
        _engine(tenant_id, _named(caller)) as engine,
        logged_queries(engine.tx.connection) as queries,
    ):
        await _page(engine, node, 5)
    [query] = [one for one in queries if " LIMIT $" in one.sql]
    assert str(query.args).count("Lead") == times


@pytest.mark.parametrize(
    ("caller", "node", "indexes"),
    [
        ("own, shares", None, ["owner_id", "id"]),
        ("all", _where("status", "!=", "Lead"), ["status"]),
        ("all", _where("status", "in", ["Lead", "Old"]), ["status", "status"]),
    ],
)
async def test_each_part_reads_its_own_index(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    caller: str,
    node: dict[str, Any] | None,
    indexes: list[str],
) -> None:
    # With so few documents Postgres would read them all from the newest on.
    await admin.execute("drop index t99.ix_widget_tenant_id_modified")
    async with _engine(tenant_id, _named(caller)) as engine:
        async with logged_queries(engine.tx.connection) as queries:
            await _page(engine, node, 5)
        [query] = [one for one in queries if " LIMIT $" in one.sql]
        plan = await index_plan(engine.tx.connection.unscoped, query)
    read_from = [step["Index Name"] for step in plan if step["Node Type"] == "Index Scan"]
    assert len(read_from) == len(indexes)
    for name, column in zip(read_from, indexes, strict=True):
        assert column in name


async def test_a_list_of_all_but_some_is_not_compiled(tenant_id: UUID) -> None:
    """Postgres expects so many values that it would, for longer than the list takes."""
    async with _engine(tenant_id, _named("all")) as engine:
        await engine.tx.connection.execute("set local jit = on")
        await _page(engine, _where("status", "!=", "Lead"), 5)
        assert await engine.tx.connection.fetchval("select current_setting('jit')") == "off"


async def test_rows_of_a_child_type_are_never_divided(tenant_id: UUID) -> None:
    """Their parent decides who sees them; grants and shares of their own type would not."""
    async with _engine(tenant_id, _named("own, shares")) as engine:
        bundle, _ = await _read_spec(engine.tx, tenant_id, WIDGET)
        grants = await _bundle_for(engine, WIDGET)
        sort = await _resolve_sort(engine, bundle=bundle, grants=grants, order_by=None)

        async def divide(spec: Any) -> int:
            found = await parts.list_parts(
                engine,
                bundle=replace(bundle, spec=spec),
                grants=grants,
                sort=sort,
                filter_node=None,
                limit=20,
                params=[tenant_id],
            )
            return len(found.parts)

        child = copy(bundle.spec)
        child.is_child = True
        assert (await divide(bundle.spec), await divide(child)) == (2, 0)


async def test_a_list_for_an_export_is_read_as_one(tenant_id: UUID, divided: list[int]) -> None:
    async with _engine(tenant_id, _named("own, shares")) as engine:
        await _page(engine, None, 1000, max_limit=1000)
    assert divided == [0]


async def test_the_indexes_are_asked_for_once_in_a_while(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    divided: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An answer that has become wrong changes how the list is read, not what is in it."""
    caller, node = _named("own, shares"), None
    async with _engine(tenant_id, caller) as engine:

        async def questions() -> int:
            async with logged_queries(engine.tx.connection) as queries:
                pages.append(await _page(engine, node, 200))
            return sum("pg_index" in one.sql for one in queries)

        pages: list[dict[str, Any]] = []
        assert [await questions() for _ in range(3)] == [1, 0, 0]
    await admin.execute(
        "drop index t99.widget_tenant_id_owner_id_modified_at_id_idx,"
        " t99.widget_tenant_id_status_modified_at_id_idx"
    )
    async with _engine(tenant_id, caller) as engine:
        assert await questions() == 0
        monkeypatch.setattr(parts, "time", _InAWhile)
        assert await questions() == 1
    assert divided == [2, 2, 2, 2, 0]
    assert all(page == pages[0] for page in pages)


class _InAWhile:
    """The clock of :mod:`time` when the answer is too old."""

    @staticmethod
    def monotonic() -> float:
        return time.monotonic() + parts.INDEX_ANSWER_SECONDS
