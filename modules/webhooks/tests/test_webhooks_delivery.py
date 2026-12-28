"""End-to-end webhook delivery against a local HTTP server (issue #55).

The worker fan-out handler creates one delivery per matching
subscription; the deliver job signs it (``X-ERP-Signature``) and POSTs
it. A stdlib HTTP server stands in for the tenant receiver: success on
2xx, retry with backoff otherwise, ``dead`` after the maximum attempts.
Every test uses random tenants and removes its rows and queue messages,
mirroring ``test_runner.py``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from erp_core import errors, sdk
from erp_core import queue as job_queue
from erp_core.db import engine_transaction_for_job
from erp_core.events import WorkerEvent
from erp_core.outbox import emit_event
from erp_webhooks import delivery as webhooks
from erp_webhooks import service
from erp_webhooks.config import get_webhook_settings
from erp_webhooks.delivery import MAX_ATTEMPTS
from erp_webhooks.signing import parse_signature_header
from erp_worker.runner import HandlerContext, process_message

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

RECEIVED: list[dict[str, Any]] = []
RESPOND: list[int] = []


class _HookHandler(BaseHTTPRequestHandler):
    """Record the delivery, answer with the next planned status."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        RECEIVED.append(
            {
                "path": self.path,
                "signature": self.headers.get("X-ERP-Signature"),
                "event": self.headers.get("X-ERP-Event"),
                "delivery": self.headers.get("X-ERP-Delivery"),
                "body": body,
            }
        )
        status = RESPOND.pop(0) if RESPOND else 200
        payload = b'{"ok":true}' if status < 300 else b'{"ok":false}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        pass


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def worker() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(WORKER_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def engine_pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(
        WORKER_DSN,
        min_size=1,
        max_size=5,
        statement_cache_size=0,
    )
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
def receiver() -> Iterator[str]:
    RECEIVED.clear()
    RESPOND.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/hook"
    finally:
        server.shutdown()
        thread.join()


@pytest_asyncio.fixture
async def seed(
    admin: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    key = Fernet.generate_key()
    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", key.decode())
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HTTP", "true")
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HOSTS", "127.0.0.1, localhost")
    get_webhook_settings.cache_clear()
    state: dict[str, Any] = {"tenants": [], "key": key}
    try:
        yield state
    finally:
        get_webhook_settings.cache_clear()
        for tenant_id in state["tenants"]:
            await admin.execute("DELETE FROM webhooks.delivery_log WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM queue.q_webhooks WHERE message->>'tenant_id' = $1",
                str(tenant_id),
            )
            await admin.execute(
                "DELETE FROM queue.q_events WHERE message->>'tenant_id' = $1",
                str(tenant_id),
            )
            await admin.execute(
                "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM webhooks.webhook_secret WHERE tenant_id = $1", tenant_id
            )
            await admin.execute(
                "DELETE FROM webhooks.webhook_subscription WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.close()


async def _make_subscription(
    admin: asyncpg.Connection,
    seed: dict[str, Any],
    target_url: str,
    *,
    event_types: list[str] | None = None,
    secret: bytes = b"receiver-secret",
) -> tuple[UUID, UUID]:
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"WH55 worker {tenant_id.hex[:8]}",
        f"wh55-w-{tenant_id.hex[:12]}",
    )
    subscription_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO webhooks.webhook_subscription"
        " (id, tenant_id, name, title, target_url, event_types, active)"
        " VALUES ($1, $2, $3, $4, $5, $6, true)",
        subscription_id,
        tenant_id,
        f"WH55-{subscription_id.hex[:8]}",
        "Worker hook",
        target_url,
        event_types or ["crm.Customer.created"],
    )
    cipher = Fernet(seed["key"]).encrypt(secret).decode()
    await admin.execute(
        "INSERT INTO webhooks.webhook_secret "
        " (tenant_id, subscription_id, secret_cipher, created_at) VALUES ($1, $2, $3, now())",
        tenant_id,
        subscription_id,
        cipher,
    )
    seed["tenants"].append(tenant_id)
    return tenant_id, subscription_id


async def _customer_event(
    admin: asyncpg.Connection, tenant_id: UUID, payload: dict[str, Any]
) -> WorkerEvent:
    """An event about a new customer, as the API writes it to the outbox."""
    document_id = uuid.uuid4()
    event_id = await emit_event(
        admin,
        tenant_id=tenant_id,
        event_type="crm.Customer.created",
        payload=payload,
        entity_key="crm.Customer",
        document_id=document_id,
    )
    return WorkerEvent(event_id, tenant_id, "crm.Customer.created", "crm.Customer", document_id, {})


async def _fan_out(
    worker: asyncpg.Connection, engine_pool: asyncpg.Pool, event: WorkerEvent
) -> None:
    """Have the module's handler process the event's message."""
    body = {
        "event_id": str(event.event_id),
        "tenant_id": str(event.tenant_id),
        "event_type": event.event_type,
        "entity_key": event.entity_key,
        "document_id": str(event.document_id),
    }
    msg_id = await job_queue.send(worker, "events", body)
    await _process(worker, engine_pool, "events", msg_id, body)


async def _process(
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    queue: str,
    msg_id: int,
    body: dict[str, Any],
) -> None:
    await process_message(
        worker,
        engine_pool,
        queue=queue,
        queue_msg_id=msg_id,
        body=body,
        handlers=webhooks.handlers,
        jobs=webhooks.jobs,
    )


async def _anonymize(admin: asyncpg.Connection, event: WorkerEvent) -> None:
    assert event.document_id is not None
    async with admin.transaction():
        await sdk.forget_copies(
            admin, tenant_id=event.tenant_id, records={"crm.Customer": [event.document_id]}
        )


async def _queue_messages(
    admin: asyncpg.Connection, tenant_id: UUID
) -> list[tuple[int, dict[str, Any]]]:
    rows = await admin.fetch(
        "SELECT msg_id, message FROM queue.q_webhooks WHERE message->>'tenant_id' = $1",
        str(tenant_id),
    )
    return [(int(row["msg_id"]), json.loads(row["message"])) for row in rows]


async def _delivery(admin: asyncpg.Connection, tenant_id: UUID) -> asyncpg.Record:
    row = await admin.fetchrow(
        "SELECT status, attempts, last_status_code, last_error, last_response"
        " FROM webhooks.delivery_log WHERE tenant_id = $1",
        tenant_id,
    )
    assert row is not None
    return row


async def test_success_marks_delivery_and_signs(  # noqa: PLR0917
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[str] = []
    send = webhooks.deliver_checked

    def noted(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        threads.append(threading.current_thread().name)
        return send(*args, **kwargs)

    monkeypatch.setattr(webhooks, "deliver_checked", noted)
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    event = await _customer_event(admin, tenant_id, {"title": "Acme"})
    await _fan_out(worker, engine_pool, event)
    queued = await _queue_messages(admin, tenant_id)
    assert len(queued) == 1
    deliver_id, deliver_body = queued[0]
    await process_message(
        worker,
        engine_pool,
        queue="webhooks",
        queue_msg_id=deliver_id,
        body=deliver_body,
        handlers=webhooks.handlers,
        jobs=webhooks.jobs,
    )
    assert len(RECEIVED) == 1
    seen = RECEIVED[0]
    assert seen["event"] == "crm.Customer.created"
    assert seen["delivery"]
    sent = json.loads(seen["body"])
    assert (sent["entity_key"], sent["document_id"], sent["payload"]) == (
        "crm.Customer",
        str(event.document_id),
        {"title": "Acme"},
    )
    row = await _delivery(admin, tenant_id)
    assert (row["status"], row["attempts"], row["last_status_code"]) == ("succeeded", 1, 200)
    # Not in those that mail, prints and storage share.
    assert [name.split("_")[0] for name in threads] == ["webhook"]


async def test_receiver_sample_verifies_worker_delivery(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    """The documented receiver sample, run against a real delivery."""
    secret = b"sample-secret"
    tenant_id, _ = await _make_subscription(admin, seed, receiver, secret=secret)
    await _fan_out(worker, engine_pool, await _customer_event(admin, tenant_id, {}))
    (deliver_id, deliver_body), *_ = await _queue_messages(admin, tenant_id)
    await process_message(
        worker,
        engine_pool,
        queue="webhooks",
        queue_msg_id=deliver_id,
        body=deliver_body,
        handlers=webhooks.handlers,
        jobs=webhooks.jobs,
    )
    # --- docs/public/administration/webhooks.md sample (Python) ---
    seen = RECEIVED[0]
    timestamp, signature = parse_signature_header(str(seen["signature"]))
    assert abs(time.time() - timestamp) <= 300, "replay window"
    expected = hmac.new(secret, f"{timestamp}.".encode() + seen["body"], hashlib.sha256)
    assert hmac.compare_digest(expected.hexdigest(), signature)
    # --- end of sample ---
    assert seen["delivery"]


async def test_retry_then_success(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    RESPOND.append(500)
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    await _fan_out(worker, engine_pool, await _customer_event(admin, tenant_id, {}))
    (first_id, first_body), *_ = await _queue_messages(admin, tenant_id)
    await process_message(
        worker,
        engine_pool,
        queue="webhooks",
        queue_msg_id=first_id,
        body=first_body,
        handlers=webhooks.handlers,
        jobs=webhooks.jobs,
    )
    row = await _delivery(admin, tenant_id)
    assert (row["status"], row["attempts"], row["last_status_code"]) == ("failed", 1, 500)
    (second_id, second_body), *_ = await _queue_messages(admin, tenant_id)
    await process_message(
        worker,
        engine_pool,
        queue="webhooks",
        queue_msg_id=second_id,
        body=second_body,
        handlers=webhooks.handlers,
        jobs=webhooks.jobs,
    )
    row = await _delivery(admin, tenant_id)
    assert (row["status"], row["attempts"]) == ("succeeded", 2)
    assert len(RECEIVED) == 2
    # At-least-once: the stable delivery id is identical across attempts.
    assert RECEIVED[0]["delivery"] == RECEIVED[1]["delivery"]


async def test_dead_after_max_attempts(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    RESPOND.extend([500] * MAX_ATTEMPTS)
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    await _fan_out(worker, engine_pool, await _customer_event(admin, tenant_id, {}))
    for _ in range(MAX_ATTEMPTS):
        queued = await _queue_messages(admin, tenant_id)
        if not queued:
            break
        queued_id, job_body = queued[0]
        await process_message(
            worker,
            engine_pool,
            queue="webhooks",
            queue_msg_id=queued_id,
            body=job_body,
            handlers=webhooks.handlers,
            jobs=webhooks.jobs,
        )
    row = await _delivery(admin, tenant_id)
    assert row["status"] == "dead"
    assert row["attempts"] == MAX_ATTEMPTS
    assert await _queue_messages(admin, tenant_id) == []
    assert len(RECEIVED) == MAX_ATTEMPTS


@pytest.mark.parametrize(
    ("created", "due", "sent"),
    [
        ("3 days", "25 hours", False),
        ("25 hours", None, False),
        ("3 days", "23 hours", True),  # a late attempt
        ("3 days", "0 hours", True),  # sent again by a person
        ("23 hours", None, True),
    ],
)
async def test_a_delivery_that_waited_for_a_day_is_not_sent(  # noqa: PLR0917
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
    created: str,
    due: str | None,
    sent: bool,
) -> None:
    """It ends with that reason, and a person can send it again (issue #597)."""
    tenant_id, subscription_id = await _make_subscription(admin, seed, receiver)
    delivery_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO webhooks.delivery_log"
        " (id, tenant_id, subscription_id, event_id, delivery_id, event_type, payload,"
        "  created_at, updated_at, next_attempt_at)"
        " VALUES ($1, $2, $3, $4, $5, 'crm.Customer.created', '{}',"
        "  now() - $6::text::interval, now(), now() - $7::text::interval)",
        uuid.uuid4(),
        tenant_id,
        subscription_id,
        uuid.uuid4(),
        delivery_id,
        created,
        due,
    )

    async def deliver() -> None:
        await webhooks.send_job(
            worker,
            queue="webhooks",
            handler=webhooks.DELIVER_JOB,
            tenant_id=tenant_id,
            payload={"args": [str(delivery_id)]},
            event_id=uuid.uuid4(),
        )
        ((msg_id, body),) = await _queue_messages(admin, tenant_id)
        await process_message(
            worker,
            engine_pool,
            queue="webhooks",
            queue_msg_id=msg_id,
            body=body,
            handlers=webhooks.handlers,
            jobs=webhooks.jobs,
        )

    await deliver()
    row = await _delivery(admin, tenant_id)
    if sent:
        assert (row["status"], len(RECEIVED)) == ("succeeded", 1)
        return
    assert (row["status"], RECEIVED) == ("dead", [])
    assert row["last_error"].startswith("expired: ")

    async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
        await service.redeliver(tx.connection, tenant_id=tenant_id, delivery_id=delivery_id)
    await deliver()
    assert ((await _delivery(admin, tenant_id))["status"], len(RECEIVED)) == ("succeeded", 1)


async def test_a_changed_key_is_a_failed_attempt_and_a_new_secret_sends(  # noqa: PLR0917
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the key that stored the secret nothing is sent, but it is tried again (#605)."""
    tenant_id, subscription_id = await _make_subscription(admin, seed, receiver)
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
        delivery_id, _ = await service.create_delivery(
            tx.connection,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            event_id=uuid.uuid4(),
            event_type="crm.Customer.created",
            payload={},
        )
    await webhooks.send_job(
        worker,
        queue="webhooks",
        handler=webhooks.DELIVER_JOB,
        tenant_id=tenant_id,
        payload={"args": [str(delivery_id)]},
    )

    async def attempt() -> asyncpg.Record:
        ((msg_id, body),) = await _queue_messages(admin, tenant_id)
        await process_message(
            worker,
            engine_pool,
            queue="webhooks",
            queue_msg_id=msg_id,
            body=body,
            handlers=webhooks.handlers,
            jobs=webhooks.jobs,
        )
        return await _delivery(admin, tenant_id)

    monkeypatch.delenv("JUSTERP_WEBHOOK_SECRET_KEY")
    get_webhook_settings.cache_clear()
    row = await attempt()
    assert (row["status"], row["attempts"], RECEIVED) == ("failed", 1, [])
    assert "JUSTERP_WEBHOOK_SECRET_KEY is not set" in row["last_error"]

    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    get_webhook_settings.cache_clear()
    row = await attempt()
    assert (row["status"], row["attempts"], RECEIVED) == ("failed", 2, [])
    assert "Rotate the secret" in row["last_error"]

    async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
        await service.provision_secret(
            tx.connection,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            settings=get_webhook_settings(),
        )
    row = await attempt()
    assert (row["status"], len(RECEIVED)) == ("succeeded", 1)


async def test_unmatched_event_creates_nothing(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    tenant_id, _ = await _make_subscription(
        admin, seed, receiver, event_types=["crm.Order.created"]
    )
    event = WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=tenant_id,
        event_type="crm.Customer.created",
        entity_key="crm.Customer",
        document_id=uuid.uuid4(),
        payload={},
        attempts=0,
    )
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
        await webhooks.fanout(
            event,
            HandlerContext(
                tenant_id=tenant_id,
                event_id=event.event_id,
                connection=cast("asyncpg.Connection", tx.connection),
            ),
        )
    assert await _queue_messages(admin, tenant_id) == []
    assert RECEIVED == []


async def test_create_delivery_leaves_another_tenants_key_alone(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    """The (subscription, event) key is the tenant's: another tenant's row is never met."""
    tenant_a, _ = await _make_subscription(admin, seed, receiver)
    tenant_b, subscription_b = await _make_subscription(admin, seed, receiver)
    event_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_b, pool=engine_pool) as tx:
        delivery_b, created = await service.create_delivery(
            tx.connection,
            tenant_id=tenant_b,
            subscription_id=subscription_b,
            event_id=event_id,
            event_type="crm.Customer.created",
            payload={"tenant": "b"},
        )
    assert created
    query = "SELECT * FROM webhooks.delivery_log WHERE tenant_id = $1 AND event_id = $2"
    before = dict(await admin.fetchrow(query, tenant_b, event_id))

    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        delivery_a, created = await service.create_delivery(
            tx.connection,
            tenant_id=tenant_a,
            subscription_id=subscription_b,
            event_id=event_id,
            event_type="crm.Order.created",
            payload={"tenant": "a"},
        )

    assert created
    assert dict(await admin.fetchrow(query, tenant_b, event_id)) == before
    assert before["delivery_id"] == delivery_b
    own = await admin.fetchrow(query, tenant_a, event_id)
    assert (own["delivery_id"], own["event_type"]) == (delivery_a, "crm.Order.created")


async def _content(admin: asyncpg.Connection, tenant_id: UUID) -> tuple[Any, ...]:
    row = await admin.fetchrow(
        "SELECT status, payload, last_response, last_error, emptied_at IS NOT NULL"
        " FROM webhooks.delivery_log WHERE tenant_id = $1",
        tenant_id,
    )
    return tuple(row)


async def test_an_anonymization_empties_what_was_sent_and_answered(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    event = await _customer_event(admin, tenant_id, {"title": "Acme"})
    await _fan_out(worker, engine_pool, event)
    [(msg_id, body)] = await _queue_messages(admin, tenant_id)
    await _process(worker, engine_pool, "webhooks", msg_id, body)
    status, payload, response, *_ = await _content(admin, tenant_id)
    assert (status, "Acme" in payload, response) == ("succeeded", True, '{"ok":true}')

    await _anonymize(admin, event)
    assert await _content(admin, tenant_id) == ("succeeded", "{}", None, None, True)

    delivery_id = await admin.fetchval(
        "SELECT delivery_id FROM webhooks.delivery_log WHERE tenant_id = $1", tenant_id
    )
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=engine_pool) as tx:
        with pytest.raises(errors.ConflictError, match="cannot be sent again") as refused:
            await service.redeliver(tx.connection, tenant_id=tenant_id, delivery_id=delivery_id)
        assert refused.value.code == "content_gone"
        with pytest.raises(LookupError):
            await service.redeliver(tx.connection, tenant_id=tenant_id, delivery_id=uuid.uuid4())
    assert (await _delivery(admin, tenant_id))["status"] == "succeeded"


async def test_a_delivery_that_waits_is_not_sent_without_its_content(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    event = await _customer_event(admin, tenant_id, {"title": "Acme"})
    await _fan_out(worker, engine_pool, event)
    await _anonymize(admin, event)
    [(msg_id, body)] = await _queue_messages(admin, tenant_id)
    await _process(worker, engine_pool, "webhooks", msg_id, body)
    assert await _content(admin, tenant_id) == ("dead", "{}", None, service.CONTENT_GONE, True)
    assert RECEIVED == []
    assert (await _delivery(admin, tenant_id))["attempts"] == 0


@pytest.mark.parametrize("reason", ["disabled", "refused", "no secret", "content"])
async def test_what_is_not_sent_is_no_attempt_and_keeps_the_last_answer(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
    *,
    reason: str,
) -> None:
    RESPOND.append(500)
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    event = await _customer_event(admin, tenant_id, {"title": "Acme"})
    await _fan_out(worker, engine_pool, event)
    for turn in ("sent", "not sent"):
        [(msg_id, body)] = await _queue_messages(admin, tenant_id)
        await _process(worker, engine_pool, "webhooks", msg_id, body)
        if turn == "sent" and reason == "content":
            await _anonymize(admin, event)
        elif turn == "sent":
            change = {
                "disabled": "UPDATE webhooks.webhook_subscription SET active = false",
                "refused": "UPDATE webhooks.webhook_subscription SET target_url = 'ftp://x.test'",
                "no secret": "DELETE FROM webhooks.webhook_secret",
            }[reason]
            await admin.execute(f"{change} WHERE tenant_id = $1", tenant_id)
    row = await _delivery(admin, tenant_id)
    assert (row["status"], row["attempts"], row["last_status_code"]) == ("dead", 1, 500)
    assert row["last_response"] == (None if reason == "content" else '{"ok":false}')
    assert row["last_error"] != "unexpected HTTP 500"
    assert len(RECEIVED) == 1


async def test_an_event_without_its_content_is_logged_and_not_sent(
    admin: asyncpg.Connection,
    worker: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    seed: dict[str, Any],
    receiver: str,
) -> None:
    tenant_id, _ = await _make_subscription(admin, seed, receiver)
    event = await _customer_event(admin, tenant_id, {"title": "Acme"})
    await _anonymize(admin, event)
    await _fan_out(worker, engine_pool, event)
    row = await _delivery(admin, tenant_id)
    assert (row["status"], row["last_error"]) == ("dead", service.CONTENT_GONE)
    assert await _queue_messages(admin, tenant_id) == []
