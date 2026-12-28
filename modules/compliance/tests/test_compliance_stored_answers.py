"""Nothing of an anonymized person stays in the answers kept for repeated requests (issue #550)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from compliance_testkit import (
    ADMIN_DSN,
    EMAIL,
    NOTE_TEXT,
    PERSON_PATH,
    PHONE,
    SSN,
    FakeS3,
    Sent,
    anonymize,
    app_for,
    execute,
    person,
    places_of,
    previewed,
    request,
)
from erp_core.testing.locks import hold_rows

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    yield connection
    await connection.close()


@pytest.fixture
def app(seed: dict[str, Any]) -> Any:
    return app_for(seed["tenant_a"], FakeS3())


class Story:
    """A person who was created, changed, submitted, commented on and part of a bulk create."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.sent: dict[str, Sent] = {}

    async def _first(self, name: str, path: str, body: dict[str, Any]) -> Any:
        self.sent[name] = Sent(self.app, path, body)
        return await self.sent[name].first()

    async def tell(self) -> None:
        made = await self._first("create", PERSON_PATH, person(lines=[{"label": "id", "ssn": SSN}]))
        self.path = f"{PERSON_PATH}/{made['id']}"
        change = {"id": made["id"], "version": made["version"], "phone": PHONE + "-1"}
        changed = await self._first(
            "change", PERSON_PATH + "/bulk", {"mode": "update", "items": [change]}
        )
        version = changed["items"][0]["version"]
        await self._first("submit", self.path + "/actions/submit", {"version": version})
        await self._first("comment", self.path + "/comments", {"body": NOTE_TEXT})
        other = person(full_name="Another", email=None, phone="1")
        several = await self._first(
            "bulk", PERSON_PATH + "/bulk", {"mode": "create", "items": [person(), other]}
        )
        self.person = str(made["id"])
        self.in_bulk, self.bystander = (str(item["id"]) for item in several["items"])


async def test_no_erased_value_is_left_anywhere(admin: asyncpg.Connection, app: Any) -> None:
    story = Story(app)
    await story.tell()
    before = await places_of(admin, EMAIL, PHONE, SSN)
    assert {
        "core.idempotency_key.response_body",
        "audit.change_log.diff",
        "t71.person.email",
        "t71.line.ssn",
    } <= before
    assert "core.idempotency_key.response_body" in await places_of(admin, NOTE_TEXT)

    await anonymize(app, "t71.Person", story.person)
    await anonymize(app, "t71.Person", story.in_bulk)

    assert await places_of(admin, EMAIL, PHONE, SSN) == set()
    # The text of a comment is not erased, but the copy in the answer is.
    assert await places_of(admin, NOTE_TEXT) == {"core.comment.body", "audit.change_log.diff"}
    # A hash of a short request can be tried out, so it is gone as well.
    assert await admin.fetchval("SELECT count(fingerprint) FROM core.idempotency_key") == 0


async def test_a_repeated_request_is_not_done_again_and_leads_to_the_record(
    seed: dict[str, Any], admin: asyncpg.Connection, app: Any
) -> None:
    story = Story(app)
    await story.tell()
    await anonymize(app, "t71.Person", story.person)
    await anonymize(app, "t71.Person", story.in_bulk)
    count = "SELECT (SELECT count(*) FROM t71.person), (SELECT count(*) FROM core.comment)"
    before = tuple(await admin.fetchrow(count))

    subject = [{"entity": "t71.Person", "id": story.person}]
    for name in ("create", "change", "submit", "comment"):
        assert await story.sent[name].gone() == subject, name
    held = {record["id"] for record in await story.sent["bulk"].gone()}
    assert held == {story.in_bulk, story.bystander}
    assert tuple(await admin.fetchrow(count)) == before

    # Also with other content: nobody can tell any more whether it was the same.
    story.sent["create"].body = person(full_name="Somebody else")
    assert await story.sent["create"].gone() == subject

    # The checks of a read come first, as for an answer that is kept.
    stranger = Sent(app_for(seed["tenant_a"], FakeS3(), roles=("Visitor",)), PERSON_PATH, person())
    stranger.key = story.sent["create"].key
    assert (await stranger.send()).status_code == 403


async def test_answers_without_the_person_are_given_again(app: Any) -> None:
    unrelated = Sent(app, PERSON_PATH, person(full_name="Unrelated"))
    answer = await unrelated.first()
    story = Story(app)
    await story.tell()
    await anonymize(app, "t71.Person", story.person)
    again = await unrelated.send()
    assert (again.status_code, again.json()) == (201, answer)


async def test_the_answers_of_everybody_go(
    seed: dict[str, Any], admin: asyncpg.Connection, app: Any
) -> None:
    """A service account, say, whose program made the record that an administrator anonymizes."""
    somebody = {**seed["visitor_a"], "roles": ["Tenant Admin"]}
    sent = Sent(app_for(somebody, FakeS3()), PERSON_PATH, person())
    made = await sent.first()
    await anonymize(app, "t71.Person", made["id"])
    assert await places_of(admin, EMAIL) == set()
    await sent.gone()


