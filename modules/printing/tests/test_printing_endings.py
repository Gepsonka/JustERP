"""Every print ends, and nothing it printed stays behind (issue #461)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.child_process import (
    ChildBusyError,
    ChildCrashedError,
    ChildError,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    live_children,
)
from erp_core.data import TenantConnection
from erp_core.storage import get_s3_client, s3_settings_from_env
from erp_printing import api, jobs, prints
from erp_printing.files import batch_zip_key, pdf_key, store_file
from erp_printing.prints import (
    BATCH_WAIT_MINUTES,
    WAIT_MINUTES,
    end_waiting,
    hold_off_anonymization,
)
from erp_printing.rendering import PdfLayoutError
from erp_printing.sandbox import TemplateStoppedError
from printing_helpers import (
    ADMIN_DSN,
    API,
    CUSTOMER,
    DEAD_STORAGE,
    Shop,
    attempt,
    close_shop,
    misbehave,
    open_shop,
    waits_for_a_lock,
    work,
)

pytestmark = pytest.mark.db

SECRET = "Kovacs-Secret-4711"
EVERYWHERE = (
    "audit.change_log",
    "printing.print_input",
    "printing.print_job",
    "printing.print_batch",
    "printing.print_log",
    "events.outbox",
)


async def _forget_the_past(shop: Shop) -> None:
    """What the customer's own history says is not the print's doing."""
    await shop.db.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", shop.tenant_id)
    await shop.db.execute("DELETE FROM events.outbox WHERE tenant_id = $1", shop.tenant_id)


async def _queued(
    shop: Shop, name: str = "Acme Corp", **customer: Any
) -> tuple[dict[str, Any], str, str]:
    """A queued print: the job, its format and its customer."""
    document = await shop.customer(name, **customer)
    made = await shop.format()
    job = await shop.print(shop.admin, made["id"], document["id"])
    return job, made["id"], document["id"]


async def _age(shop: Shop, *, minutes: int) -> None:
    """Everything the tenant prints was asked for ``minutes`` ago."""
    for table in ("print_job", "print_batch", "print_input"):
        await shop.db.execute(
            f"UPDATE printing.{table} SET created_at = now() - make_interval(mins => $2)"  # noqa: S608
            " WHERE tenant_id = $1",
            shop.tenant_id,
            minutes,
        )


async def _clean_up(shop: Shop) -> None:
    """The scheduled clean-up of one tenant."""
    async with shop.db.transaction():
        connection = TenantConnection(shop.db, shop.tenant_id)
        ctx = SimpleNamespace(connection=connection, tenant_id=shop.tenant_id)
        await jobs.end_overdue_prints(ctx)
        await jobs.delete_leftovers(ctx)


# -- nothing stays behind --------------------------------------------------


async def test_a_print_leaves_no_values_in_the_audit_trail(shop: Shop) -> None:
    customer = await shop.customer(phone=SECRET)
    await _forget_the_past(shop)
    made = await shop.format()
    job = await shop.print(shop.admin, made["id"], customer["id"])
    assert SECRET not in await shop.everything_stored(["audit.change_log", "events.outbox"])
    await work(shop.tenant_id, job["job_id"])
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"
    assert SECRET not in await shop.everything_stored(EVERYWHERE)


async def test_a_batch_leaves_no_values_in_the_audit_trail(shop: Shop) -> None:
    customer = await shop.customer(phone=SECRET)
    await _forget_the_past(shop)
    await shop.format()
    batch = await shop.render_batch(shop.admin, [customer["id"]])
    listed = await shop.render_list(
        shop.admin,
        title=f"Customers with {SECRET}",
        filters=json.dumps({"field": "phone", "op": "=", "value": SECRET}),
    )
    assert SECRET not in await shop.everything_stored(["audit.change_log", "events.outbox"])
    for started in (batch, listed):
        await work(shop.tenant_id, started["batch_id"], batch=True)
        assert (await shop.batch(shop.admin, started["batch_id"]))["status"] == "done"
    assert SECRET not in await shop.everything_stored(EVERYWHERE)


async def test_a_failed_print_leaves_no_values_either(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    customer = await shop.customer(phone=SECRET)
    await _forget_the_past(shop)
    # The error of this template quotes the value.
    made = await shop.format(template="{{ {}[doc.phone].x }}{{ doc.phone|int(0) / 0 }}")
    job = await shop.print(shop.admin, made["id"], customer["id"])
    batch = await shop.render_batch(shop.admin, [customer["id"]])
    with caplog.at_level(logging.DEBUG):
        assert await work(shop.tenant_id, job["job_id"]) == 1
        assert await work(shop.tenant_id, batch["batch_id"], batch=True) == 1
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "template_error"
    assert (await shop.batch(shop.admin, batch["batch_id"]))["error"] == "template_error"
    assert SECRET not in await shop.everything_stored(EVERYWHERE)
    assert SECRET not in caplog.text


async def _anonymize(shop: Shop, customer_id: str) -> None:
    scope = {"kind": "document", "entity": CUSTOMER, "document_id": customer_id}
    run = await shop.call(
        shop.admin,
        "POST",
        "/api/v1/compliance/anonymizations/preview",
        status=201,
        json=scope,
    )
    await shop.call(
        shop.admin,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        status=200,
        json={"run_id": run["id"], "confirmation": run["confirmation"], "scope": scope},
    )


async def test_anonymization_reaches_what_was_printed(shop: Shop) -> None:
    job, format_id, customer_id = await _queued(shop, name="Kovacs Anna", phone=SECRET)
    # The customer's own event; no worker delivers it here.
    await shop.db.execute(
        "DELETE FROM events.outbox WHERE tenant_id = $1 AND document_id = $2::text::uuid"
        " AND entity_key = $3",
        shop.tenant_id,
        customer_id,
        CUSTOMER,
    )
    batch = await shop.render_batch(shop.admin, [customer_id])
    await work(shop.tenant_id, job["job_id"])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    await _anonymize(shop, customer_id)
    stored = await shop.everything_stored(("crm.customer", *EVERYWHERE))
    assert SECRET not in stored
    assert "Kovacs Anna" not in stored
    # A new print shows the person as they are now, not the file from before.
    again = await shop.print(shop.admin, format_id, customer_id)
    assert again["job_id"] != job["job_id"]


async def test_anonymization_ends_the_prints_that_wait(shop: Shop) -> None:
    """No file with the old values may appear afterwards."""
    job, format_id, customer_id = await _queued(shop, phone=SECRET)
    batch = await shop.render_batch(shop.admin, [customer_id])
    # A list can show the person without naming the document.
    listed = await shop.render_list(shop.admin)
    await _anonymize(shop, customer_id)
    assert await shop.waiting_input() == 0
    # At once, not only when a worker comes by; and the worker changes nothing.
    for _ in range(2):
        for ended in (
            await shop.job(shop.admin, job["job_id"]),
            await shop.batch(shop.admin, batch["batch_id"]),
            await shop.batch(shop.admin, listed["batch_id"]),
        ):
            assert (ended["status"], ended["error"]) == ("failed", "expired")
        await work(shop.tenant_id, job["job_id"])
        await work(shop.tenant_id, batch["batch_id"], batch=True)
        await work(shop.tenant_id, listed["batch_id"], batch=True)
    # Printing goes on.
    again = await shop.print(shop.admin, format_id, customer_id)
    await work(shop.tenant_id, again["job_id"])
    assert (await shop.job(shop.admin, again["job_id"]))["status"] == "done"


@pytest.mark.parametrize("mode", ["single", "combined", "zip", "list"])
async def test_anonymization_stops_a_print_the_worker_is_making(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    job, _format, customer_id = await _queued(shop, phone=SECRET)
    print_id = job["job_id"]
    if mode == "list":
        print_id = (await shop.render_list(shop.admin))["batch_id"]
    elif mode != "single":
        print_id = (await shop.render_batch(shop.admin, [customer_id], mode=mode))["batch_id"]
    make_pdfs = jobs.render_pdfs

    async def _meanwhile(*args: Any, **values: Any) -> list[bytes]:
        await _anonymize(shop, customer_id)
        return await make_pdfs(*args, **values)

    stored: list[str] = []
    monkeypatch.setattr(jobs, "render_pdfs", _meanwhile)
    monkeypatch.setattr(jobs, "store_file", lambda _s, key, *_a, **_k: stored.append(key))
    batch = mode != "single"
    assert await work(shop.tenant_id, print_id, batch=batch) == 1
    ended = await (shop.batch if batch else shop.job)(shop.admin, print_id)
    assert (ended["status"], ended["error"], stored) == ("failed", "expired", [])


async def test_a_stopped_print_ends_when_its_attempt_failed_too(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed attempt puts the job back; the next one finds nothing to show."""
    job, _format, customer_id = await _queued(shop, phone=SECRET)

    async def _meanwhile(*_args: Any, **_values: Any) -> list[bytes]:
        await _anonymize(shop, customer_id)
        raise ConnectionError

    monkeypatch.setattr(jobs, "render_pdfs", _meanwhile)
    assert await work(shop.tenant_id, job["job_id"]) == 2
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "expired"


