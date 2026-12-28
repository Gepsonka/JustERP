"""Records that a run has to leave as they were issued (issue #527).

The scratch module keeps persons here: ``_Copies`` stands for what a module such
as Invoicing offers. The Invoicing suite has the same with real invoices.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, tzinfo
from types import SimpleNamespace
from typing import Any, ClassVar
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from compliance_testkit import ADMIN_DSN, FakeS3, app_for, request, storage_key_for
from erp_compliance import anonymize, common, copies, kept, linked
from erp_compliance import jobs as compliance_jobs
from erp_core import time_zones
from erp_core.db import NoFreeConnectionError
from erp_core.testing.database_proxy import database_proxy
from erp_worker.database import DatabaseAwayError, open_pool
from erp_worker.runner import DetachedContext

pytestmark = pytest.mark.db

PERSON = "t71.Person"
NOTE = "t71.Note"
LINE = "t71.Line"
LAST_DAY = date(2030, 12, 31)


class _Copies:
    """Every submitted person is kept; notes name a person in a second way too."""

    links: ClassVar = {PERSON: ((NOTE, "person"),)}
    identifying: ClassVar = {PERSON: ("full_name",)}
    reason = "t71.reason"

    async def issued(
        self, connection: Any, *, tenant_id: UUID, entity: str, ids: Collection[UUID]
    ) -> dict[UUID, tuple[str, date]]:
        if entity != PERSON:
            return {}
        rows = await connection.fetch(
            "SELECT id, name FROM t71.person"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND docstatus <> 0",
            tenant_id,
            list(ids),
        )
        return {row["id"]: (row["name"], LAST_DAY) for row in rows}


@pytest.fixture
def day(monkeypatch: pytest.MonkeyPatch) -> Callable[[date], None]:
    """Sets today; the last day to keep a record at first."""

    def set_day(value: date) -> None:
        for module in (copies, kept):
            monkeypatch.setattr(module, "earliest_today", lambda: value)

    async def providers(engine: Any) -> list[Any]:
        return [_Copies()]

    monkeypatch.setattr(copies, "_providers", providers)
    set_day(LAST_DAY)
    return set_day


@pytest_asyncio.fixture
async def world(seed: dict[str, Any], day: Callable[[date], None]) -> AsyncIterator[dict[str, Any]]:
    fake = FakeS3()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        yield {
            "admin": admin,
            "files": fake,
            "tenant_id": seed["tenant_a"]["tenant_id"],
            "app": app_for(seed["tenant_a"], fake),
        }
    finally:
        await admin.close()


async def _person(world: dict[str, Any], name: str, *, issued: bool = True) -> UUID:
    """A person with an attachment, an earlier e-mail and a value of a deleted field."""
    admin, tenant_id, person_id = world["admin"], world["tenant_id"], uuid.uuid4()
    await admin.execute(
        "INSERT INTO t71.person (id, tenant_id, name, full_name, email, phone, custom, docstatus)"
        " VALUES ($1, $2, $3, $3, 'now@example.com', '+36-1', '{\"hobby\": \"chess\"}', $4)",
        person_id,
        tenant_id,
        name,
        int(issued),
    )
    for action, diff in (
        ("insert", {"email": "before@example.com", "custom": {"hobby": "chess"}}),
        ("update", {"email": {"old": "before@example.com", "new": "now@example.com"}}),
    ):
        await admin.execute(
            "INSERT INTO audit.change_log (tenant_id, entity, document_id, action, diff)"
            " VALUES ($1, 't71.person', $2, $3, $4::jsonb)",
            tenant_id,
            person_id,
            action,
            json.dumps(diff),
        )
    key = storage_key_for(tenant_id, PERSON, person_id, "scan.pdf")
    world["files"].objects[key] = b"pdf"
    await admin.execute(
        "INSERT INTO core.attachment"
        " (id, tenant_id, parent_entity, parent_id, storage_key, filename,"
        "  content_type, size_bytes, status, attached_at)"
        " VALUES ($1, $2, $3, $4, $5, 'scan.pdf', 'application/pdf', 3, 'attached', now())",
        uuid.uuid4(),
        tenant_id,
        PERSON,
        person_id,
        key,
    )
    return person_id


async def _run(world: dict[str, Any], **scope: Any) -> dict[str, Any]:
    asked = {"entity": PERSON, "include_attachments": True, **scope}
    path = "/api/v1/compliance/anonymizations"
    preview = await request(world["app"], "POST", f"{path}/preview", json=asked)
    assert preview.status_code == 201, preview.text
    run = preview.json()
    executed = await request(
        world["app"],
        "POST",
        f"{path}/execute",
        json={"run_id": run["id"], "confirmation": run["confirmation"], "scope": asked},
    )
    assert executed.status_code == 200, executed.text
    return {"preview": run, "result": executed.json()["result"]}


async def _state(world: dict[str, Any], person_id: UUID) -> dict[str, Any]:
    row = await world["admin"].fetchrow(
        "SELECT email, custom::text AS custom FROM t71.person WHERE id = $1", person_id
    )
    history = await world["admin"].fetch(
        "SELECT diff::text AS diff FROM audit.change_log WHERE document_id = $1", person_id
    )
    return {
        "email": row["email"],
        "custom": json.loads(row["custom"]),
        "history": " ".join(entry["diff"] for entry in history),
        "file": any(str(person_id) in key for key in world["files"].objects),
    }


async def _daily_job(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr("erp_core.storage.get_s3_client", lambda settings: world["files"])
    admin = world["admin"]

    @asynccontextmanager
    async def transaction() -> AsyncIterator[Any]:
        async with admin.transaction():
            yield SimpleNamespace(connection=admin, tenant_id=str(world["tenant_id"]))

    return await compliance_jobs.erase_kept_records(
        SimpleNamespace(transaction=transaction, tenant_id=str(world["tenant_id"]))
    )


async def _line(world: dict[str, Any], person_id: UUID, ssn: str) -> UUID:
    line_id: UUID = await world["admin"].fetchval(
        "INSERT INTO t71.line (tenant_id, parent_id, parent_field, idx, label, ssn)"
        " VALUES ($1, $2, 'lines', 0, 'line', $3) RETURNING id",
        world["tenant_id"],
        person_id,
        ssn,
    )
    return line_id


@pytest.mark.parametrize("entity", [PERSON, LINE])
async def test_the_rows_of_a_kept_record_stay_and_go_with_it(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    entity: str,
) -> None:
    kept, draft = await _person(world, "PRS-1"), await _person(world, "PRS-2", issued=False)
    lines = [await _line(world, kept, "kept-row"), await _line(world, draft, "draft-row")]

    async def shown() -> list[str | None]:
        rows = await world["admin"].fetch("SELECT id, ssn FROM t71.line")
        by_id = {row["id"]: row["ssn"] for row in rows}
        return [by_id[line] for line in lines]

    run = await _run(world, kind="entity", entity=entity)

    assert await shown() == ["kept-row", None]
    counted = run["preview"]["preview"]
    assert counted["entities"][LINE]["rows"] == 1
    assert counted["entities"][LINE]["fields"] == {"ssn": 1}
    assert counted["total_rows"] == (2 if entity == PERSON else 1)
    # Named once: the record, or its row if the run is only about rows.
    assert run["result"]["kept_rows"] == 1
    assert [item["name"] for item in run["result"]["entities"][entity]["kept"]] == ["PRS-1"]

    day(date(2031, 1, 1))
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 0}
    assert await shown() == [None, None]
    assert (await _state(world, kept))["email"] == (None if entity == PERSON else "now@example.com")


async def test_a_kept_record_stays_with_its_file_but_loses_the_rest(world: dict[str, Any]) -> None:
    kept = await _person(world, "PRS-1")
    draft = await _person(world, "PRS-2", issued=False)

    run = await _run(world, kind="entity")

    after = await _state(world, kept)
    assert (after["email"], after["file"]) == ("now@example.com", True)
    # The history shows no more than the record does; deleted fields are no part of it.
    assert "now@example.com" in after["history"]
    assert "before@example.com" not in after["history"]
    assert "chess" not in after["history"]
    assert after["custom"] == {}
    after = await _state(world, draft)
    assert (after["email"], after["file"]) == (None, False)
    assert "example.com" not in after["history"]
    counts = run["result"]["entities"][PERSON]
    assert counts["kept"] == [
        {"id": str(kept), "name": "PRS-1", "until": "2030-12-31", "reason": "t71.reason"}
    ]
    assert run["preview"]["preview"]["entities"][PERSON]["fields"] == {"email": 1, "phone": 1}


async def test_many_kept_records_are_counted_and_the_first_are_named(
    world: dict[str, Any],
) -> None:
    await world["admin"].execute(
        "INSERT INTO t71.person (tenant_id, name, full_name, docstatus)"
        " SELECT $1, 'PRS-' || lpad(n::text, 3, '0'), 'x', 1 FROM generate_series(1, 101) AS n",
        world["tenant_id"],
    )

    run = await _run(world, kind="entity")

    for counts in (
        run["preview"]["preview"]["entities"][PERSON],
        run["result"]["entities"][PERSON],
    ):
        assert counts["kept_rows"] == 101
        assert [item["name"] for item in counts["kept"]] == [f"PRS-{n:03}" for n in range(1, 101)]
    assert run["result"]["kept_rows"] == 101


async def test_a_record_found_in_two_ways_counts_once(world: dict[str, Any]) -> None:
    person = await _person(world, "PRS-1", issued=False)
    await world["admin"].execute(
        "INSERT INTO t71.note (tenant_id, name, body, person) VALUES ($1, 'NOTE-1', 'x', $2)",
        world["tenant_id"],
        person,
    )

    run = await _run(world, kind="subject", document_id=str(person))

    assert run["preview"]["preview"]["entities"][NOTE]["rows"] == 1


async def test_the_job_starts_on_the_day_after_and_takes_the_files(
    world: dict[str, Any], day: Callable[[date], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = await _person(world, "PRS-1")
    await _run(world, kind="document", document_id=str(kept))
    assert await _daily_job(world, monkeypatch) == {"records_erased": 0, "runs_failed": 0}
    assert (await _state(world, kept))["file"]

    day(date(2031, 1, 1))
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 0}

    after = await _state(world, kept)
    assert (after["email"], after["file"]) == (None, False)
    assert "example.com" not in after["history"]


async def test_the_job_names_the_entities_that_the_company_made_since(
    world: dict[str, Any], day: Callable[[date], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, made = await _person(world, "PRS-1"), ["custom.Patient"]

    async def left_out(engine: Any) -> list[str]:
        return list(made)

    monkeypatch.setattr(common, "entities_left_out", left_out)
    run = await _run(world, kind="document", document_id=str(kept))
    assert run["preview"]["entities_left_out"] == run["result"]["entities_left_out"] == made
    assert run["result"]["kept_rows"] == 1

    made.append("custom.Visit")
    day(date(2031, 1, 1))
    await _daily_job(world, monkeypatch)
    stored = await world["admin"].fetchval(
        "SELECT result::text FROM compliance.anonymization_run WHERE id = $1",
        UUID(run["preview"]["id"]),
    )
    assert json.loads(stored)["entities_left_out"] == ["custom.Patient", "custom.Visit"]


async def test_one_failing_run_does_not_hold_up_the_others(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = await _person(world, "PRS-1"), await _person(world, "PRS-2")
    for person in (first, second):
        await _run(world, kind="document", document_id=str(person))
    day(date(2031, 1, 1))
    real = anonymize.erase

    async def fails_for_the_first(engine: Any, run_id: Any, due: Any, *args: Any, **kw: Any) -> Any:
        if first in due[PERSON]:
            raise RuntimeError("cannot use now@example.com")
        return await real(engine, run_id, due, *args, **kw)

    monkeypatch.setattr(anonymize, "erase", fails_for_the_first)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 1}
    # The log names the run, the kind of error and its place, not what the message quotes.
    assert "stays for now: RuntimeError in fails_for_the_first" in caplog.text
    assert "now@example.com" not in caplog.text
    assert (await _state(world, first))["email"] == "now@example.com"
    assert (await _state(world, second))["email"] is None

    monkeypatch.setattr(anonymize, "erase", real)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 0}
    assert (await _state(world, first))["email"] is None


async def test_nobody_s_time_zone_ends_the_last_day_sooner(
    world: dict[str, Any], seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The day has to be over everywhere, for a person's run and the daily job (issue #538)."""
    clock = {"now": datetime(2031, 1, 1, 11, 59, tzinfo=UTC)}

    class NewYear(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> NewYear:
            return cls.fromtimestamp(clock["now"].timestamp(), tz)

    monkeypatch.setattr(time_zones, "datetime", NewYear)
    for module in (copies, kept):
        monkeypatch.setattr(module, "earliest_today", time_zones.earliest_today)
    admin, tenant_id = world["admin"], world["tenant_id"]
    ahead = "Pacific/Kiritimati"  # It is 2 January there.
    try:
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, time_zone)"
            " VALUES ($1, $2, 'T71-KI', 'Kiritimati', $3)",
            uuid.uuid4(),
            tenant_id,
            ahead,
        )
        await admin.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id, time_zone) VALUES ($1, $2, $3)"
            " ON CONFLICT (tenant_id, user_id) DO UPDATE SET time_zone = excluded.time_zone",
            tenant_id,
            seed["tenant_a"]["user_id"],
            ahead,
        )
        with time_zones.use_browser_time_zone(ahead), time_zones.use_time_zone(ahead):
            person = await _person(world, "New Year")
            run = await _run(world, kind="document", document_id=str(person))
            assert run["preview"]["preview"]["entities"][PERSON]["kept_rows"] == 1
            assert await _daily_job(world, monkeypatch) == {"records_erased": 0, "runs_failed": 0}
            assert (await _state(world, person))["email"] == "now@example.com"
            clock["now"] = datetime(2031, 1, 1, 12, 0, tzinfo=UTC)
            assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 0}
            assert (await _state(world, person))["email"] is None
    finally:
        await admin.execute("DELETE FROM core.company WHERE name = 'T71-KI'")
        await admin.execute(
            "UPDATE core.tenant_member SET time_zone = NULL WHERE tenant_id = $1", tenant_id
        )


