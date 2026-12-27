"""Stored answers name their records, and lose their content when one is erased (issue #550).

What an anonymization does with them is tested in the compliance module.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from account_world import ORDER, AccountWorld, account_world
from erp_api import idempotency
from erp_api.idempotency import StoredReplay, claim_idempotency_key, complete_idempotency_key
from erp_api.resource.replays import records_in
from erp_core import data
from erp_core.data import insert
from erp_core.kernel.erasures import ANY_RECORD, record_name
from erp_core.kernel.record_copies import forget_copies
from erp_core.tables import TENANT
from pilot_fixture import ADMIN_DSN, api_request, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

RESOURCE = "/api/v1/resource"
SUBJECT = uuid.uuid4()
NAME = record_name(ORDER, SUBJECT)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


class Request:
    """A request with a key in a transaction of its own, step by step."""

    def __init__(self, world: AccountWorld, connection: asyncpg.Connection) -> None:
        self.connection = connection
        self.who: dict[str, Any] = {
            "tenant_id": world.tenant_id,
            "user_id": UUID(str(world.user_id())),
            "key": uuid.uuid4().hex,
        }

    async def claim(self) -> StoredReplay | None:
        return await claim_idempotency_key(self.connection, **self.who, fingerprint="f")

    async def complete(self) -> None:
        await complete_idempotency_key(
            self.connection, **self.who, status_code=201, body={"id": "x"}, records=[NAME]
        )


@pytest_asyncio.fixture(loop_scope="module")
async def connections() -> AsyncIterator[tuple[asyncpg.Connection, asyncpg.Connection]]:
    both = (await asyncpg.connect(ADMIN_DSN), await asyncpg.connect(ADMIN_DSN))
    yield both
    for connection in both:
        await connection.close()


async def erase(world: AccountWorld, connection: asyncpg.Connection) -> int:
    return await forget_copies(connection, tenant_id=world.tenant_id, records={ORDER: [SUBJECT]})


async def test_an_anonymization_waits_for_an_answer_that_is_being_stored(
    world: AccountWorld, connections: tuple[asyncpg.Connection, asyncpg.Connection]
) -> None:
    storing, erasing = connections
    request = Request(world, storing)
    async with storing.transaction():
        await request.claim()
        await request.complete()
        run = asyncio.create_task(erase(world, erasing))
        async with asyncio.timeout(20):
            # Polled: a backend that queues on a lock raises no event to await.
            while not await world.admin.fetchval(  # noqa: ASYNC110
                "SELECT cardinality(pg_blocking_pids($1))", erasing.get_server_pid()
            ):
                await asyncio.sleep(0.02)
    assert await run == 1
    assert await request.claim() == StoredReplay(201, None, records=(NAME,), kept=False)


async def test_an_anonymization_in_between_leaves_only_that_the_request_went_through(
    world: AccountWorld, connections: tuple[asyncpg.Connection, asyncpg.Connection]
) -> None:
    storing, erasing = connections
    request = Request(world, storing)
    async with storing.transaction():
        await request.claim()
        assert await erase(world, erasing) == 0
        await request.complete()
    replay = await request.claim()
    assert replay is not None
    assert (replay.status_code, replay.kept, replay.records) == (201, False, (NAME,))

    later = Request(world, storing)
    async with storing.transaction():
        await later.claim()
        await later.complete()
    assert await later.claim() == StoredReplay(201, {"id": "x"}, records=(NAME,))


async def test_a_request_does_not_wait_for_an_anonymization_to_store_its_answer(
    world: AccountWorld, connections: tuple[asyncpg.Connection, asyncpg.Connection]
) -> None:
    storing, erasing = connections
    request = Request(world, storing)
    async with erasing.transaction():
        await erase(world, erasing)
        async with asyncio.timeout(10), storing.transaction():
            await request.claim()
            await request.complete()
    replay = await request.claim()
    assert replay is not None
    assert not replay.kept


async def test_other_work_on_the_tenant_costs_no_answer_and_waits_for_no_run(
    world: AccountWorld, connections: tuple[asyncpg.Connection, asyncpg.Connection]
) -> None:
    """Tree changes, fiscal years and the settings lock the row of the tenant."""
    storing, erasing = connections
    request = Request(world, storing)
    lock_tenant = "SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE NOWAIT"
    async with erasing.transaction():
        await erasing.execute(lock_tenant, world.tenant_id)
        async with asyncio.timeout(10), storing.transaction():
            await request.claim()
            await request.complete()
    replay = await request.claim()
    assert replay is not None
    assert replay.kept
    async with erasing.transaction():
        await erase(world, erasing)
        async with storing.transaction():
            await storing.execute(lock_tenant, world.tenant_id)


async def test_the_first_anonymization_of_a_tenant_without_a_count_is_noticed(
    world: AccountWorld, connections: tuple[asyncpg.Connection, asyncpg.Connection]
) -> None:
    """A tenant made with plain SQL: the request waits, and keeps nothing."""
    storing, erasing = connections
    await world.admin.execute(
        "DELETE FROM core.tenant_erasures WHERE tenant_id = $1", world.tenant_id
    )
    request = Request(world, storing)

    async def store() -> None:
        async with storing.transaction():
            await request.claim()
            await request.complete()

    async with erasing.transaction():
        await erase(world, erasing)
        stored = asyncio.create_task(store())
        async with asyncio.timeout(20):
            while not await world.admin.fetchval(  # noqa: ASYNC110
                "SELECT cardinality(pg_blocking_pids($1))", storing.get_server_pid()
            ):
                await asyncio.sleep(0.02)
    await stored
    replay = await request.claim()
    assert replay is not None
    assert not replay.kept


async def test_a_new_tenant_starts_with_its_count(world: AccountWorld) -> None:
    transaction = world.admin.transaction()
    await transaction.start()
    try:
        made = await insert(world.admin, TENANT, {"name": "New", "slug": f"new-{uuid.uuid4().hex}"})
        assert (
            await world.admin.fetchval(
                "SELECT erasures FROM core.tenant_erasures WHERE tenant_id = $1", made["id"]
            )
            == 0
        )
    finally:
        await transaction.rollback()


async def test_a_key_that_expires_while_it_is_claimed_is_claimed_again(
    world: AccountWorld,
    connections: tuple[asyncpg.Connection, asyncpg.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker deletes the row after the claim met it and before it is read."""
    storing, cleaning = connections
    request = Request(world, storing)
    await request.claim()
    real = data.upsert

    async def deleted_meanwhile(*args: Any, **kwargs: Any) -> Any:
        inserted = await real(*args, **kwargs)
        if inserted is None:
            await cleaning.execute(
                "DELETE FROM core.idempotency_key WHERE key = $1", request.who["key"]
            )
        return inserted

    monkeypatch.setattr(idempotency, "upsert", deleted_meanwhile)
    assert await request.claim() is None
    assert await storing.fetchval(
        "SELECT count(*) FROM core.idempotency_key WHERE key = $1", request.who["key"]
    )


