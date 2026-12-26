"""Every print ends, and nothing it printed stays behind (issue #461)."""

from __future__ import annotations

import json
import logging
import time
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
from erp_core.data import TenantConnection
from erp_printing import jobs
from erp_printing.pdf import PdfUnavailableError
from erp_printing.prints import WAIT_MINUTES
from printing_helpers import (
    ADMIN_DSN,
    CUSTOMER,
    DEAD_STORAGE,
    Shop,
    attempt,
    close_shop,
    open_shop,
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


@pytest.fixture(autouse=True)
def _quick_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")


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
        await jobs.end_overdue_prints(
            SimpleNamespace(connection=connection, tenant_id=shop.tenant_id)
        )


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
    run = await shop.call(
        shop.admin,
        "POST",
        "/api/v1/compliance/anonymizations/preview",
        status=201,
        json={"kind": "document", "entity": CUSTOMER, "document_id": customer_id},
    )
    await shop.call(
        shop.admin,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        status=200,
        json={"run_id": run["id"], "confirmation": run["confirmation"]},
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
    await work(shop.tenant_id, job["job_id"])
    ended = await shop.job(shop.admin, job["job_id"])
    assert (ended["status"], ended["error"]) == ("failed", "expired")
    for waiting in (batch, listed):
        await work(shop.tenant_id, waiting["batch_id"], batch=True)
        assert (await shop.batch(shop.admin, waiting["batch_id"]))["error"] == "expired"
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
    make_pdf = jobs._to_pdf

    async def _meanwhile(*args: Any) -> bytes:
        await _anonymize(shop, customer_id)
        return await make_pdf(*args)

    stored: list[str] = []
    monkeypatch.setattr(jobs, "_to_pdf", _meanwhile)
    monkeypatch.setattr(jobs, "upload_pdf_bytes", lambda _s, key, *_a, **_k: stored.append(key))
    monkeypatch.setattr(jobs, "upload_result_bytes", lambda _s, key, *_a, **_k: stored.append(key))
    batch = mode != "single"
    assert await work(shop.tenant_id, print_id, batch=batch) == 1
    ended = await (shop.batch if batch else shop.job)(shop.admin, print_id)
    assert (ended["status"], ended["error"], stored) == ("failed", "expired", [])


async def test_a_stopped_print_ends_when_its_attempt_failed_too(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed attempt puts the job back; the next one finds nothing to show."""
    job, _format, customer_id = await _queued(shop, phone=SECRET)

    async def _meanwhile(*_args: Any) -> bytes:
        await _anonymize(shop, customer_id)
        raise ConnectionError

    monkeypatch.setattr(jobs, "_to_pdf", _meanwhile)
    assert await work(shop.tenant_id, job["job_id"]) == 2
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "expired"


# -- every print ends ------------------------------------------------------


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
    monkeypatch.setattr(jobs, "upload_pdf_bytes", lambda *_a, **_k: time.sleep(0.3))
    assert await work(shop.tenant_id, job["job_id"]) == 3
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "no_file"


async def test_a_print_that_takes_too_long_ends_at_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)
    slow = SimpleNamespace(name="slow", render_pdf=lambda *_: time.sleep(0.5))
    monkeypatch.setattr(jobs, "get_pdf_renderer", lambda: slow)
    monkeypatch.setattr(jobs, "_PRINT_SECONDS", 0.1)
    assert await work(shop.tenant_id, job["job_id"]) == 1
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "too_heavy"


async def test_a_missing_pdf_backend_ends_the_print_at_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _format, _customer = await _queued(shop)

    def _missing() -> None:
        raise PdfUnavailableError("Pango is missing")

    monkeypatch.setattr(jobs, "get_pdf_renderer", _missing)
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

    await _age(shop, minutes=WAIT_MINUTES + 1)
    await _clean_up(shop)
    ended = await shop.job(shop.admin, job["job_id"])
    assert (ended["status"], ended["error"]) == ("failed", "expired")
    assert (await shop.batch(shop.admin, batch["batch_id"]))["error"] == "expired"
    assert await shop.waiting_input() == 0
    # Its event may still arrive: there is nothing left to do.
    assert await attempt(shop.tenant_id, job["job_id"]) == "ok"
    assert (await shop.job(shop.admin, job["job_id"]))["status"] == "failed"
    assert (await shop.print(shop.admin, format_id, customer_id))["job_id"] != job["job_id"]


async def test_the_clean_up_leaves_a_print_the_worker_is_busy_with(shop: Shop) -> None:
    job, _format, _customer = await _queued(shop)
    await _age(shop, minutes=WAIT_MINUTES + 1)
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
        await _age(other, minutes=WAIT_MINUTES + 1)
        await _clean_up(shop)
        assert (await other.job(other.admin, job["job_id"]))["status"] == "queued"
        assert await other.waiting_input() == 1
    finally:
        await close_shop(other)
        await db.close()


async def test_the_clean_up_deletes_the_input_of_a_deleted_print(shop: Shop) -> None:
    await _queued(shop, phone=SECRET)
    await shop.db.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", shop.tenant_id)
    await _age(shop, minutes=WAIT_MINUTES + 1)
    await _clean_up(shop)
    assert await shop.waiting_input() == 0


async def test_a_stuck_print_does_not_block_a_new_one(shop: Shop) -> None:
    """Also before the clean-up ran, or when the worker that runs it is down."""
    job, format_id, customer_id = await _queued(shop)
    assert (await shop.print(shop.admin, format_id, customer_id))["job_id"] == job["job_id"]
    await _age(shop, minutes=WAIT_MINUTES + 1)
    again = await shop.print(shop.admin, format_id, customer_id)
    assert again["job_id"] != job["job_id"]
    assert (await shop.job(shop.admin, job["job_id"]))["error"] == "expired"
    assert await shop.waiting_input() == 1


async def test_a_repeated_print_returns_the_finished_file(shop: Shop) -> None:
    job, format_id, customer_id = await _queued(shop)
    await work(shop.tenant_id, job["job_id"])
    await _age(shop, minutes=WAIT_MINUTES + 1)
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
