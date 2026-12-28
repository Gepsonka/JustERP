"""Who waits for whom when many prints are asked for (issues #541 and #513).

A worker consumes the real ``long`` queue here. A print waits until the test
lets it go on, so everything is told by the order of events and not by time.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.child_process import ChildCaller
from erp_core.data import Component, TenantConnection, acting_as
from erp_core.db import get_pool
from erp_core.jobs import JobRegistry, discover_jobs
from erp_printing import jobs, prints
from erp_printing.batches import MAX_BATCH_DOCUMENTS, most_rows_in_time
from erp_printing.prints import end_waiting
from erp_worker.runner import consume_in_places, run_job_handler
from printing_helpers import (
    ADMIN_DSN,
    API,
    CUSTOMER,
    Shop,
    attempt,
    close_shop,
    open_shop,
    waits_for_a_lock,
)

pytestmark = pytest.mark.db

#: Only a hang takes this long, also on a busy machine.
PATIENCE = 90


@asynccontextmanager
async def _worker(*, places: int = 3) -> AsyncIterator[None]:
    registry, stop, pool = JobRegistry(), asyncio.Event(), await get_pool()
    for spec, fn in discover_jobs(jobs):
        registry.register(spec, fn)
    with acting_as(Component.WORKER):
        consumer = asyncio.create_task(
            consume_in_places(
                pool, pool, queue="long", jobs=registry, number=places, stop_event=stop
            )
        )
    try:
        yield
        assert not consumer.done()
    finally:
        stop.set()
        async with asyncio.timeout(PATIENCE):
            await consumer


@pytest_asyncio.fixture
async def other_shop(shop: Shop) -> AsyncIterator[Shop]:
    db = await asyncpg.connect(ADMIN_DSN)
    opened = await open_shop(db)
    try:
        yield opened
    finally:
        await close_shop(opened)
        await db.close()


@pytest.fixture(autouse=True)
async def _nothing_left_on_the_queue(shop: Shop) -> None:
    """Other suites ask for prints that nobody makes."""
    await shop.db.execute("DELETE FROM queue.q_long")


class _Typesetter:
    """The real one, which starts with some kinds of work only when told to."""

    def __init__(self) -> None:
        self.go = asyncio.Event()
        self.holds: Callable[[ChildCaller], bool] = lambda _caller: False
        self.held = asyncio.Event()
        self._really = jobs.render_pdfs

    async def __call__(self, *args: Any, caller: ChildCaller, **more: Any) -> list[bytes]:
        if self.holds(caller):
            self.held.set()
            await self.go.wait()
        return await self._really(*args, caller=caller, **more)


@pytest.fixture
def typesetter(monkeypatch: pytest.MonkeyPatch) -> _Typesetter:
    replaced = _Typesetter()
    monkeypatch.setattr(jobs, "render_pdfs", replaced)
    return replaced


def _is_batch(caller: ChildCaller) -> bool:
    return caller.kind == prints.BATCH_JOB


async def _ended(shop: Shop, job_id: str) -> str:
    """Wait for the end of a single print; how it ended."""
    async with asyncio.timeout(PATIENCE):
        while True:
            status = (await shop.job(shop.admin, job_id))["status"]
            if status in ("done", "failed"):
                return str(status)
            await asyncio.sleep(0.05)


async def _batch_ended(shop: Shop, batch_id: str) -> str:
    async with asyncio.timeout(PATIENCE):
        while True:
            status = (await shop.batch(shop.admin, batch_id))["status"]
            if status in ("done", "failed"):
                return str(status)
            await asyncio.sleep(0.05)


async def _in_order(shops: list[Shop]) -> list[UUID]:
    """Whose single prints were finished, the first first."""
    rows = await shops[0].db.fetch(
        "SELECT tenant_id FROM printing.print_job WHERE tenant_id = ANY($1::uuid[])"
        " AND status = 'done' ORDER BY finished_at",
        [shop.tenant_id for shop in shops],
    )
    return [row["tenant_id"] for row in rows]


async def test_a_print_and_a_preview_do_not_wait_for_a_colleagues_batch(
    shop: Shop, typesetter: _Typesetter
) -> None:
    made = await shop.format()
    documents = [(await shop.customer(f"Customer {number}"))["id"] for number in range(3)]
    typesetter.holds = _is_batch
    async with _worker():
        batch = await shop.render_batch(shop.admin, documents)
        async with asyncio.timeout(PATIENCE):
            await typesetter.held.wait()
        job = await shop.print(shop.admin, made["id"], documents[0])
        assert await _ended(shop, job["job_id"]) == "done"
        body = {"entity": CUSTOMER, "document_id": documents[1]}
        await shop.call(
            shop.seller, "POST", f"{API}/formats/{made['id']}/preview", status=200, json=body
        )
        assert (await shop.batch(shop.admin, batch["batch_id"]))["status"] not in ("done", "failed")
        typesetter.go.set()
        assert await _batch_ended(shop, batch["batch_id"]) == "done"


async def test_a_company_does_not_wait_for_all_prints_of_another(
    shop: Shop, other_shop: Shop, typesetter: _Typesetter
) -> None:
    """One place, and the first company asked for everything before the second came."""
    made, theirs = await shop.format(), await other_shop.format()
    async with _worker(places=1):
        typesetter.holds = lambda _caller: True
        many = []
        for number in range(4):
            customer = await shop.customer(f"Customer {number}")
            many.append((await shop.print(shop.admin, made["id"], customer["id"]))["job_id"])
        async with asyncio.timeout(PATIENCE):
            await typesetter.held.wait()
        customer = await other_shop.customer()
        job = await other_shop.print(other_shop.admin, theirs["id"], customer["id"])
        typesetter.go.set()
        assert await _ended(other_shop, job["job_id"]) == "done"
        for job_id in many:
            assert await _ended(shop, job_id) == "done"
    assert (await _in_order([shop, other_shop])).index(other_shop.tenant_id) == 1


async def test_my_files_shows_what_waits_on_the_queue(shop: Shop, typesetter: _Typesetter) -> None:
    """The print in the making and the one behind it, until each is ready."""
    made = await shop.format()

    async def states() -> dict[str, str]:
        answer = await shop.call(shop.admin, "GET", "/api/v1/my-files", status=200)
        return {file["id"]: file["state"] for file in answer["items"]}

    typesetter.holds = lambda _caller: True
    async with _worker():
        ids = []
        for name in ("First", "Second"):
            customer = await shop.customer(name)
            ids.append((await shop.print(shop.admin, made["id"], customer["id"]))["job_id"])
        async with asyncio.timeout(PATIENCE):
            await typesetter.held.wait()
        batch = await shop.render_batch(shop.admin, [customer["id"]])
        ids.append(batch["batch_id"])
        assert await states() == dict.fromkeys(ids, "waiting")
        typesetter.go.set()
        for job_id in ids[:2]:
            assert await _ended(shop, job_id) == "done"
        assert await _batch_ended(shop, ids[2]) == "done"
        assert await states() == dict.fromkeys(ids, "ready")


@asynccontextmanager
async def _anonymization_that_fails(shop: Shop) -> AsyncIterator[None]:
    run = shop.db.transaction()
    await run.start()
    try:
        await end_waiting(TenantConnection(shop.db, shop.tenant_id), tenant_id=shop.tenant_id)
        yield
    finally:
        await run.rollback()


async def test_prints_held_by_an_anonymization_hold_up_nobody_else(
    shop: Shop, other_shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one place, and a wait that would never end if a held print waited."""
    monkeypatch.setattr(prints, "_LOCK_WAIT", "1h")
    monkeypatch.setattr(jobs, "_LATEST_SECONDS", 2.0)
    made, theirs = await shop.format(), await other_shop.format()
    held = []
    for number in range(20):
        customer = await shop.customer(f"Customer {number}")
        held.append((await shop.print(shop.admin, made["id"], customer["id"]))["job_id"])
    customer = await other_shop.customer()
    job = await other_shop.print(other_shop.admin, theirs["id"], customer["id"])
    async with _anonymization_that_fails(shop):
        async with _worker(places=1):
            assert await _ended(other_shop, job["job_id"]) == "done"
        watcher = await asyncpg.connect(ADMIN_DSN)
        try:
            states = await watcher.fetch(
                "SELECT DISTINCT status FROM printing.print_job WHERE tenant_id = $1",
                shop.tenant_id,
            )
        finally:
            await watcher.close()
        assert [row["status"] for row in states] == ["queued"]
    # The run came to nothing: every print is made, none was given up.
    async with _worker():
        for job_id in held:
            assert await _ended(shop, job_id) == "done"