@pytest.mark.parametrize("change", ["edited", "deleted"])
async def test_a_comment_that_was_taken_back_is_not_answered(
    world: AccountWorld, change: str
) -> None:
    app = world.person()
    order = await create(app, ORDER, world.order_values())
    path = f"{RESOURCE}/{ORDER}/{order['id']}/comments"
    sent = {"json": {"body": "Rude words"}, "headers": {"Idempotency-Key": uuid.uuid4().hex}}
    other = {"json": {"body": "Another"}, "headers": {"Idempotency-Key": uuid.uuid4().hex}}
    comment = (await api_request(app, "POST", path, **sent)).json()
    kept = (await api_request(app, "POST", path, **other)).json()

    if change == "edited":
        changed = await api_request(
            app, "PATCH", f"{path}/{comment['id']}", json={"body": "Kind words"}
        )
        assert changed.status_code == 200, changed.text
    else:
        assert (await api_request(app, "DELETE", f"{path}/{comment['id']}")).status_code == 204

    again = await api_request(app, "POST", path, **sent)
    assert again.status_code == 410, again.text
    assert again.json()["details"] == {"records": [{"entity": ORDER, "id": order["id"]}]}
    assert "words" not in again.text
    row = await world.admin.fetchrow(
        "SELECT response_body, fingerprint FROM core.idempotency_key WHERE key = $1",
        sent["headers"]["Idempotency-Key"],
    )
    assert tuple(row) == (None, None)
    assert (await api_request(app, "POST", path, **other)).json() == kept
    listed = (await api_request(app, "GET", path)).json()["items"]
    assert len(listed) == (2 if change == "edited" else 1)


async def test_every_answer_names_its_records(world: AccountWorld) -> None:
    """In the order of the answer: a client opens the first one."""
    app = world.person()
    good = world.order_values()

    async def names(path: str, body: Any, method: str = "POST") -> tuple[list[str], Any]:
        key = uuid.uuid4().hex
        answer = await api_request(
            app, method, f"{RESOURCE}/{ORDER}{path}", json=body, headers={"Idempotency-Key": key}
        )
        assert answer.status_code in {200, 201, 207}, answer.text
        stored = await world.admin.fetchval(
            "SELECT records FROM core.idempotency_key WHERE key = $1", key
        )
        return list(stored), answer.json()

    named, order = await names("", good)
    own = record_name(ORDER, order["id"])
    assert named == [own]
    named, comment = await names(f"/{order['id']}/comments", {"body": "Hello"})
    assert named == [own, record_name("core.Comment", comment["id"])]
    change = {"version": order["version"], "notes": "Call first"}
    named, order = await names(f"/{order['id']}", change, "PATCH")
    assert named == [own]
    named, _ = await names(f"/{order['id']}/actions/submit", {"version": order["version"]})
    assert named == [own]
    named, bulk = await names("/bulk", {"mode": "create", "items": [good, good]})
    assert named == [record_name(ORDER, item["id"]) for item in bulk["items"]]
    # The message about the second item may quote any record.
    items = {"mode": "create", "items": [good, {"notes": "no customer"}]}
    named, partly = await names("/bulk?atomic=false", items)
    assert named == [record_name(ORDER, partly["items"][0]["id"]), ANY_RECORD]


async def test_an_answer_with_several_records_names_them_all() -> None:
    body = {"invoice": {"id": "1", "order": {"id": "3"}}, "order": {"id": "2"}, "contact": None}
    types = {"invoice": "a.Invoice", "order": "a.Order", "contact": "a.Contact"}
    assert records_in(types, body) == ["a.Invoice:1", "a.Order:2"]  # what was made is first
