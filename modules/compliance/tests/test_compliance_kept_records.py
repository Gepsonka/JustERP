"""Records that a run has to leave as they were issued (issue #527).

The scratch module keeps persons here: ``_Copies`` stands for what a module such
as Invoicing offers. The Invoicing suite has the same with real invoices.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable, Collection
from datetime import UTC, date, datetime, tzinfo
from types import SimpleNamespace
from typing import Any, ClassVar
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from compliance_testkit import ADMIN_DSN, FakeS3, app_for, request, storage_key_for
from erp_compliance import anonymize, copies, kept
from erp_compliance import jobs as compliance_jobs
from erp_core import time_zones

pytestmark = pytest.mark.db

PERSON = "t71.Person"
NOTE = "t71.Note"
LAST_DAY = date(2030, 12, 31)


class _Copies:
    """Every submitted person is kept; notes name a person in a second way too."""

    links: ClassVar = {PERSON: ((NOTE, "person"),)}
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
    return await compliance_jobs.erase_kept_records(
        SimpleNamespace(connection=world["admin"], tenant_id=str(world["tenant_id"]))
    )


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


async def test_one_failing_run_does_not_hold_up_the_others(
    world: dict[str, Any], day: Callable[[date], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _person(world, "PRS-1"), await _person(world, "PRS-2")
    for person in (first, second):
        await _run(world, kind="document", document_id=str(person))
    day(date(2031, 1, 1))
    real = anonymize.erase

    async def fails_for_the_first(engine: Any, run_id: Any, due: Any, *args: Any, **kw: Any) -> Any:
        if first in due[PERSON]:
            raise RuntimeError("broken")
        return await real(engine, run_id, due, *args, **kw)

    monkeypatch.setattr(anonymize, "erase", fails_for_the_first)
    assert await _daily_job(world, monkeypatch) == {"records_erased": 1, "runs_failed": 1}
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