async def test_a_claim_waits_for_everything_but_the_print_itself(shop: Shop) -> None:
    """The audit trail can be busy for a moment, which is no anonymization."""
    made, customer = await shop.format(), await shop.customer()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    async with asyncio.timeout(PATIENCE):
        async with shop.db.transaction():
            await shop.db.execute("LOCK TABLE audit.change_log IN SHARE MODE")
            printing = asyncio.create_task(attempt(shop.tenant_id, job["job_id"]))
            assert await waits_for_a_lock(printing)
            # Longer than anybody would wait for a print's row.
            await asyncio.sleep(0.2)
        assert await printing == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"


@pytest.mark.parametrize(
    ("minutes", "pause"), [(0, (2, 3)), (1, (15, 20)), (20, (60, 60))], ids=["new", "1 min", "old"]
)
async def test_a_held_print_looks_again_less_and_less_often(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, minutes: int, pause: tuple[float, float]
) -> None:
    monkeypatch.setattr(prints, "_LOCK_WAIT", "1h")
    made, customer = await shop.format(), await shop.customer()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    await shop.db.execute(
        "UPDATE printing.print_job SET created_at = now() - make_interval(mins => $2)"
        " WHERE tenant_id = $1",
        shop.tenant_id,
        minutes,
    )
    spec = jobs.render_pdf.__job_spec__  # type: ignore[attr-defined]
    async with _anonymization_that_fails(shop), asyncio.timeout(PATIENCE):
        outcome = await run_job_handler(
            await get_pool(),
            handler_name=spec.name,
            fn=jobs.render_pdf,
            tenant_id=shop.tenant_id,
            event_id=None,
            payload={"args": [job["job_id"]]},
            attempts_made=0,
            policy=spec.retry_policy,
            timeout_seconds=spec.timeout_seconds,
        )
    assert outcome.disposition == "later"
    least, most = pause
    # A new one may have waited a few seconds until here on a busy machine.
    assert least <= outcome.delay_seconds <= (most if minutes else 60)


async def test_a_print_is_queued_with_its_row_or_not_at_all(shop: Shop) -> None:
    made, customer = await shop.format(), await shop.customer()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    batch = await shop.render_batch(shop.admin, [customer["id"]])
    listed = await shop.render_list(shop.admin)
    # The same print again waits already: no second message.
    await shop.print(shop.admin, made["id"], customer["id"])
    rows = await shop.db.fetch(
        "SELECT message->>'handler' AS handler, message->'payload'->'args'->>0 AS id"
        " FROM queue.q_long WHERE message->>'tenant_id' = $1 ORDER BY msg_id",
        str(shop.tenant_id),
    )
    assert [(row["handler"], row["id"]) for row in rows] == [
        ("printing.render_pdf", job["job_id"]),
        ("printing.render_batch", batch["batch_id"]),
        ("printing.render_batch", listed["batch_id"]),
    ]


def test_the_most_rows_leave_time_to_spare() -> None:
    """45 long documents are fine; no batch comes near the 800 s of an attempt."""
    assert most_rows_in_time(45) >= 45 * 1_000
    assert most_rows_in_time(80) < 80 * 1_000
    assert 29_000 < most_rows_in_time(MAX_BATCH_DOCUMENTS) < most_rows_in_time(1) < 50_000