async def test_a_record_that_always_fails_holds_up_no_other(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    people = sorted([await _person(world, f"PRS-{n}") for n in range(5)])
    broken = people[2]
    run = await _run(world, kind="entity")
    day(date(2031, 1, 1))
    monkeypatch.setattr(kept, "PORTION", 2)
    real, portions = anonymize.erase, []

    async def breaks_for_one(engine: Any, run_id: Any, due: Any, *args: Any, **kw: Any) -> Any:
        portions.append(len(due[PERSON]))
        if broken in due[PERSON]:
            raise RuntimeError("now@example.com is broken")
        return await real(engine, run_id, due, *args, **kw)

    async def still_there() -> list[UUID]:
        return [
            person
            for person in people
            if (await _state(world, person))["email"] == "now@example.com"
        ]

    monkeypatch.setattr(anonymize, "erase", breaks_for_one)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 4, "runs_failed": 1}
    # The halves of the second portion come after the third.
    assert portions == [2, 2, 1, 1, 1]
    assert await still_there() == [broken]
    path = f"/api/v1/compliance/anonymizations/{run['preview']['id']}"
    waiting = (await request(world["app"], "GET", path)).json()["result"]
    assert waiting["kept_rows"] == 1
    assert f"{PERSON} {broken} of run {run['preview']['id']} stays" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "example.com" not in caplog.text

    monkeypatch.setattr(anonymize, "erase", real)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 0}
    assert await still_there() == []
    done = (await request(world["app"], "GET", path)).json()["result"]
    assert done["kept_rows"] == 0
    assert len(done["erased_later"][PERSON]) == 5


