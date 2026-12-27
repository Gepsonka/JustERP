"""What happens to finished report files: expiry and anonymization (issue #512).

The docs promise that a file is deleted after seven days. An anonymization
takes all of them at once, because a report about anything can show the person.
The storage is a set of keys here: what is in it still exists.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from botocore.exceptions import ClientError, EndpointConnectionError
from erp_core import errors
from erp_core.i18n.catalog import LocalizedText
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.activation import EnablePlan
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.sdk import TenantConnection
from erp_core.storage import S3Settings
from erp_reporting import exports, jobs, module, service
from erp_reporting.service import forget_files
from reporting_helpers import ADMIN_DSN, WIDGET, app_for, make_widget
from test_reporting_runs import RUNS, _can_download, _definition, _request, _run_handler

pytestmark = pytest.mark.db


class Storage:
    """An S3 bucket that can be out of order."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.broken = False
        self.locked: set[str] = set()

    def head_object(self, **request: Any) -> dict[str, Any]:
        if self.broken:
            raise EndpointConnectionError(endpoint_url="http://s3.example")
        if request["Key"] not in self.keys:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": 1}

    def delete_objects(self, **request: Any) -> dict[str, Any]:
        keys = {item["Key"] for item in request["Delete"]["Objects"]}
        if self.broken:
            raise OSError("the storage is away")
        self.keys -= keys - self.locked
        return {"Errors": [{"Key": key, "Code": "Denied"} for key in keys & self.locked]}


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> Storage:
    bucket = Storage()
    settings = S3Settings(
        endpoint_url="http://s3.example", region="x", bucket="b", access_key="k", secret_key="s"
    )
    monkeypatch.setattr(jobs, "s3_settings_from_env", lambda: settings)
    monkeypatch.setattr(
        jobs, "upload_result_bytes", lambda _s, key, *_a, **_k: bucket.keys.add(key)
    )
    monkeypatch.setattr(exports, "get_s3_client", lambda *_a, **_k: bucket)
    monkeypatch.setattr("erp_core.storage.get_s3_client", lambda *_a, **_k: bucket)
    return bucket


@pytest_asyncio.fixture
async def db() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