async def _start_print(shop: Shop, kind: str, format_id: str, customer_id: str) -> str:
    """Ask for a print of one of the three kinds; its id."""
    if kind == "single":
        return str((await shop.print(shop.admin, format_id, customer_id))["job_id"])
    if kind == "list":
        return str((await shop.render_list(shop.admin))["batch_id"])
    return str((await shop.render_batch(shop.admin, [customer_id]))["batch_id"])


@pytest.mark.parametrize("kind", ["single", "batch", "list"])
async def test_a_print_asked_for_during_an_anonymization_shows_the_new_values(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(prints, "_LOCK_WAIT", "60s")  # the commit comes in time, on any machine
    customer = await shop.customer(phone=SECRET)
    made = await shop.format()
    async with shop.db.transaction():
        # What an anonymization does last, before it commits.
        await shop.db.execute(
            "UPDATE crm.customer SET phone = 'gone' WHERE tenant_id = $1", shop.tenant_id
        )
        await end_waiting(TenantConnection(shop.db, shop.tenant_id), tenant_id=shop.tenant_id)
        asked = asyncio.create_task(_start_print(shop, kind, made["id"], customer["id"]))
        assert await waits_for_a_lock(asked)
    await asked
    waiting = await shop.everything_stored(["printing.print_input"])
    assert "gone" in waiting
    assert SECRET not in waiting


@pytest.mark.parametrize("kind", ["single", "batch", "list"])
async def test_an_anonymization_ends_a_print_that_is_being_asked_for(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The request has read the old values, but has not committed yet."""
    customer = await shop.customer(phone=SECRET)
    made = await shop.format()
    read, go_on = asyncio.Event(), asyncio.Event()
    keep = api.keep_input

    async def _slow(*args: Any, **values: Any) -> None:
        read.set()
        await go_on.wait()
        await keep(*args, **values)

    monkeypatch.setattr(api, "keep_input", _slow)
    asked = asyncio.create_task(_start_print(shop, kind, made["id"], customer["id"]))
    await asyncio.wait_for(read.wait(), 10)
    anonymized = asyncio.create_task(_anonymize(shop, customer["id"]))
    try:
        assert await waits_for_a_lock(anonymized)
    finally:
        go_on.set()
        await asyncio.wait([asked, anonymized])
    print_id = await asked
    await anonymized
    assert await shop.waiting_input() == 0
    ended = await (shop.job if kind == "single" else shop.batch)(shop.admin, print_id)
    assert (ended["status"], ended["error"]) == ("failed", "expired")


@asynccontextmanager
async def _anonymizing(shop: Shop) -> AsyncIterator[None]:
    """A run that has ended the waiting prints and has not committed yet."""
    async with shop.db.transaction():
        await end_waiting(TenantConnection(shop.db, shop.tenant_id), tenant_id=shop.tenant_id)
        yield


@pytest.mark.parametrize("language", ["en", "hu"])
@pytest.mark.parametrize("kind", ["formats/{format}/render", "batches/render", "lists/render"])
async def test_a_print_does_not_wait_long_for_an_anonymization(
    shop: Shop, kind: str, language: str
) -> None:
    """It holds a database connection while it waits, and there are few of them."""
    customer, made = await shop.customer(), await shop.format()
    body = {
        "formats/{format}/render": {"entity": CUSTOMER, "document_id": customer["id"]},
        "batches/render": {"entity": CUSTOMER, "document_ids": [customer["id"]]},
        "lists/render": {"entity": CUSTOMER},
    }[kind]
    path = f"{API}/{kind.format(format=made['id'])}"
    async with _anonymizing(shop), asyncio.timeout(30):
        refused = await shop.call(
            shop.seller, "POST", path, status=409, json=body, headers={"accept-language": language}
        )
    assert {"en": "being anonymized", "hu": "anonimizálása"}[language] in refused["detail"]
    assert refused["details"]["reason"] == "anonymizing"
    # The run is over: the same request works.
    await shop.call(shop.seller, "POST", path, status=202, json=body)


async def test_the_limit_ends_with_the_statement(shop: Shop) -> None:
    async with shop.db.transaction():
        await shop.db.execute("SET LOCAL lock_timeout = '7s'")
        await hold_off_anonymization(shop.db, tenant_id=shop.tenant_id)
        assert await shop.db.fetchval("SHOW lock_timeout") == "7s"


async def test_an_anonymization_holds_up_nothing_but_prints(shop: Shop) -> None:
    """Tree and fiscal year changes lock the tenant's row; they must not wait for a run."""
    other = await asyncpg.connect(ADMIN_DSN)
    try:
        async with _anonymizing(shop), other.transaction():
            await other.execute(
                "SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE NOWAIT", shop.tenant_id
            )
    finally:
        await other.close()


@asynccontextmanager
async def _failing_anonymization(shop: Shop) -> AsyncIterator[None]:
    """A run that does its work, and is rolled back in the end."""
    run = shop.db.transaction()
    await run.start()
    try:
        await end_waiting(TenantConnection(shop.db, shop.tenant_id), tenant_id=shop.tenant_id)
        yield
    finally:
        await run.rollback()


async def test_a_worker_does_not_wait_long_for_an_anonymization(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every waiting print would otherwise keep one of its slots until the run ends."""
    monkeypatch.setattr(prints, "_LOCK_WAIT", "1h")
    job, _format, _customer = await _queued(shop)
    async with _anonymizing(shop), asyncio.timeout(60):
        assert await attempt(shop.tenant_id, job["job_id"]) == "later"
    ended = await shop.job(shop.admin, job["job_id"])
    assert (ended["status"], ended["error"]) == ("failed", "expired")


async def test_waiting_for_an_anonymization_is_no_attempt(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a long run that failed, the print is made as if nothing had happened."""
    monkeypatch.setattr(prints, "_LOCK_WAIT", "1h")
    job, _format, _customer = await _queued(shop)
    async with _failing_anonymization(shop):
        for _ in range(5):  # the runner itself does not count: see its own tests
            assert await attempt(shop.tenant_id, job["job_id"], attempts=2) == "later"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "queued"
    assert await attempt(shop.tenant_id, job["job_id"], attempts=2) == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"


@pytest.mark.parametrize("batch", [False, True])
async def test_a_print_being_made_does_not_wait_long_for_an_anonymization(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, batch: bool
) -> None:
    """The run has taken what the print shows, and nobody knows yet whether it will succeed."""
    monkeypatch.setattr(prints, "_LOCK_WAIT", "50ms")
    job, _format, customer_id = await _queued(shop)
    print_id = job["job_id"]
    if batch:
        print_id = (await shop.render_batch(shop.admin, [customer_id], mode="zip"))["batch_id"]
    async with AsyncExitStack() as runs:
        make_pdfs = jobs.render_pdfs

        async def _meanwhile(*args: Any, **values: Any) -> list[bytes]:
            await runs.enter_async_context(_failing_anonymization(shop))
            return await make_pdfs(*args, **values)

        with monkeypatch.context() as during:
            during.setattr(jobs, "render_pdfs", _meanwhile)
            during.setattr(jobs, "store_file", lambda *_a, **_k: pytest.fail("stored"))
            async with asyncio.timeout(60):
                assert await attempt(shop.tenant_id, print_id, batch=batch) == "later"
            # The run goes on: until its end, nobody makes the PDF for nothing.
            again: list[object] = []
            during.setattr(jobs, "render_pdfs", lambda *_a, **_k: again.append("made"))
            assert await attempt(shop.tenant_id, print_id, batch=batch) == "later"
            assert again == []
    asked = shop.batch if batch else shop.job
    assert (await asked(shop.admin, print_id))["status"] == "queued"
    assert await attempt(shop.tenant_id, print_id, batch=batch) == "ok"
    assert (await asked(shop.admin, print_id))["status"] == "done"


async def test_a_failed_print_ends_also_during_an_anonymization(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Making it again only to fail again would help nobody."""
    monkeypatch.setattr(prints, "_LOCK_WAIT", "50ms")
    job, _format, _customer = await _queued(shop)
    async with AsyncExitStack() as runs:

        async def _meanwhile(*_args: Any, **_values: Any) -> list[bytes]:
            await runs.enter_async_context(_failing_anonymization(shop))
            raise PdfLayoutError("ValueError")

        monkeypatch.setattr(jobs, "render_pdfs", _meanwhile)
        async with asyncio.timeout(60):
            assert await attempt(shop.tenant_id, job["job_id"]) == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "template_error"
    # The run failed, so what the print showed is still there: the clean-up takes it.
    assert await shop.waiting_input() == 1
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    await _clean_up(shop)
    assert await shop.waiting_input() == 0


@pytest.mark.parametrize("batch", [False, True])
async def test_a_print_ends_without_a_file_when_printing_is_switched_off(
    shop: Shop, batch: bool
) -> None:
    """Anonymization does not reach the prints of a tenant without the module."""
    job, format_id, _customer = await _queued(shop)
    # The worker has just asked whether the module is on, and remembers it.
    await work(shop.tenant_id, job["job_id"])
    kind = "batch" if batch else "single"
    print_id = await _start_print(shop, kind, format_id, (await shop.customer("Other"))["id"])
    await shop.db.execute(
        "UPDATE meta.tenant_module SET state = 'disabled'"
        " WHERE tenant_id = $1 AND module = 'printing'",
        shop.tenant_id,
    )
    await work(shop.tenant_id, print_id, batch=batch)
    table, key = ("print_batch", "result_key") if batch else ("print_job", "pdf_key")
    ended = await shop.db.fetchrow(
        f"SELECT status, error, {key} AS key FROM printing.{table} WHERE id = $1::text::uuid",  # noqa: S608
        print_id,
    )
    assert tuple(ended) == ("failed", "expired", None)
    assert await shop.waiting_input() == 0
    assert await _files(shop, print_id) == []


# -- a failed print leaves no file -----------------------------------------


async def _files(shop: Shop, print_id: str) -> list[str]:
    """What the storage holds of a print."""
    settings = s3_settings_from_env()
    found = get_s3_client(settings).list_objects_v2(
        Bucket=settings.bucket, Prefix=f"t/{shop.tenant_id}/printing/{print_id}/"
    )
    return [str(item["Key"]) for item in found.get("Contents", [])]


@pytest.mark.parametrize("mode", ["single", "combined", "zip", "list"])
async def test_an_upload_that_outlives_its_print_is_deleted(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    job, _format, customer_id = await _queued(shop)
    print_id = job["job_id"]
    if mode == "list":
        print_id = (await shop.render_list(shop.admin))["batch_id"]
    elif mode != "single":
        print_id = (await shop.render_batch(shop.admin, [customer_id], mode=mode))["batch_id"]
    store, stored = jobs.store_file, threading.Semaphore(0)

    def _late(*args: Any, **values: Any) -> None:
        time.sleep(0.3)
        store(*args, **values)
        stored.release()

    with monkeypatch.context() as slow:
        slow.setattr(jobs, "_STORE_SECONDS", 0.05)
        slow.setattr(jobs, "store_file", _late)
        attempts = await work(shop.tenant_id, print_id, batch=mode != "single")
    for _ in range(attempts):
        assert await asyncio.to_thread(stored.acquire, timeout=10)
    assert await _files(shop, print_id) != []
    await _clean_up(shop)
    assert await _files(shop, print_id) == []


async def test_the_file_of_a_worker_that_died_after_storing_is_deleted(shop: Shop) -> None:
    done, format_id, customer_id = await _queued(shop)
    await work(shop.tenant_id, done["job_id"])
    left = await shop.print(shop.seller, format_id, customer_id)
    settings = s3_settings_from_env()
    store_file(
        settings,
        pdf_key(shop.tenant_id, UUID(left["job_id"])),
        b"%PDF",
        filename="print.pdf",
    )
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    await _clean_up(shop)
    assert (await shop.job(shop.admin, left["job_id"]))["error"] == "expired"
    assert await _files(shop, left["job_id"]) == []
    # A finished print keeps its file.
    assert len(await _files(shop, done["job_id"])) == 1


async def _failed_with_file(shop: Shop, *, batch: bool) -> tuple[str, str]:
    """A failed print whose worker had stored the file: its id and table."""
    job, _format, customer_id = await _queued(shop)
    print_id, table, key = job["job_id"], "printing.print_job", pdf_key
    if batch:
        print_id = (await shop.render_batch(shop.admin, [customer_id], mode="zip"))["batch_id"]
        table, key = "printing.print_batch", batch_zip_key
    settings, stored_as = s3_settings_from_env(), key(shop.tenant_id, UUID(print_id))
    store_file(settings, stored_as, b"file", filename="print.pdf")
    await end_waiting(TenantConnection(shop.db, shop.tenant_id), tenant_id=shop.tenant_id)
    return print_id, table


async def _failed_long_ago(shop: Shop, table: str, print_id: str, *, minutes: int) -> None:
    await shop.db.execute(
        f"UPDATE {table} SET finished_at = now() - make_interval(mins => $2)"  # noqa: S608
        " WHERE id = $1::text::uuid",
        print_id,
        minutes,
    )


@pytest.mark.parametrize("batch", [False, True])
async def test_a_file_is_deleted_however_late_the_clean_up_comes(shop: Shop, batch: bool) -> None:
    print_id, table = await _failed_with_file(shop, batch=batch)
    await _failed_long_ago(shop, table, print_id, minutes=3 * 24 * 60)
    assert len(await _files(shop, print_id)) == 1
    await _clean_up(shop)
    assert await _files(shop, print_id) == []
    gone = f"SELECT files_gone_at IS NOT NULL FROM {table} WHERE id = $1::text::uuid"  # noqa: S608
    assert await shop.db.fetchval(gone, print_id)


async def test_a_print_is_marked_only_when_its_file_is_surely_gone(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    print_id, table = await _failed_with_file(shop, batch=False)
    asked: list[int] = []

    async def _marked_after_clean_up() -> bool:
        await _clean_up(shop)
        gone = f"SELECT files_gone_at IS NOT NULL FROM {table} WHERE id = $1::text::uuid"  # noqa: S608
        return bool(await shop.db.fetchval(gone, print_id))

    # An upload may still be under way.
    await _failed_long_ago(shop, table, print_id, minutes=30)
    assert not await _marked_after_clean_up()
    await _failed_long_ago(shop, table, print_id, minutes=90)
    with monkeypatch.context() as broken:
        broken.setenv("S3_ENDPOINT_URL", DEAD_STORAGE)
        assert not await _marked_after_clean_up()
    assert await _marked_after_clean_up()
    # Then the storage is not asked about it again.
    monkeypatch.setattr(jobs, "delete_files", lambda _settings, keys: asked.append(len(keys)))
    await _clean_up(shop)
    assert asked == []


async def test_the_clean_up_starts_with_the_oldest_failed_prints(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More of them than one run takes, or the newest would keep the others waiting."""
    print_id, _table = await _failed_with_file(shop, batch=False)
    copied = ", ".join(
        str(row["name"])
        for row in await shop.db.fetch(
            "SELECT quote_ident(column_name) AS name FROM information_schema.columns"
            " WHERE table_schema = 'printing' AND table_name = 'print_job'"
            " AND is_generated = 'NEVER'"
            " AND column_name NOT IN ('id', 'name', 'document_id', 'finished_at')"
        )
    )
    # Number 1 failed last, number 400 first.
    await shop.db.execute(
        f"INSERT INTO printing.print_job (id, name, document_id, finished_at, {copied})"  # noqa: S608
        " SELECT gen_random_uuid(), 'OLD-' || n, gen_random_uuid(),"
        f" now() - make_interval(hours => 2 + n), {copied}"
        " FROM printing.print_job, generate_series(1, 400) AS n WHERE id = $1::text::uuid",
        print_id,
    )
    monkeypatch.setattr(jobs, "delete_files", lambda _settings, _keys: None)
    await _clean_up(shop)
    left = await shop.db.fetch(
        "SELECT name FROM printing.print_job"
        " WHERE tenant_id = $1 AND name LIKE 'OLD-%' AND files_gone_at IS NULL",
        shop.tenant_id,
    )
    numbers = sorted(int(row["name"].removeprefix("OLD-")) for row in left)
    assert 0 < len(numbers) < 400
    assert numbers == list(range(1, len(numbers) + 1))


async def test_the_log_does_not_quote_a_value_the_database_refused(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    job, _format, _customer = await _queued(shop)

    async def _refused(connection: Any, **_: Any) -> None:
        await connection.execute(f"SELECT '{SECRET}'::int")

    monkeypatch.setattr(jobs, "load_version", _refused)
    with caplog.at_level(logging.DEBUG, logger="erp_printing"):
        await work(shop.tenant_id, job["job_id"])
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "no_file"
    assert "InvalidTextRepresentationError" in caplog.text
    assert SECRET not in caplog.text


async def test_the_clean_up_ends_prints_also_without_a_storage(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    monkeypatch.setenv("S3_ENDPOINT_URL", DEAD_STORAGE)
    await _clean_up(shop)
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "expired"


# -- every print ends ------------------------------------------------------


@pytest.mark.parametrize("batch", [False, True])
async def test_a_document_that_cannot_be_laid_out_ends_the_print_at_once(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    batch: bool,
) -> None:
    """The format is at fault, not the installation; and the log says no more than that."""
    job, _format, customer_id = await _queued(shop, name=SECRET)
    print_id = job["job_id"]
    if batch:
        print_id = (await shop.render_batch(shop.admin, [customer_id]))["batch_id"]

    misbehave(monkeypatch, "refuses")
    with caplog.at_level(logging.DEBUG):
        assert await work(shop.tenant_id, print_id, batch=batch) == 1
    ended = await (shop.batch if batch else shop.job)(shop.admin, print_id)
    assert ended["error"] == "template_error"
    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text


async def test_a_worker_that_stops_takes_the_typesetter_with_it(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until then the worker goes on: a heartbeat that stops gives the job to somebody else."""
    job, _format, _customer = await _queued(shop)
    misbehave(monkeypatch, "loops")
    typesetting = asyncio.Event()
    make_pdfs = jobs.render_pdfs

    async def _noted(*args: Any, **values: Any) -> list[bytes]:
        typesetting.set()
        return await make_pdfs(*args, **values)

    monkeypatch.setattr(jobs, "render_pdfs", _noted)
    printing = asyncio.create_task(attempt(shop.tenant_id, job["job_id"]))
    await asyncio.wait_for(typesetting.wait(), 60)
    beats = 0
    async with asyncio.timeout(60):
        while beats < 5:
            await asyncio.sleep(0.01)
            beats += bool(live_children)
    printing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await printing
    assert not live_children
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "queued"


async def test_unreachable_storage_ends_the_print(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, format_id, customer_id = await _queued(shop)
    batch = await shop.render_batch(shop.admin, [customer_id])
    with monkeypatch.context() as broken:
        broken.setenv("S3_ENDPOINT_URL", DEAD_STORAGE)
        assert await work(shop.tenant_id, job["job_id"]) == 3
        assert await work(shop.tenant_id, batch["batch_id"], batch=True) == 2
    ended = await shop.job(shop.admin, job["job_id"])
    assert (ended["status"], ended["error"]) == ("failed", "no_file")
    assert (await shop.batch(shop.admin, batch["batch_id"]))["error"] == "no_file"
    assert await shop.waiting_input() == 0
    # The failure does not block the document.
    again = await shop.print(shop.admin, format_id, customer_id)
    assert again["job_id"] != job["job_id"]
    await work(shop.tenant_id, again["job_id"])
    assert (await shop.job(shop.admin, again["job_id"]))["status"] == "done"


async def test_a_short_outage_only_delays_the_print(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)
    with monkeypatch.context() as broken:
        broken.setenv("S3_ENDPOINT_URL", DEAD_STORAGE)
        assert await attempt(shop.tenant_id, job["job_id"]) == "retry"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "queued"
    assert await attempt(shop.tenant_id, job["job_id"], attempts=1) == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "done"


async def test_storage_that_never_answers_is_tried_again(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)
    monkeypatch.setattr(jobs, "_STORE_SECONDS", 0.05)
    monkeypatch.setattr(jobs, "store_file", lambda *_a, **_k: time.sleep(0.3))
    assert await work(shop.tenant_id, job["job_id"]) == 3
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "no_file"


@pytest.mark.parametrize(
    ("how", "error"),
    [("loops", "too_heavy"), ("hoards", "out_of_memory"), ("crashes", "crashed")],
)
async def test_a_layout_that_is_too_much_ends_the_print_at_once(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    how: str,
    error: str,
) -> None:
    job, _format, _customer = await _queued(shop, name=SECRET)
    misbehave(monkeypatch, how)
    monkeypatch.setenv("PRINTING_PDF_MEMORY_MB", "256")
    if how == "loops":
        monkeypatch.setattr(jobs, "_PRINT_SECONDS", 2.0)
    with caplog.at_level(logging.DEBUG):
        assert await work(shop.tenant_id, job["job_id"]) == 1
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == error
    assert not live_children
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("cause", "error"),
    [
        (ChildTooSlowError(), "too_heavy"),
        (ChildOutOfMemoryError(), "out_of_memory"),
        (ChildCrashedError(), "crashed"),
    ],
)
async def test_a_template_that_is_too_much_ends_the_same_way(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, cause: ChildError, error: str
) -> None:
    job, _format, _customer = await _queued(shop)

    async def _stopped(*_args: Any, **_values: Any) -> str:
        raise TemplateStoppedError("stopped", cause)

    monkeypatch.setattr(jobs, "render_job_html", _stopped)
    assert await work(shop.tenant_id, job["job_id"]) == 1
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == error


async def test_waiting_for_a_place_is_no_attempt(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)

    async def _busy(*_args: Any, **_values: Any) -> list[bytes]:
        raise ChildBusyError

    with monkeypatch.context() as busy:
        busy.setattr(jobs, "render_pdfs", _busy)
        assert await attempt(shop.tenant_id, job["job_id"], attempts=2) == "later"
    assert await attempt(shop.tenant_id, job["job_id"], attempts=2) == "ok"


async def test_a_missing_pdf_backend_ends_the_print_at_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)
    # Gone since the API looked: the child finds out.
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "gone")
    assert await work(shop.tenant_id, job["job_id"]) == 1
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "unavailable"


async def test_a_database_error_does_not_stop_the_failure_from_being_kept(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)

    async def _broken(ctx: Any, _claimed: Any) -> None:
        await ctx.connection.fetchval("SELECT 1 / 0")

    monkeypatch.setattr(jobs, "_render_claimed", _broken)
    assert await work(shop.tenant_id, job["job_id"]) == 3
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "no_file"


async def test_the_clean_up_ends_what_a_dead_worker_left(shop: Shop) -> None:
    job, format_id, customer_id = await _queued(shop)
    batch = await shop.render_batch(shop.admin, [customer_id])
    await _age(shop, minutes=WAIT_MINUTES - 1)
    await _clean_up(shop)
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "queued"

    # A company's batches follow each other, so one may wait longer.
    await _age(shop, minutes=WAIT_MINUTES + 1)
    await _clean_up(shop)
    ended = await shop.job(shop.admin, job["job_id"])
    assert (ended["status"], ended["error"]) == ("failed", "expired")
    assert (await shop.batch(shop.admin, batch["batch_id"]))["status"] == "queued"

    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    await _clean_up(shop)
    assert (await shop.batch(shop.admin, batch["batch_id"]))["error"] == "expired"
    assert await shop.waiting_input() == 0
    # Its event may still arrive: there is nothing left to do.
    assert await attempt(shop.tenant_id, job["job_id"]) == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "failed"
    assert (await shop.print(shop.admin, format_id, customer_id))["job_id"] != job["job_id"]


async def test_the_clean_up_leaves_a_print_the_worker_is_busy_with(shop: Shop) -> None:
    job, _format, _customer = await _queued(shop)
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    worker = await asyncpg.connect(ADMIN_DSN)
    try:
        async with worker.transaction():
            await worker.execute(
                "UPDATE printing.print_job SET status = 'rendering' WHERE tenant_id = $1",
                shop.tenant_id,
            )
            await _clean_up(shop)
    finally:
        await worker.close()
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "rendering"


async def test_the_clean_up_works_for_one_tenant(shop: Shop) -> None:
    db = await asyncpg.connect(ADMIN_DSN)
    other = await open_shop(db)
    try:
        job, _format, _customer = await _queued(other)
        await _age(other, minutes=BATCH_WAIT_MINUTES + 1)
        await _clean_up(shop)
        assert (await other.job(other.admin, job["job_id"]))["status"] == "queued"
        assert await other.waiting_input() == 1
    finally:
        await close_shop(other)
        await db.close()


async def test_the_clean_up_deletes_the_input_of_a_deleted_print(shop: Shop) -> None:
    await _queued(shop, phone=SECRET)
    await shop.db.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", shop.tenant_id)
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    await _clean_up(shop)
    assert await shop.waiting_input() == 0


async def test_a_stuck_print_does_not_block_a_new_one(shop: Shop) -> None:
    """Also before the clean-up ran, or when the worker that runs it is down."""
    job, format_id, customer_id = await _queued(shop)
    assert (await shop.print(shop.admin, format_id, customer_id))["job_id"] == job["job_id"]
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    again = await shop.print(shop.admin, format_id, customer_id)
    assert again["job_id"] != job["job_id"]
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "expired"
    assert await shop.waiting_input() == 1


async def test_a_repeated_print_returns_the_finished_file(shop: Shop) -> None:
    job, format_id, customer_id = await _queued(shop)
    await work(shop.tenant_id, job["job_id"])
    await _age(shop, minutes=BATCH_WAIT_MINUTES + 1)
    again = await shop.print(shop.admin, format_id, customer_id)
    assert (again["job_id"], again["status"]) == (job["job_id"], "done")
    assert again["download_url"]


async def test_two_people_print_for_themselves(shop: Shop) -> None:
    """A job belongs to one person: the other could not even ask how it is doing."""
    job, format_id, customer_id = await _queued(shop)
    theirs = await shop.print(shop.seller, format_id, customer_id)
    assert theirs["job_id"] != job["job_id"]
    assert (await shop.job(shop.seller, theirs["job_id"]))["status"] == "queued"
    await shop.job(shop.seller, job["job_id"], status=404)
