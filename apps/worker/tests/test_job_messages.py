"""The one shape of a job message, and every job against it (issue #598).

A message that does not fit its function is not seen where it is sent: the
worker fails it later, again and again. So every job is sent here the way the
product sends it, and its arguments are tried against the function.
"""

from __future__ import annotations

import importlib
import inspect
import uuid
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from erp_core import queue as job_queue
from erp_core.custom_entities import upkeep
from erp_core.jobs import JobRegistry, ScheduleRegistry, discover_jobs, get_jobs
from erp_core.kernel import session_end
from erp_core.metadata import custom_fields
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import register_modules
from erp_core.registries import module_entries
from erp_worker import custom_entities as _custom_entities  # noqa: F401  registers its job
from erp_worker import custom_fields as custom_field_jobs
from erp_worker import sessions as _sessions  # noqa: F401  registers its job

TENANT = uuid.uuid4()
RECORD = uuid.uuid4()
#: Sending only hands the connection on to ``queue.send``, which is replaced here.
NO_DATABASE: Any = object()


def _module(name: str) -> Any:
    return importlib.import_module(name)


async def _clear_values() -> None:
    await custom_fields.continue_clearing(
        NO_DATABASE,
        tenant_id=TENANT,
        entity_key="t598.Item",
        name="grade",
        actor=RECORD,
        after=RECORD,
    )


async def _fill_copies() -> None:
    await upkeep.queue_fill(NO_DATABASE, tenant_id=TENANT, entity_id=RECORD, after=RECORD)


async def _drop_index() -> None:
    field = custom_fields._Name(NO_DATABASE, TENANT, "t598.Item", "grade")
    await field.enqueue(custom_fields.DROP_INDEX_JOB)


async def _fetch_now() -> None:
    ctx = SimpleNamespace(
        engine=SimpleNamespace(tx=SimpleNamespace(connection=NO_DATABASE)), tenant_id=TENANT
    )
    await _module("erp_exchange_rates.hooks").queue_fetch({"name": "F-1"}, ctx)


async def _send_email() -> None:
    await _module("erp_notifications.queue").queue_email(
        NO_DATABASE, tenant_id=TENANT, email_id=RECORD
    )


async def _end_sessions() -> None:
    await session_end.send_end_sessions(NO_DATABASE, tenant_id=TENANT, user_id=RECORD)


async def _print(job: str) -> None:
    prints = _module("erp_printing.prints")
    await prints.queue_print(NO_DATABASE, getattr(prints, job), print_id=RECORD, tenant_id=TENANT)


async def _deliver() -> None:
    await _module("erp_webhooks.delivery").queue_delivery(
        NO_DATABASE, tenant_id=TENANT, delivery_id=RECORD
    )