async def _order(app: Any, **more: Any) -> UUID:
    definition = _definition(**more)
    ordered = await _request(
        app,
        "POST",
        RUNS,
        {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": definition},
    )
    assert ordered.status_code == 202, ordered.text
    return UUID(ordered.json()["run_id"])


async def _finished(db: asyncpg.Connection, member: dict[str, Any]) -> UUID:
    run_id = await _order(app_for(member))
    outcome, _features = await _run_handler(db, member["tenant_id"], run_id)
    assert outcome["status"] == "done", outcome
    return run_id


async def _clean_up(db: asyncpg.Connection, tenant_id: UUID) -> None:
    async with db.transaction():
        await jobs.delete_expired_files(
            SimpleNamespace(connection=TenantConnection(db, tenant_id), tenant_id=str(tenant_id))
        )


async def _content(db: asyncpg.Connection, run_id: UUID) -> list[Any]:
    """Everything that is kept of the report itself."""
    row = await db.fetchrow(
        "SELECT params::text, definition::text, shown::text, failure::text"
        " FROM reporting.run_content WHERE run_id = $1",
        run_id,
    )
    return [value for value in row.values() if value not in (None, "{}")] if row else []


async def test_expired_files_are_deleted_and_a_failed_deletion_is_repeated(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    member = seed["tenant_a"]
    await make_widget(db, member["tenant_id"], "Acme")
    old, new = await _finished(db, member), await _finished(db, member)
    # The worker broke off between the upload and the end of its transaction.
    unfinished = await _order(app_for(member))
    storage.keys.add(exports.export_storage_key(member["tenant_id"], unfinished, "csv"))
    foreign = await _finished(db, seed["tenant_b"])
    kept = {
        exports.export_storage_key(seed["tenant_b"]["tenant_id"], foreign, "csv"),
        exports.export_storage_key(member["tenant_id"], new, "csv"),
    }
    assert len(storage.keys) == 4
    await db.execute(
        "UPDATE reporting.report_run SET expires_at = now() - interval '1 minute'"
        " WHERE id = ANY($1::uuid[])",
        [old, unfinished, foreign],
    )

    storage.broken = True
    await _clean_up(db, member["tenant_id"])
    assert len(storage.keys) == 4
    # What the database holds doesn't wait for the storage.
    assert await _content(db, old) == await _content(db, unfinished) == []
    assert await _content(db, foreign) != []

    storage.broken = False
    await _clean_up(db, member["tenant_id"])
    assert storage.keys == kept
    app = app_for(member)
    status = (await _request(app, "GET", f"{RUNS}/{old}")).json()
    assert (status["status"], status["expired"], status["available"]) == ("expired", True, False)
    assert (await _request(app, "GET", f"{RUNS}/{new}")).json()["available"] is True
    assert await _can_download(app, new)

    # Deleted is deleted: the storage isn't asked about them again.
    storage.keys.add(exports.export_storage_key(member["tenant_id"], old, "csv"))
    await _clean_up(db, member["tenant_id"])
    assert len(storage.keys) == 3


async def test_refused_files_do_not_stand_in_the_way_of_others(
    seed: dict[str, Any],
    db: asyncpg.Connection,
    storage: Storage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """As many refused files as one run takes: the next run gets to the others."""
    tenant_id: UUID = seed["tenant_a"]["tenant_id"]
    rows = await db.fetch(
        "INSERT INTO reporting.report_run (tenant_id, name, entity_key, kind, format, status,"
        " query_name, expires_at, modified_at)"
        " SELECT $1, 'RPTR-' || n, $2, 'export', 'csv', 'expired', 'q', now() - interval '1 day',"
        " now() - interval '1 day' + n * interval '1 second'"
        " FROM generate_series(1, 305) n RETURNING id, name",
        tenant_id,
        WIDGET,
    )
    key_of = {
        int(row["name"].removeprefix("RPTR-")): exports.export_storage_key(
            tenant_id, row["id"], "csv"
        )
        for row in rows
    }
    storage.keys = set(key_of.values())
    storage.locked = {key_of[n] for n in range(1, 300)}

    await _clean_up(db, tenant_id)
    assert key_of[300] not in storage.keys  # Deleted, although others were refused.
    assert "refused to delete 299" in caplog.text
    await _clean_up(db, tenant_id)
    assert storage.keys == storage.locked
    storage.locked = set()
    await _clean_up(db, tenant_id)
    assert not storage.keys


async def test_an_anonymization_takes_every_report_file_of_the_tenant(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    member = seed["tenant_a"]
    await make_widget(db, member["tenant_id"], "Acme")
    finished, foreign = await _finished(db, member), await _finished(db, seed["tenant_b"])
    waiting = await _order(app_for(member))
    async with db.transaction():
        await forget_files(TenantConnection(db, member["tenant_id"]), tenant_id=member["tenant_id"])
    app = app_for(member)
    assert not await _can_download(app, finished)
    assert await _content(db, finished) == []
    outcome, _features = await _run_handler(db, member["tenant_id"], waiting)
    assert outcome == {"skipped": "already_claimed"}

    await _clean_up(db, member["tenant_id"])
    assert storage.keys == {
        exports.export_storage_key(seed["tenant_b"]["tenant_id"], foreign, "csv")
    }
    assert await _can_download(app_for(seed["tenant_b"]), foreign)


async def _off_and_on(db: asyncpg.Connection, tenant_id: UUID) -> None:
    """Switch the module off and on again, as the module page does."""
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'disabled')"
        " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'disabled'",
        tenant_id,
    )
    await apply_enable_plan(
        db,
        tenant_id=tenant_id,
        plan=EnablePlan(to_enable=("reporting",), already_enabled=()),
        modules={"reporting": module},
    )


async def test_switching_the_module_on_again_brings_no_old_file_back(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    """An anonymization can't take the files of a module that is off."""
    member = seed["tenant_a"]
    await make_widget(db, member["tenant_id"], "Acme")
    finished = await _finished(db, member)
    await _off_and_on(db, member["tenant_id"])
    assert not await _can_download(app_for(member), finished)
    assert await _content(db, finished) == []


async def test_the_worker_writes_no_file_during_an_anonymization(
    seed: dict[str, Any],
    db: asyncpg.Connection,
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It would show the old values and be missed. The attempt is repeated later."""
    member = seed["tenant_a"]
    tenant_id = member["tenant_id"]
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )
    hold_off = jobs.hold_off_erasure

    async def _impatient(connection: Any, **kwargs: Any) -> None:
        await hold_off(connection, **{**kwargs, "wait": "200ms"})

    monkeypatch.setattr(jobs, "hold_off_erasure", _impatient)
    worker = await asyncpg.connect(ADMIN_DSN)
    try:
        async with db.transaction():
            await forget_files(TenantConnection(db, tenant_id), tenant_id=tenant_id)
            run_id = await _order(app_for(member))
            with pytest.raises(errors.ConflictError):
                await asyncio.wait_for(_run_handler(worker, tenant_id, run_id), 30)
        assert storage.keys == set()
        outcome, _features = await _run_handler(worker, tenant_id, run_id)
        assert outcome["status"] == "done"
    finally:
        await worker.close()


async def test_an_anonymization_waits_for_the_file_being_written(
    seed: dict[str, Any],
    db: asyncpg.Connection,
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = seed["tenant_a"]
    tenant_id = member["tenant_id"]
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )
    run_id = await _order(app_for(member))
    worker = await asyncpg.connect(ADMIN_DSN)
    try:
        async with worker.transaction():
            outcome, _features = await _run_handler(worker, tenant_id, run_id)
            assert outcome["status"] == "done"

            async def _erase() -> None:
                async with db.transaction():
                    await forget_files(TenantConnection(db, tenant_id), tenant_id=tenant_id)

            erasing = asyncio.create_task(_erase())
            await asyncio.sleep(0.5)
            assert not erasing.done()
        await asyncio.wait_for(erasing, 30)
    finally:
        await worker.close()
    assert not await _can_download(app_for(member), run_id)


async def test_the_change_history_keeps_nothing_of_a_report(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    """It is never emptied, so what a run was asked for must not get there."""
    member = seed["tenant_a"]
    await make_widget(db, member["tenant_id"], "Acme")
    app = app_for(member)
    filters = {"field": "widget_name", "op": "=", "value": "Jane Doe"}
    ran = await _order(app, filters=filters)
    await _run_handler(db, member["tenant_id"], ran)
    failed = await _order(app, filters=filters)
    await db.execute("UPDATE meta.entity SET is_active = FALSE WHERE key = $1", WIDGET)
    invalidate_all_cached()
    try:
        outcome, _features = await _run_handler(db, member["tenant_id"], failed)
    finally:
        await db.execute("UPDATE meta.entity SET is_active = TRUE WHERE key = $1", WIDGET)
        invalidate_all_cached()
    assert outcome["status"] == "failed"
    assert "Jane Doe" in str(await _content(db, ran))
    await db.execute(
        "UPDATE reporting.report_run SET expires_at = now() WHERE id = ANY($1::uuid[])",
        [ran, failed],
    )
    await _clean_up(db, member["tenant_id"])
    assert await _content(db, ran) == await _content(db, failed) == []
    history = await db.fetch(
        "SELECT entity, diff::text FROM audit.change_log WHERE tenant_id = $1", member["tenant_id"]
    )
    assert "reporting.report_run" in {row["entity"] for row in history}
    assert "reporting.run_content" not in {row["entity"] for row in history}
    assert not [row["diff"] for row in history if "Jane Doe" in row["diff"]]


async def test_files_are_deleted_while_the_module_is_off(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    """The scheduler asks for every active tenant, whatever it has switched on."""
    member = seed["tenant_a"]
    await make_widget(db, member["tenant_id"], "Acme")
    run_id = await _finished(db, member)
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'disabled')"
        " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'disabled'",
        member["tenant_id"],
    )
    await db.execute("UPDATE reporting.report_run SET expires_at = now() WHERE id = $1", run_id)
    await _clean_up(db, member["tenant_id"])
    assert not storage.keys
    assert await _content(db, run_id) == []


async def test_a_run_that_nobody_could_finish_is_told_as_failed(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = seed["tenant_a"]
    tenant_id = member["tenant_id"]
    app = app_for(member)
    await db.execute("UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", tenant_id)

    async def _status(run_id: UUID) -> tuple[str, str | None]:
        answer = (await _request(app, "GET", f"{RUNS}/{run_id}")).json()
        return answer["status"], answer["error"]

    def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("connection refused by 10.0.0.7")

    apology = "A jelentés nem készült el. Próbálja újra, vagy ha ismét előfordul,"
    monkeypatch.setattr(jobs, "upload_result_bytes", _broken)
    tried = await _order(app)
    for attempts in (0, 1):
        with pytest.raises(OSError, match="refused"):
            await _run_handler(db, tenant_id, tried, attempts=attempts)
        assert await _status(tried) == ("pending", None)
    outcome, _features = await _run_handler(db, tenant_id, tried, attempts=2)
    assert outcome["status"] == "failed"
    status, error = await _status(tried)
    assert status == "failed"
    assert error is not None
    assert error.startswith(apology)

    # The attempts were cut off, so nothing could be written down.
    lost, fresh, foreign, busy = (
        await _order(app),
        await _order(app),
        await _order(app_for(seed["tenant_b"])),
        await _order(app),
    )
    await db.execute(
        "UPDATE reporting.report_run SET created_at = now() - interval '31 minutes'"
        " WHERE id = ANY($1::uuid[])",
        [lost, foreign, busy],
    )
    worker = await asyncpg.connect(ADMIN_DSN)
    try:
        async with worker.transaction():
            await worker.execute(
                "UPDATE reporting.report_run SET status = 'running' WHERE id = $1", busy
            )
            await asyncio.wait_for(_clean_up(db, tenant_id), 30)
    finally:
        await worker.close()
    status, error = await _status(lost)
    assert status == "failed"
    assert error is not None
    assert error.startswith(apology)
    assert (await _status(fresh))[0] == "pending"
    assert (await _status(busy))[0] == "running"
    other = await _request(app_for(seed["tenant_b"]), "GET", f"{RUNS}/{foreign}")
    assert other.json()["status"] == "pending"


_NO_EXPORT = {"right": "export", "entity": "t99.Widget"}


@pytest.mark.parametrize(
    ("problem", "told"),
    [
        (errors.ValidationError("Invalid field 'x': gone"), "olyasmit kér, ami már nem lehetséges"),
        (errors.PermissionDenied("not for 10.0.0.7"), "nincs meg a jelentéshez szükséges"),
        (
            errors.PermissionDenied(
                "Forbidden", code="forbidden", params={"right": "export", "entity": "t99.Widget"}
            ),
            # The key of a record type tells a person nothing.
            "nincs meg a jelentéshez szükséges",
        ),
        (errors.NotFound("Unknown report 7"), "már nem érhető el"),
        (errors.IntegrationError("no answer from 10.0.0.7"), "A jelentés nem készült el"),
        (
            errors.ServiceUnavailable("no answer from 10.0.0.7", retry_after=5),
            "A jelentés nem készült el",
        ),
        (asyncpg.DataError("value 10.0.0.7 out of range"), "A jelentés nem készült el"),
        (asyncpg.QueryCanceledError("statement 10.0.0.7 cancelled"), "túl sokáig tartott"),
    ],
)
async def test_a_failed_report_says_why_in_the_persons_language(
    seed: dict[str, Any],
    db: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    problem: Exception,
    told: str,
) -> None:
    """The first attempt already ends it: the next one would fail in the same way."""
    member = seed["tenant_a"]
    await db.execute(
        "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", member["tenant_id"]
    )

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise problem

    monkeypatch.setattr(jobs, "upload_result_bytes", _refuse)
    app = app_for(member)
    run_id = await _order(app)
    await _run_handler(db, member["tenant_id"], run_id)
    answer = (await _request(app, "GET", f"{RUNS}/{run_id}")).json()
    assert answer["status"] == "failed"
    assert told in answer["error"]
    for internal in ("10.0.0.7", "Invalid", "Unknown", "access", "t99."):
        assert internal not in answer["error"]


async def test_a_report_the_database_gives_up_on_is_failed(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = seed["tenant_a"]
    app = app_for(member)
    run_id = await _order(app)

    async def _slow(engine: Any, *_args: Any, **_kwargs: Any) -> None:
        await engine.tx.connection.execute("SET LOCAL statement_timeout = '20ms'")
        await engine.tx.connection.execute("SELECT pg_sleep(5)")

    monkeypatch.setattr(service, "execute_run", _slow)
    outcome, _features = await _run_handler(db, member["tenant_id"], run_id)
    assert outcome["status"] == "failed"
    answer = (await _request(app, "GET", f"{RUNS}/{run_id}")).json()
    assert answer["error"].startswith("The report took too long.")


async def test_a_failure_is_told_in_the_language_of_whoever_reads_it(
    seed: dict[str, Any], db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run keeps a code and its values, so nothing is written in one language."""
    member = seed["tenant_a"]

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        params = {"count": 2, "name": LocalizedText("Widget")}
        raise errors.ValidationError("x", code="reporting.error.no_fields", params=params)

    monkeypatch.setattr(jobs, "upload_result_bytes", _refuse)
    app = app_for(member)
    run_id = await _order(app)
    await _run_handler(db, member["tenant_id"], run_id)
    kept = await db.fetchval(
        "SELECT failure FROM reporting.run_content WHERE run_id = $1", UUID(str(run_id))
    )
    assert json.loads(kept) == {
        "code": "reporting.error.no_fields",
        "params": {"count": 2, "name": "Widget"},
    }
    told = {}
    for language in ("en", "hu"):
        await db.execute(
            "UPDATE core.tenant SET default_language = $2 WHERE id = $1",
            member["tenant_id"],
            language,
        )
        told[language] = (await _request(app, "GET", f"{RUNS}/{run_id}")).json()["error"]
    assert told["en"].startswith("This report has no fields.")
    assert told["hu"].startswith("Ebben a jelentésben nincsenek mezők.")


async def test_a_slow_storage_does_not_hold_up_the_worker(
    seed: dict[str, Any], db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = seed["tenant_a"]
    run_id = await _order(app_for(member))
    free = threading.Event()

    def _waits(*_args: Any, **_kwargs: Any) -> None:
        assert free.wait(20), "the event loop stood still"

    monkeypatch.setattr(jobs, "upload_result_bytes", _waits)
    working = asyncio.create_task(_run_handler(db, member["tenant_id"], run_id))
    await asyncio.sleep(0.5)
    free.set()  # Only another task can do this.
    outcome, _features = await working
    assert outcome["status"] == "done"