@pytest.mark.parametrize("kind", ["entity", "document"])
async def test_a_record_that_the_run_emptied_and_was_issued_later_is_somebody_elses(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Nothing in such a run names a person, so only the ids of the kept records count."""
    kept_person = await _person(world, "PRS-1")
    draft = await _person(world, "PRS-2", issued=False)
    for person in (kept_person, draft):
        about = {} if kind == "entity" else {"document_id": str(person)}
        await _run(world, kind=kind, **about)
    await world["admin"].execute(
        "UPDATE t71.person SET email = 'otto@example.com', docstatus = 1 WHERE id = $1", draft
    )

    day(date(2031, 1, 1))
    erased = (await _daily_job(world, monkeypatch))["records_erased"]

    assert (await _state(world, kept_person))["email"] is None
    assert (await _state(world, draft))["email"] == "otto@example.com"
    # Both runs on the record type kept the first person.
    assert erased == (2 if kind == "entity" else 1)


@pytest.mark.parametrize(
    ("during", "trouble"),
    [("plan", "cut"), ("plan", "fill"), ("erase_part", "cut"), ("erase_part", "fill")],
)
async def test_a_lost_database_ends_the_job_and_blames_no_record(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    during: str,
    trouble: str,
) -> None:
    """With the worker's own context: it takes this as no failed attempt, and tries again."""
    for n in range(8):
        await _person(world, f"PRS-{n}")
    await _run(world, kind="entity")
    day(date(2031, 1, 1))
    monkeypatch.setattr(kept, "PORTION", 4)
    monkeypatch.setattr("erp_core.storage.get_s3_client", lambda settings: world["files"])
    real, calls = getattr(kept, during), []

    async with (
        database_proxy(ADMIN_DSN) as proxy,
        open_pool(proxy.dsn, max_size=1) as pool,
    ):

        async def loses_it(*args: Any) -> Any:
            calls.append(args)
            getattr(proxy, trouble)()
            return await real(*args)

        monkeypatch.setattr(kept, during, loses_it)
        context = DetachedContext(tenant_id=world["tenant_id"], event_id=None, engine_pool=pool)
        with pytest.raises(DatabaseAwayError):
            await compliance_jobs.erase_kept_records(context)
        assert len(calls) == 1

        monkeypatch.setattr(kept, during, real)
        await proxy.open()
        done = await compliance_jobs.erase_kept_records(context)
    assert done == {"records_erased": 8, "runs_failed": 0}


@pytest.mark.parametrize("transaction", [2, 3])
async def test_no_free_connection_ends_the_job(
    world: dict[str, Any],
    day: Callable[[date], None],
    caplog: pytest.LogCaptureFixture,
    transaction: int,
) -> None:
    """The second transaction looks for what is due, the third erases it."""
    await _person(world, "PRS-1")
    await _run(world, kind="entity")
    day(date(2031, 1, 1))
    asked = []

    @asynccontextmanager
    async def few() -> AsyncIterator[Any]:
        asked.append(1)
        if len(asked) == transaction:
            raise NoFreeConnectionError("no database connection within 30s")
        async with world["admin"].transaction():
            yield SimpleNamespace(connection=world["admin"], tenant_id=str(world["tenant_id"]))

    with pytest.raises(NoFreeConnectionError):
        await compliance_jobs.erase_kept_records(
            SimpleNamespace(transaction=few, tenant_id=str(world["tenant_id"]))
        )
    assert len(asked) == transaction
    assert "for now" not in caplog.text  # no record is blamed


@pytest.mark.parametrize(
    ("value", "says_whose"),
    [
        *((value, True) for value in ("Eva", "12345678-1-42", "Új u. 1", "Иванов", "王伟", "No")),
        *((value, False) for value in (None, "", "  ", "-", " - . ", "0", "000-00", "xxx")),
        *((value, False) for value in ("N/A", "n. a.", "None", "UNKNOWN", "nincs", "Nincs adat")),
        *((value, False) for value in ("ismeretlen", "Nem ismert", "[redacted]")),
    ],
)
def test_what_only_fills_a_field_says_nothing(value: str | None, says_whose: bool) -> None:
    assert linked.tells(value) is says_whose


async def test_two_jobs_at_once_erase_and_count_each_record_once(
    world: dict[str, Any], day: Callable[[date], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(3):
        await _person(world, f"PRS-{n}")
    await _run(world, kind="entity")
    day(date(2031, 1, 1))
    real, both = kept.plan, asyncio.Barrier(2)

    async def plan_together(*args: Any) -> kept.Plan:
        planned = await real(*args)
        await both.wait()
        return planned

    monkeypatch.setattr(kept, "plan", plan_together)
    second = await asyncpg.connect(ADMIN_DSN)
    try:
        outcomes = await asyncio.gather(
            _daily_job(world, monkeypatch),
            _daily_job(world | {"admin": second}, monkeypatch),
        )
    finally:
        await second.close()

    assert sorted(outcome["records_erased"] for outcome in outcomes) == [0, 3]
    assert [outcome["runs_failed"] for outcome in outcomes] == [0, 0]
    assert (
        await world["admin"].fetchval(
            "SELECT sum(rows_affected) FROM compliance.anonymization_log WHERE tenant_id = $1",
            world["tenant_id"],
        )
        == 6
    )


async def test_an_error_while_looking_for_what_is_due_is_logged_without_its_text(
    world: dict[str, Any],
    day: Callable[[date], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _person(world, "PRS-1")
    run = await _run(world, kind="entity")
    day(date(2031, 1, 1))

    async def breaks(*args: Any) -> Any:
        raise RuntimeError("now@example.com is broken")

    monkeypatch.setattr(kept, "plan", breaks)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 0, "runs_failed": 1}
    assert run["preview"]["id"] in caplog.text
    assert "example.com" not in caplog.text


async def test_the_job_starts_no_portion_when_the_time_is_up(
    world: dict[str, Any], day: Callable[[date], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    person = await _person(world, "PRS-1")
    await _run(world, kind="entity")
    day(date(2031, 1, 1))
    monkeypatch.setattr(compliance_jobs, "ERASE_TIMEOUT", 0.0)

    assert await _daily_job(world, monkeypatch) == {"records_erased": 0, "runs_failed": 0}
    assert (await _state(world, person))["email"] == "now@example.com"
