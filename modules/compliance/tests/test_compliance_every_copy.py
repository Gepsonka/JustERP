"""An anonymization reaches every copy that the worker and the modules made (issue #568).

The person of the story has everything that copies a record: a webhook that sends every
change, a mention in a comment, an email, an error that quotes them, a label waiting to
be printed, and a colleague's saved filter. The events run through the real dispatcher
and the real handlers.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from uuid import UUID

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
    _add_user,
    _enable,
    anonymize,
    app_for,
    at_most,
    execute,
    person,
    places_of,
    previewed,
    request,
)
from cryptography.fernet import Fernet
from erp_core.events import EventHandlerRegistry, WorkerEvent, on_event
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import RegistrationResult, register_modules
from erp_core.registries import module_entries, publish_registries
from erp_labels.jobs import insert_job
from erp_notifications.service import notify
from erp_webhooks.config import get_webhook_settings
from erp_worker.dispatcher import dispatch_batch
from erp_worker.runner import HandlerContext, process_message

pytestmark = pytest.mark.db

QUEUES = ("events", "default", "webhooks", "notifications", "labels", "printing", "reporting")
ERASED = (EMAIL, PHONE, SSN)


class _Echo(BaseHTTPRequestHandler):
    """A receiver whose answer quotes what it got. ``failing`` ones are tried again."""

    failing = False

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append(body.decode())  # type: ignore[attr-defined]
        self.send_response(500 if self.failing else 200)
        self.end_headers()
        self.wfile.write(body[:1000])

    def log_message(self, *_: Any) -> None:
        """Keep the output of the tests clean."""


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    server = HTTPServer(("127.0.0.1", 0), _Echo)
    server.received = []  # type: ignore[attr-defined]
    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HTTP", "true")
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HOSTS", "127.0.0.1")
    get_webhook_settings.cache_clear()
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()
    get_webhook_settings.cache_clear()


async def _quote(event: WorkerEvent, ctx: HandlerContext) -> None:
    """A handler with a bug: its error quotes the record."""
    if event.payload:
        raise RuntimeError(f"cannot use {json.dumps(event.payload)}")


async def _registries() -> RegistrationResult:
    """What a worker with every module of this checkout runs."""
    handlers = EventHandlerRegistry()
    on_event("t71.Person.created", retries=1, registry=handlers)(_quote)
    result = await register_modules(
        module_entries(discover_modules()), event_handler_registry=handlers
    )
    publish_registries(result)
    return result


class Worker:
    """Runs everything the tenant has waiting, without pauses between attempts."""

    def __init__(
        self,
        admin: asyncpg.Connection,
        pool: asyncpg.Pool,
        registries: RegistrationResult,
        tenant_id: UUID,
    ) -> None:
        self.admin, self.pool, self.registries, self.tenant_id = admin, pool, registries, tenant_id

    async def waiting(self) -> list[tuple[str, asyncpg.Record]]:
        found = []
        for queue in QUEUES:
            if await self.admin.fetchval("SELECT to_regclass($1)", f"queue.q_{queue}") is None:
                continue
            rows = await self.admin.fetch(
                f"SELECT msg_id, message FROM queue.q_{queue}"  # noqa: S608 fixed names
                " WHERE message ->> 'tenant_id' = $1 ORDER BY msg_id",
                str(self.tenant_id),
            )
            found += [(queue, row) for row in rows]
        return found

    async def work(self) -> None:
        for _ in range(30):
            await dispatch_batch(self.admin, tenant_ids=[self.tenant_id])
            messages = await self.waiting()
            if not messages:
                return
            for queue, row in messages:
                await process_message(
                    self.admin,
                    self.pool,
                    queue=queue,
                    queue_msg_id=row["msg_id"],
                    body=json.loads(row["message"]),
                    handlers=self.registries.event_handlers,
                    jobs=self.registries.jobs_registry,
                )
        raise AssertionError("the work does not end")


class World:
    """A tenant with a person of whom there are all kinds of copies."""

    def __init__(
        self,
        admin: asyncpg.Connection,
        member: dict[str, Any],
        colleague: dict[str, Any],
        worker: Worker,
        receiver: Any,
    ) -> None:
        self.admin, self.worker, self.receiver = admin, worker, receiver
        self.member, self.colleague = member, colleague
        self.tenant_id: UUID = self.member["tenant_id"]
        self.app = app_for(self.member, FakeS3())

    async def subscribe(self) -> None:
        subscription = {
            "title": "Everything",
            "target_url": f"http://127.0.0.1:{self.receiver.server_port}/",
            "event_types": ["t71.Person.created", "t71.Person.updated"],
        }
        made = await request(self.app, "POST", "/api/v1/webhooks/subscriptions", json=subscription)
        assert made.status_code == 201, made.text

    async def meet(self) -> UUID:
        """Make the person, with a comment that mentions a colleague."""
        body = person(lines=[{"label": "id", "ssn": SSN}])
        made = await Sent(self.app, PERSON_PATH, body).first()
        path = f"{PERSON_PATH}/{made['id']}"
        changed = await request(
            self.app, "PATCH", path, json={"version": made["version"], "phone": PHONE + "-1"}
        )
        assert changed.status_code == 200, changed.text
        colleague = str(self.colleague["user_id"])
        await Sent(
            self.app, path + "/comments", {"body": NOTE_TEXT, "mentions": [colleague]}
        ).first()
        return UUID(made["id"])

    async def write_about(self, person_id: UUID) -> None:
        """An email that waits, a label that waits, and a saved filter."""
        async with self.admin.transaction():
            await notify(
                self.admin,
                tenant_id=self.tenant_id,
                template="comment_mentioned",
                context={"commenter": EMAIL, "document_label": "Person", "excerpt": PHONE},
                user=self.colleague["user_id"],
                channels=["in_app", "email"],
                link_entity="t71.Person",
                link_id=person_id,
            )
            await insert_job(
                self.admin,
                tenant_id=self.tenant_id,
                user_id=self.member["user_id"],
                values={
                    "entity_key": "t71.Person",
                    "document_ids": [person_id],
                    "sources": {},
                    "template_key": "t",
                    "template_title": "T",
                    "stock_title": "S",
                    "format": "pdf",
                    "label_count": 1,
                    "pinned": {"labels": [{"text": EMAIL}]},
                },
            )
        await self.save_filters(
            {"name": "Mine", "filter": {"field": "email", "op": "=", "value": EMAIL}},
            {"name": "New", "filter": {"field": "status", "op": "=", "value": "New"}},
        )

    async def save_filters(self, *filters: dict[str, Any], entity: str = "t71.Person") -> None:
        saved = await request(
            app_for(self.colleague, FakeS3()),
            "PUT",
            f"/api/v1/meta/{entity}/views/list/preferences",
            json={"saved_filters": filters},
        )
        assert saved.status_code == 200, saved.text

    async def filter_names(self) -> list[str]:
        settings = json.loads(
            await self.admin.fetchval(
                "SELECT settings FROM core.user_view_settings WHERE tenant_id = $1",
                self.tenant_id,
            )
        )
        return [saved["name"] for saved in settings["saved_filters"]]


@pytest_asyncio.fixture
async def world(seed: dict[str, Any], receiver: Any) -> AsyncIterator[World]:
    admin = await asyncpg.connect(ADMIN_DSN)
    pool = await asyncpg.create_pool(ADMIN_DSN, min_size=1, max_size=3, statement_cache_size=0)
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(admin, tenant_id, "webhooks", "notifications", "labels")
    try:
        colleague = await _add_user(admin, tenant_id, "colleague", "Sales User")
        worker = Worker(admin, pool, await _registries(), tenant_id)
        yield World(admin, seed["tenant_a"], colleague, worker, receiver)
    finally:
        for table in (
            "webhooks.delivery_log",
            "webhooks.webhook_secret",
            "webhooks.webhook_subscription",
            "notifications.notification_email",
            "notifications.notification",
            "labels.print_job",
            "core.user_view_settings",
            "core.comment",
            "events.dead_letters",
            "events.handler_deliveries",
        ):
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608 fixed names
        for queue in QUEUES:
            for prefix in ("q", "a"):
                with suppress(asyncpg.UndefinedTableError):
                    await admin.execute(
                        f"DELETE FROM queue.{prefix}_{queue} WHERE message ->> 'tenant_id' = $1",  # noqa: S608 fixed names
                        str(tenant_id),
                    )
        await pool.close()
        await admin.close()


async def test_no_copy_of_an_anonymized_person_is_left(world: World) -> None:
    await world.subscribe()
    subject = await world.meet()
    await world.worker.work()
    await world.write_about(subject)

    before = await places_of(world.admin, *ERASED)
    assert before >= {
        "events.outbox.payload",
        "events.dead_letters.last_error",
        "webhooks.delivery_log.payload",
        "webhooks.delivery_log.last_response",
        "notifications.notification.body_text",
        "notifications.notification_email.body_text",
        "labels.print_job.pinned",
        "core.user_view_settings.settings",
    }
    # Not even the archives of the queue: a message only names the event.
    assert not {place for place in before if place.startswith("queue.")}
    assert "notifications.notification.body_text" in await places_of(world.admin, NOTE_TEXT)

    await anonymize(world.app, "t71.Person", str(subject))
    assert await places_of(world.admin, *ERASED) == set()
    assert await places_of(world.admin, NOTE_TEXT) == {"core.comment.body", "audit.change_log.diff"}

    # And it stays that way when the worker does what still waited.
    received = len(world.receiver.received)
    await world.worker.work()
    assert await places_of(world.admin, *ERASED) == set()
    assert not any(value in body for body in world.receiver.received[received:] for value in ERASED)


async def test_events_that_waited_during_the_anonymization_bring_nothing_back(
    world: World,
) -> None:
    """The worker was down: every event is handled only after the run."""
    await world.subscribe()
    subject = await world.meet()
    await anonymize(world.app, "t71.Person", str(subject))
    await world.worker.work()
    assert await places_of(world.admin, *ERASED) == set()
    assert not any(value in body for body in world.receiver.received for value in ERASED)
    # What happened to the events can still be seen.
    states = await world.admin.fetch(
        "SELECT status, emptied_at FROM webhooks.delivery_log WHERE tenant_id = $1",
        world.tenant_id,
    )
    assert {(row["status"], row["emptied_at"] is None) for row in states} >= {("dead", False)}


async def test_a_run_leaves_the_copies_of_other_records_and_tenants(
    world: World, seed: dict[str, Any]
) -> None:
    await world.subscribe()
    subject = await world.meet()
    other = await Sent(world.app, PERSON_PATH, person(email="other@example.com")).first()
    elsewhere = app_for(seed["tenant_b"], FakeS3())
    await Sent(elsewhere, PERSON_PATH, person(phone="+36-1-other")).first()
    await world.worker.work()
    await anonymize(world.app, "t71.Person", str(subject))
    kept = await places_of(world.admin, "other@example.com")
    assert {"events.outbox.payload", "webhooks.delivery_log.payload"} <= kept
    assert "events.outbox.payload" in await places_of(world.admin, "+36-1-other")
    assert other["id"]


def where(field: str, op: str, value: Any) -> dict[str, Any]:
    return {"field": field, "op": op, "value": value}


NEW = where("status", "=", "New")

#: A person with a colleague of the same surname in the same town.
ANNA = {
    "full_name": "Somebody",
    "status": "New",
    "email": "anna.kovacs@example.com",
    "phone": "+36 30 555 0199",
    "nickname": "Bluebird",
    "given": "Kovács Anna Mária",
    "town": "Szeged",
    "born": "1990-04-05",
    "income": 1250,
}
MARIA = {
    "full_name": "Somebody",
    "status": "New",
    "email": "maria.szabo@example.com",
    "phone": "+36 70 444 0199",
    "nickname": "Heron",
    "given": "Szabó Mária",
    "town": "Pécs",
    "born": "1970-01-01",
    "income": 700,
}
BELA = {
    "full_name": "Somebody",
    "status": "New",
    "email": "bela.kovacs@example.com",
    "phone": "+36 30 555 0100",
    "nickname": "Robin",
    "given": "Kovács Béla",
    "town": "Szeged",
    "born": "1985-01-01",
    "income": 5000,
}


@pytest_asyncio.fixture
async def anna(world: World) -> UUID:
    """Anna, who had another name, with personal custom fields of every kind; two others.

    Mária's number ends like Anna's, so that the end alone leads to nobody. The values
    that Anna had before are in the history only.
    """
    for name, kind in (
        ("nickname", "data"),
        ("given", "data"),
        ("town", "data"),
        ("born", "date"),
        ("income", "decimal"),
    ):
        made = await request(
            world.app,
            "POST",
            "/api/v1/meta/t71.Person/custom-fields",
            json={"name": name, "label": name, "type": kind, "personal_data": True},
        )
        assert made.status_code in {200, 201}, made.text
    await Sent(world.app, PERSON_PATH, BELA).first()
    await Sent(world.app, PERSON_PATH, MARIA).first()
    before = {
        "email": "anna.nagy@example.com",
        "phone": "+36 20 6120-7799, +36 30 555 0100",  # the second is Béla's too
        "given": "Erdős Szabó Anna",
    }
    made = await Sent(world.app, PERSON_PATH, {**ANNA, **before}).first()
    changed = await request(
        world.app,
        "PATCH",
        f"{PERSON_PATH}/{made['id']}",
        json={"version": made["version"], **{name: ANNA[name] for name in before}},
    )
    assert changed.status_code == 200, changed.text
    return UUID(made["id"])


@pytest.mark.parametrize(
    ("name", "condition", "stays"),
    [
        # What the list finds by, however much of the value it is.
        ("Exact", where("nickname", "=", "Bluebird"), False),
        ("Any case", where("nickname", "=", "bluebird"), False),
        ("In a list", where("email", "in", ["x@y.example", "anna.kovacs@example.com"]), False),
        ("Two words", where("given", "like", "%Kovács Anna%"), False),
        ("Two others", where("given", "like", "%Anna Mária%"), False),
        ("A beginning", where("given", "like", "Kovács A%"), False),
        ("Of an email", where("email", "like", "anna.kovacs%"), False),
        ("Of a number", where("phone", "like", "%555 0199"), False),
        ("One letter", where("nickname", "like", "Bl_ebird"), False),
        ("Nested", {"or": [NEW, {"and": [NEW, where("nickname", "=", "Bluebird")]}]}, False),
        ("Left out", where("nickname", "!=", "Bluebird"), False),
        ("Not in", where("nickname", "not_in", ["Robin", "Bluebird"]), False),
        ("Limit", where("born", ">=", "1990-04-05"), False),
        ("Only Anna", where("born", "between", ["1990-01-01", "1990-12-31"]), False),
        ("Amount", where("income", "=", "1250.00"), False),
        # Each part fits Béla or somebody else too, both together only Anna.
        ("Both", {"and": [where("given", "like", "Kovács%"), where("phone", "like", "%9")]}, False),
        # What finds nobody, but shows Anna: a part of a value, or written in another way.
        ("Without the third", where("given", "=", "Kovács Anna"), False),
        ("No accents", where("given", "like", "%erdos%"), False),
        ("Digits only", where("phone", "=", "+36305550199"), False),
        ("From inside", where("phone", "like", "%0630 555 0199%"), False),
        ("Turned around", where("given", "=", "Anna Kovács"), False),
        # What Anna was called before.
        ("Old mail", where("email", "=", "anna.nagy@example.com"), False),
        ("Old number", where("phone", "like", "%6120-7799%"), False),
        ("Old name", where("given", "=", "Erdős Szabó Anna"), False),
        ("Old beginning", where("given", "like", "Erd%"), False),
        (
            "Old, in two",
            {"and": [where("given", "like", "%Szabó%"), where("town", "=", "Szeged")]},
            False,
        ),
        # What leads to others as well, or to nobody.
        ("First name of two", where("given", "=", "Mária"), True),
        ("Someone else", where("given", "=", "Kovács Péter"), True),
        ("Number of two", where("phone", "=", "+36305550100"), True),
        ("Domain", where("email", "like", "%@example.com"), True),
        ("Shared town", where("town", "=", "Szeged"), True),
        ("Surname", where("given", "like", "Kovács%"), True),
        ("Another", where("nickname", "=", "Robin"), True),
        ("Part of a word", where("nickname", "=", "Blue"), True),
        ("Nobody", where("nickname", "=", "Woodpecker"), True),
        ("Has one", where("nickname", "is_null", False), True),
        ("Not personal", where("full_name", "=", "Bluebird"), True),
        (
            "Either",
            {"or": [where("given", "like", "Kovács%"), where("born", ">", "1980-01-01")]},
            True,
        ),
        # Names, by whole words.
        ("Kovács Anna", NEW, False),
        ("ANNA's open ones", NEW, False),
        ("Call +36 30 555 0199", NEW, False),
        ("Over 1250", NEW, False),
        ("+36305550199", NEW, False),
        ("Kovacs Anna", NEW, False),
        ("Erdos, before the wedding", NEW, False),
        ("Kovács", NEW, True),
        ("Annual contracts", NEW, True),
        ("Blue ones", NEW, True),
        ("Planned", NEW, True),
        ("Top 5 people of 1990", NEW, True),
        ("Example customers", NEW, True),
    ],
)
async def test_a_saved_filter_goes_with_the_person_it_leads_to(
    world: World, anna: UUID, name: str, condition: dict[str, Any], stays: bool
) -> None:
    await world.save_filters({"name": name, "filter": condition}, {"name": "Kept", "filter": NEW})
    scope = {"kind": "subject", "entity": "t71.Person", "document_id": str(anna)}
    done = await execute(world.app, await previewed(world.app, scope), scope)
    assert done.status_code == 200, done.text
    assert await world.filter_names() == ([name, "Kept"] if stays else ["Kept"])
    assert done.json()["result"]["saved_filters_deleted"] == (0 if stays else 1)


@pytest.mark.parametrize(
    ("condition", "stays"),
    [
        (where("email", "like", "%" * 24 + "q"), True),
        (where("email", "like", "%_" * 20 + "q"), True),
        (where("email", "like", "%" * 24 + "@%"), True),
        (where("email", "like", "%" * 24 + "a%n%a%.%n%a%g%y%@%"), False),
        (where("given", "=", "x " * 2_000), True),
        # A wide backslash becomes a plain one when accents and forms are left out.
        (where("given", "like", "%\uff3c"), True),
    ],
)
async def test_no_filter_keeps_the_process_busy(
    world: World, anna: UUID, condition: dict[str, Any], stays: bool
) -> None:
    await world.save_filters({"name": "Slow", "filter": condition})
    with at_most(30):
        await anonymize(world.app, "t71.Person", str(anna))
    assert await world.filter_names() == (["Slow"] if stays else [])


async def test_a_short_name_counts_as_a_whole_word(world: World, anna: UUID) -> None:
    """Also between other words, and with letters that are no accents for Unicode."""
    person = {**ANNA, "email": "x@example.com", "phone": "", "town": "Vác"}
    chosen = {**person, "nickname": "李伟", "given": "Łukasz Øster", "town": "Li"}
    await Sent(world.app, PERSON_PATH, {**person, "nickname": "Oliver", "given": "Lime"}).first()
    made = await Sent(world.app, PERSON_PATH, chosen).first()
    gone = ["Li's orders", "orders of Li", "Li, Oliver", "李伟 orders", "Lukasz", "Calls to oster"]
    kept = ["Oliver", "Lime", "Lista", "Top 5"]
    await world.save_filters(*({"name": name, "filter": NEW} for name in [*gone, *kept]))
    await anonymize(world.app, "t71.Person", made["id"])
    assert await world.filter_names() == kept


async def test_a_deleted_record_does_not_keep_a_filter(world: World, anna: UUID) -> None:
    """The list does not find it either: it can be a second record of the same person."""
    twin = await Sent(world.app, PERSON_PATH, ANNA).first()
    await world.admin.execute(
        "UPDATE t71.person SET docstatus = 2, deleted_at = now() WHERE id = $1", UUID(twin["id"])
    )
    await world.save_filters({"name": "Mine", "filter": where("nickname", "=", "Bluebird")})
    await anonymize(world.app, "t71.Person", str(anna))
    assert await world.filter_names() == []