async def test_a_run_over_rows_empties_the_answers_with_their_document(
    admin: asyncpg.Connection, app: Any
) -> None:
    sent = Sent(app, PERSON_PATH, person(lines=[{"label": "id", "ssn": SSN}]))
    await sent.first()
    scope = {"kind": "entity", "entity": "t71.Line"}
    done = await execute(app, await previewed(app, scope), scope)
    assert done.status_code == 200, done.text
    assert "core.idempotency_key.response_body" not in await places_of(admin, SSN)
    await sent.gone()


@pytest.mark.parametrize("docstatus", [0, 1, 2])
async def test_a_form_opened_before_a_run_over_rows_cannot_save_them_back(
    admin: asyncpg.Connection, app: Any, docstatus: int
) -> None:
    """The run changes only the rows, but the document must count as changed too."""
    sent = Sent(app, PERSON_PATH, person(lines=[{"label": "id", "ssn": SSN}]))
    opened = await sent.first()
    path = f"{PERSON_PATH}/{opened['id']}"
    await admin.execute(
        "UPDATE t71.person SET docstatus = $2 WHERE id = $1", uuid.UUID(opened["id"]), docstatus
    )
    scope = {"kind": "entity", "entity": "t71.Line"}
    done = await execute(app, await previewed(app, scope), scope)
    assert done.status_code == 200, done.text

    stored = (await request(app, "GET", path)).json()
    assert stored["version"] == opened["version"] + 1
    form = {"version": opened["version"], "full_name": "Typed", "lines": opened["lines"]}
    saved = await request(app, "PATCH", path, json=form)
    assert saved.status_code in ({409} if docstatus == 0 else {400, 409}), saved.text
    assert await admin.fetchval("SELECT count(*) FROM t71.line WHERE ssn = $1", SSN) == 0


async def test_messages_about_failed_items_go_with_every_run(app: Any) -> None:
    """They may quote anybody, so no run can tell that they do not."""
    items = [person(full_name="Fine"), {"full_name": "No status", "status": "Unknown"}]
    partly = Sent(app, PERSON_PATH + "/bulk?atomic=false", {"mode": "create", "items": items})
    assert len((await partly.first())["errors"]) == 1
    story = Story(app)
    await story.tell()
    await anonymize(app, "t71.Person", story.person)
    assert len(await partly.gone()) == 1


async def test_a_run_that_fails_leaves_the_answers(
    app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from erp_compliance import tables

    sent = Sent(app, PERSON_PATH, person())
    made = await sent.first()
    scope = {"kind": "document", "entity": "t71.Person", "document_id": made["id"]}
    run = await previewed(app, scope)

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("no more disk space")

    monkeypatch.setattr(tables, "finish_run", broken)
    with pytest.raises(RuntimeError, match="disk space"):
        await execute(app, run, scope)
    again = await sent.send()
    assert (again.status_code, again.json()) == (201, made)


async def test_a_request_that_overlaps_a_run_keeps_no_answer(
    seed: dict[str, Any], admin: asyncpg.Connection, app: Any
) -> None:
    """It may have read the record before the run and answers after it."""
    made = await Sent(app, PERSON_PATH, person()).first()
    comments = f"{PERSON_PATH}/{made['id']}/comments"
    await Sent(app, comments, {"body": "the first one makes the counter"}).first()
    late = Sent(app, comments, {"body": NOTE_TEXT})
    async with hold_rows(
        ADMIN_DSN,
        "SELECT 1 FROM core.naming_counter"
        " WHERE tenant_id = $1 AND series_key LIKE 'COMM%' FOR UPDATE",
        seed["tenant_a"]["tenant_id"],
    ) as queue:
        sending = asyncio.create_task(late.first())
        await queue.waiting(1)
        await anonymize(app, "t71.Person", made["id"])
    assert (await sending)["body"] == NOTE_TEXT
    assert "core.idempotency_key.response_body" not in await places_of(admin, NOTE_TEXT)
    assert await late.gone() == [{"entity": "t71.Person", "id": made["id"]}]


async def test_nobody_waits_for_a_run_to_store_an_answer(
    seed: dict[str, Any], admin: asyncpg.Connection, app: Any
) -> None:
    first = Sent(app, PERSON_PATH, person())
    made = await first.first()
    scope = {"kind": "document", "entity": "t71.Person", "document_id": made["id"]}
    run = await previewed(app, scope)
    meanwhile = Sent(app, PERSON_PATH, person(full_name="Meanwhile"))
    async with hold_rows(
        ADMIN_DSN, "SELECT 1 FROM core.idempotency_key WHERE key = $1 FOR UPDATE", first.key
    ) as queue:
        # The run has erased everything and is at the answers.
        executing = asyncio.create_task(execute(app, run, scope))
        await queue.waiting(1)
        async with asyncio.timeout(20):
            other = await meanwhile.first()
    assert (await executing).status_code == 200
    assert await meanwhile.gone() == [{"entity": "t71.Person", "id": other["id"]}]