#: Every job that something sends, and the code that sends it. A job that is
#: only scheduled is not listed: the scheduler calls it without arguments.
SENDERS: dict[str, Callable[[], Awaitable[None]]] = {
    custom_fields.CLEAR_VALUES_JOB: _clear_values,
    custom_fields.DROP_INDEX_JOB: _drop_index,
    upkeep.FILL_JOB: _fill_copies,
    session_end.END_SESSIONS_JOB: _end_sessions,
    "exchange_rates.fetch_now": _fetch_now,
    "notifications.send_email": _send_email,
    "printing.render_pdf": lambda: _print("RENDER_JOB"),
    "printing.render_batch": lambda: _print("BATCH_JOB"),
    "webhooks.deliver": _deliver,
}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The messages that reach the queue."""
    messages: list[dict[str, Any]] = []

    async def keep(
        connection: Any, queue: str, message: dict[str, Any], *, delay_seconds: float = 0
    ) -> int:
        messages.append(message)
        return len(messages)

    monkeypatch.setattr(job_queue, "send", keep)
    return messages


async def test_every_registered_job_takes_the_message_it_is_sent(
    sent: list[dict[str, Any]],
) -> None:
    schedules = ScheduleRegistry()
    loaded = await register_modules(
        module_entries(discover_modules()), job_registry=JobRegistry(), schedule_registry=schedules
    )
    jobs = {name: loaded.jobs_registry.get(name)[1] for name in loaded.jobs_registry.names}
    scheduled = set(schedules.names)
    # The worker's own.
    jobs |= {str(spec): fn for spec, fn in discover_jobs(custom_field_jobs)}
    scheduled |= {custom_field_jobs.RESTART_SCHEDULE}
    for name in get_jobs().names:
        if name.startswith("core."):
            jobs.setdefault(name, get_jobs().get(name)[1])
    assert {custom_fields.CLEAR_VALUES_JOB, session_end.END_SESSIONS_JOB} <= jobs.keys()

    for name, fn in sorted(jobs.items()):
        signature = inspect.signature(fn)
        if name not in SENDERS:
            assert name in scheduled or name.startswith("core."), f"{name}: who sends it?"
            signature.bind(None)
            continue
        del sent[:]
        await SENDERS[name]()
        (message,) = sent
        assert message["handler"] == name
        call = message["payload"]
        signature.bind(None, *call.get("args", []), **call.get("kwargs", {}))


async def test_a_job_that_runs_although_the_tenant_is_suspended_says_so(
    sent: list[dict[str, Any]],
) -> None:
    for while_suspended in (False, True):
        await job_queue.enqueue_job(
            NO_DATABASE,
            queue="default",
            handler="t598.job",
            tenant_id=TENANT,
            while_suspended=while_suspended,
        )
    assert [message.get(job_queue.WHILE_SUSPENDED) for message in sent] == [None, True]


async def test_only_a_retry_sends_a_message_that_has_been_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def insert(*args: Any, **kwargs: Any) -> list[dict[str, int]]:
        return [{"msg_id": 7}]

    monkeypatch.setattr(job_queue, "raw_write", insert)
    for payload in ({"args": [1]}, {"entity_key": "x"}):
        tried = {"handler": "t598.job", "payload": payload, "attempts": 1}
        with pytest.raises(job_queue.QueueError, match="enqueue_job"):
            await job_queue.send(NO_DATABASE, "default", tried)
        # As it is, or what the worker claimed would never leave the queue.
        assert await job_queue.send_again(NO_DATABASE, "default", tried) == 7


@pytest.mark.parametrize(
    ("tenant_id", "args", "refusal"),
    [(None, (), "needs a tenant"), ("nobody", (), "needs a tenant"), (TENANT, "abc", "list")],
)
async def test_a_job_that_could_not_be_called_is_refused_where_it_is_sent(
    tenant_id: Any, args: Any, refusal: str
) -> None:
    with pytest.raises(job_queue.QueueError, match=refusal):
        await job_queue.enqueue_job(
            NO_DATABASE, queue="default", handler="t598.job", tenant_id=tenant_id, args=args
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"entity_key": "t598.Item", "name": "grade"},
        {"kwargs": {}, "tick": "now"},
        {"args": "one"},
        {"kwargs": ["one"]},
        "one",
    ],
)
async def test_a_job_message_built_by_hand_is_refused(payload: Any) -> None:
    message = {"handler": "t598.job", "tenant_id": str(TENANT), "payload": payload}
    for body in (message, {**message, "attempts": 0}):
        with pytest.raises(job_queue.QueueError, match="enqueue_job"):
            # Refused before the connection is touched.
            await job_queue.send(NO_DATABASE, "default", body)


@pytest.mark.parametrize(
    "message",
    [
        job_queue.job_message("t598.job", TENANT, args=[1], kwargs={"a": 2}),
        job_queue.job_message("t598.job", TENANT),
        # An event's payload is whatever the event carries.
        {"event_type": "t598.made", "payload": {"entity_key": "x"}},
    ],
)
async def test_what_the_queue_takes(
    message: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def insert(*args: Any, **kwargs: Any) -> list[dict[str, int]]:
        return [{"msg_id": 7}]

    monkeypatch.setattr(job_queue, "raw_write", insert)
    assert await job_queue.send(NO_DATABASE, "default", message) == 7
