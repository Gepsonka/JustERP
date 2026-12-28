"""Notification service, inbox API and email job tests (issues #54, #225).

``ctx.notify`` (role/user targeting, tenant isolation, atomicity) is
exercised directly against the engine plus through HTTP for the inbox
API and the mention wiring; the email job runs against a local
in-process fake SMTP server (no real network, dummy credentials).

Runs against the branch stack (``.stack.env``), never the shared dev
database: per-test tenants, everything seeded is deleted afterwards.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any, Self
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core import queue as job_queue
from erp_core.data import TenantConnection
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.identity import IdentityUser, set_identity_directory
from erp_core.sdk import forget_copies, record_name
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_core.testing.identity import DatabaseIdentityDirectory
from erp_core.testing.schema import create_entity_table
from erp_notifications import config as notify_config
from erp_notifications import delivery
from erp_notifications import service as notify_service
from erp_notifications.delivery import MAX_ATTEMPTS, send_email
from erp_worker.runner import HandlerContext
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)
ENGINE_DSN = WORKER_DSN

pytestmark = pytest.mark.db

NOTE = "t54.Note"

_MENTION_CONTEXT = {"commenter": "Admin User", "document_label": NOTE, "excerpt": "hello"}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res54api-{tag}-{user_id.hex}@test.example"
    slug = f"r54api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res54 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _make_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, roles: list[str]
) -> UUID:
    """A further user on an existing tenant (roles may be empty)."""
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"res54api-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return user_id


@pytest_asyncio.fixture
async def notify_seed() -> AsyncIterator[dict[str, Any]]:
    """Tenant family: admin, seller (Sales User), watcher (Watcher), outsider."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = member["tenant_id"]
    seller_id = await _make_user(admin, tenant_id, "seller", ["Sales User"])
    watcher_id = await _make_user(admin, tenant_id, "watcher", ["Watcher"])
    outsider = await _make_member(admin, "stranger", ["Tenant Admin"])
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t54")
    await admin.execute("DROP TABLE IF EXISTS t54.note")
    await create_entity_table(admin, "t54", "note")
    await admin.execute("ALTER TABLE t54.note ADD COLUMN title text")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't54', 't54.note', 'Note', FALSE,"
        " $2::jsonb, $3::jsonb)",
        NOTE,
        json.dumps({"series": "T54-N-.#####"}),
        json.dumps({"entity": "Note", "fields": [{"name": "title", "type": "data"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't54', 'data', 'Title', 'column')",
        NOTE,
    )
    for role, perms in (
        ("Tenant Admin", (True, True, True, True)),
        ("Sales User", (True, False, False, False)),
    ):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, $2, 0, 't54', $3, $4, $5, $6, FALSE, FALSE)",
            NOTE,
            role,
            *perms,
        )
    for tid in (member["tenant_id"], outsider["tenant_id"]):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'notifications', 'enabled')",
            tid,
        )
    clear_module_enabled_cache()
    try:
        yield {
            "member": member,
            "seller_id": seller_id,
            "watcher_id": watcher_id,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM t54.note WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM notifications.notification_email WHERE tenant_id = $1", tid
                    )
                    await admin.execute(
                        "DELETE FROM notifications.notification WHERE tenant_id = $1", tid
                    )
                    await admin.execute(
                        "DELETE FROM notifications.notification_template WHERE tenant_id = $1", tid
                    )
                    await admin.execute(
                        "DELETE FROM core.user_view_settings WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM core.comment WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await _archive_tenant_messages(admin, [str(tid)])
                    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    watcher_id,
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    seller_id,
                    watcher_id,
                    outsider["user_id"],
                ):
                    await delete_identity_user(admin, uid)
                await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", NOTE)
                await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", NOTE)
                await admin.execute("DELETE FROM meta.entity WHERE key = $1", NOTE)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            await admin.close()


async def _archive_tenant_messages(admin: asyncpg.Connection, tenant_ids: list[str]) -> None:
    """Archive queue messages a test enqueued (queues have no tenant index)."""
    msg_ids = await admin.fetch(
        "SELECT msg_id FROM queue.q_default WHERE message->>'tenant_id' = ANY($1)",
        tenant_ids,
    )
    for row in msg_ids:
        await job_queue.archive(admin, "default", row["msg_id"])


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


class _EngineScope:
    """An engine-role connection scoped to one tenant (request-tx stand-in).

    Yields a :class:`TenantConnection`, so every statement (module code and
    the test's own reads) must carry the tenant predicate, as in a request.
    """

    def __init__(self, tenant_id: UUID) -> None:
        self.tenant_id = tenant_id
        self.conn: asyncpg.Connection | None = None

    async def __aenter__(self) -> TenantConnection:
        conn = await asyncpg.connect(ENGINE_DSN)
        self.conn = conn
        return TenantConnection(conn, self.tenant_id)

    async def __aexit__(self, *exc: object) -> None:
        assert self.conn is not None
        await self.conn.close()


def _ctx_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(tenant_id, user_id, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _member_app(seed: dict[str, Any]) -> FastAPI:
    member = seed["member"]
    return _app_for(member["tenant_id"], member["user_id"], ("Tenant Admin",))


def _user_app(seed: dict[str, Any], key: str, roles: tuple[str, ...]) -> FastAPI:
    return _app_for(seed["member"]["tenant_id"], seed[key], roles)


# ---------------------------------------------------------------------------
# Fake SMTP server (in-process, loopback only, dummy credentials)
# ---------------------------------------------------------------------------
class _FakeSmtpServer:
    """Minimal SMTP speaker: greeting, EHLO, MAIL/RCPT/DATA, QUIT.

    ``data_responses`` scripts the reply to each message body (``250`` by
    default); a ``421`` first reply exercises the transient-retry path.
    Every accepted message is appended to :attr:`messages`.
    """

    def __init__(self, data_responses: list[str] | None = None) -> None:
        self.data_responses = list(data_responses or [])
        self.messages: list[dict[str, Any]] = []
        self._server: asyncio.AbstractServer | None = None

    @property
    def port(self) -> int:
        assert self._server is not None
        sockets = getattr(self._server, "sockets", None)
        assert sockets
        raw: Any = sockets[0].getsockname()
        return int(raw[1])

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def _write(line: str) -> Any:
            writer.write(line.encode() + b"\r\n")
            return writer.drain()

        await _write("220 fake.test.example ESMTP ready")
        mail_from = ""
        rcpts: list[str] = []
        data_lines: list[str] = []
        in_data = False
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if in_data:
                    if line == ".":
                        in_data = False
                        reply = self.data_responses.pop(0) if self.data_responses else "250 OK"
                        if reply.startswith("250"):
                            self.messages.append(
                                {
                                    "from": mail_from,
                                    "to": list(rcpts),
                                    "data": "\n".join(data_lines),
                                }
                            )
                        await _write(reply)
                        mail_from, rcpts, data_lines = "", [], []
                    else:
                        data_lines.append(line)
                    continue
                upper = line.upper()
                if upper.startswith(("EHLO", "HELO")):
                    await _write("250-fake\r\n250 HELP")
                elif upper.startswith("MAIL FROM:"):
                    mail_from = line[len("MAIL FROM:") :].strip()
                    await _write("250 OK")
                elif upper.startswith("RCPT TO:"):
                    rcpts.append(line[len("RCPT TO:") :].strip())
                    await _write("250 OK")
                elif upper == "DATA":
                    if not rcpts:
                        await _write("503 need RCPT first")
                    else:
                        in_data = True
                        await _write("354 end with .")
                elif upper == "QUIT":
                    await _write("221 bye")
                    return
                elif upper == "RSET":
                    mail_from, rcpts, data_lines = "", [], []
                    await _write("250 OK")
                elif upper == "NOOP":
                    await _write("250 OK")
                else:
                    await _write("502 unimplemented")
        finally:
            writer.close()


@pytest_asyncio.fixture
async def smtp_env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the worker SMTP settings at a per-test fake relay."""
    async with _FakeSmtpServer() as server:
        monkeypatch.setenv("JUSTERP_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("JUSTERP_SMTP_PORT", str(server.port))
        monkeypatch.setenv("JUSTERP_SMTP_USERNAME", "")
        monkeypatch.setenv("JUSTERP_SMTP_PASSWORD", "")
        monkeypatch.setenv("JUSTERP_SMTP_USE_STARTTLS", "false")
        monkeypatch.setenv("JUSTERP_SMTP_FROM_ADDRESS", "erp@test.example")
        notify_config.get_smtp_settings.cache_clear()
        try:
            yield
        finally:
            notify_config.get_smtp_settings.cache_clear()


# ---------------------------------------------------------------------------
# ctx.notify service
# ---------------------------------------------------------------------------
async def test_a_notice_leads_to_a_page_of_the_app_only(notify_seed: dict[str, Any]) -> None:
    """``link_page`` is followed as it is, so nothing else gets in."""
    member = notify_seed["member"]

    async def _notify(link_page: str) -> None:
        async with _EngineScope(member["tenant_id"]) as conn:
            await notify_service.notify(
                conn,
                tenant_id=member["tenant_id"],
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[member["user_id"]],
                link_page=link_page,
            )

    for outside in ("https://x.example", "//x.example", "app/files", "/a?b=1", "/a\n", "/", ""):
        with pytest.raises(errors.ValidationError, match="link_page"):
            await _notify(outside)
    await _notify("/app/files")
    app = _app_for(member["tenant_id"], member["user_id"], ("Tenant Admin",))
    response = await _request(app, "GET", "/api/v1/notifications")
    assert [item["link_page"] for item in response.json()["items"]] == ["/app/files"]


async def test_notify_user_targeting(notify_seed: dict[str, Any]) -> None:
    """A user id target gets exactly one rendered in-app row."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id],
        )
    assert len(_nids(result)) == 1
    async with _EngineScope(tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT template, subject, body_text, body_html, read_at"
            " FROM notifications.notification"
            " WHERE id = $1 AND tenant_id = $2",
            _nids(result)[0],
            tenant_id,
        )
        assert row is not None
    assert row is not None
    assert row["template"] == "comment_mentioned"
    assert "Admin User" in row["subject"]
    assert "hello" in row["body_text"]
    assert row["read_at"] is None


async def test_notify_role_targeting(notify_seed: dict[str, Any]) -> None:
    """A role target reaches all current members with that role — and nobody else."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            role="Sales User",
        )
    assert len(_nids(result)) == 1
    async with _EngineScope(tenant_id) as conn:
        owners = await conn.fetch(
            "SELECT user_id FROM notifications.notification"
            " WHERE tenant_id = $1 AND template = 'comment_mentioned'",
            tenant_id,
        )
    assert [row["user_id"] for row in owners] == [seller_id]


async def test_notify_user_and_role_union_without_dupes(
    notify_seed: dict[str, Any],
) -> None:
    """Recipients plus a role union; a user in both gets one row."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    watcher_id = notify_seed["watcher_id"]
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id, watcher_id],
            role="Sales User",
        )
    assert len(_nids(result)) == 2
    async with _EngineScope(tenant_id) as conn:
        count = await conn.fetchval(
            "SELECT count(*) FROM notifications.notification WHERE user_id = $1 AND tenant_id = $2",
            seller_id,
            tenant_id,
        )
    assert count == 1


async def test_notify_rejects_foreign_and_unknown_users(
    notify_seed: dict[str, Any],
) -> None:
    """Another tenant's user — or a user id with no membership — is refused, atomically."""
    tenant_id = notify_seed["member"]["tenant_id"]
    outsider_id = notify_seed["outsider"]["user_id"]
    async with _EngineScope(tenant_id) as conn:
        with pytest.raises(errors.ValidationError):
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[outsider_id],
            )
        with pytest.raises(errors.ValidationError):
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[uuid.uuid4()],
            )
        count = await conn.fetchval(
            "SELECT count(*) FROM notifications.notification WHERE tenant_id = $1", tenant_id
        )
    assert count == 0


async def test_notify_recipient_cap(notify_seed: dict[str, Any]) -> None:
    """More than 100 recipients per call is refused before any insert."""
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        with pytest.raises(errors.ValidationError, match="100"):
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[uuid.uuid4() for _ in range(101)],
            )
        count = await conn.fetchval(
            "SELECT count(*) FROM notifications.notification WHERE tenant_id = $1", tenant_id
        )
    assert count == 0


async def test_notify_unknown_template(notify_seed: dict[str, Any]) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        with pytest.raises(errors.ValidationError):
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="no_such_template",
                context={},
                recipients=[notify_seed["seller_id"]],
            )


async def test_notify_bad_channel(notify_seed: dict[str, Any]) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        with pytest.raises(errors.ValidationError):
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[notify_seed["seller_id"]],
                channels=["smoke-signal"],
            )


async def test_notify_rolls_back_with_caller_transaction(
    notify_seed: dict[str, Any],
) -> None:
    """In-app rows are created inside the caller's transaction: a caller
    rollback removes the notification (and any queued email) with it.
    """
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    raw = await asyncpg.connect(ENGINE_DSN)
    conn = TenantConnection(raw, tenant_id)
    try:
        tr = conn.transaction()
        await tr.start()
        try:
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[seller_id],
                channels=["in_app", "email"],
            )
            inside = await conn.fetchval(
                "SELECT count(*) FROM notifications.notification WHERE tenant_id = $1", tenant_id
            )
            assert inside == 1
        finally:
            await tr.rollback()
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM notifications.notification WHERE tenant_id = $1", tenant_id
            )
            == 0
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM notifications.notification_email WHERE tenant_id = $1",
                tenant_id,
            )
            == 0
        )
    finally:
        await raw.close()


async def test_notify_email_channel_queues_outbox(notify_seed: dict[str, Any]) -> None:
    """The email channel queues one row; the worker finds the address and sends."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id],
            channels=["email"],
        )
        email = await conn.fetchrow(
            "SELECT to_email, subject, status, attempts FROM notifications.notification_email"
            " WHERE notification_id = $1 AND tenant_id = $2",
            _nids(result)[0],
            tenant_id,
        )
        assert email is not None
    assert email is not None
    assert email["to_email"] == ""
    assert "Admin User" in email["subject"]
    assert email["status"] == "queued"
    assert email["attempts"] == 0


async def test_notify_templates_see_theme_tokens(notify_seed: dict[str, Any]) -> None:
    """Notification templates render the tenant brand (issue #109): the
    caller context wins, otherwise the theme layer fills ``theme`` in.
    """
    admin: asyncpg.Connection = notify_seed["admin"]
    tenant_id = notify_seed["member"]["tenant_id"]
    await admin.execute(
        "INSERT INTO notifications.notification_template"
        " (tenant_id, name, template_key, subject, body_text, channels)"
        " VALUES ($1, 'NT-BRAND', 'comment_mentioned', '{{ theme.colors.primary }}',"
        " '{{ theme.colors.primary }}', '{in_app}')",
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, 'theme', 'theme', $2::jsonb)",
        tenant_id,
        json.dumps(
            {"extends": "justerp", "colors": {"primary": "#1d4f91"}, "id": "t", "name": "T"}
        ),
    )
    try:
        async with _EngineScope(tenant_id) as conn:
            result = await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context=_MENTION_CONTEXT,
                recipients=[notify_seed["seller_id"]],
            )
        async with _EngineScope(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT subject, body_text FROM notifications.notification"
                " WHERE id = $1 AND tenant_id = $2",
                _nids(result)[0],
                tenant_id,
            )
        assert row is not None
        assert row["subject"] == "#1d4f91"
        assert row["body_text"] == "#1d4f91"

        # An explicit caller theme is never overwritten.
        async with _EngineScope(tenant_id) as conn:
            result = await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context={**_MENTION_CONTEXT, "theme": {"colors": {"primary": "#8a2be2"}}},
                recipients=[notify_seed["seller_id"]],
            )
        async with _EngineScope(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT subject FROM notifications.notification WHERE id = $1 AND tenant_id = $2",
                _nids(result)[0],
                tenant_id,
            )
        assert row is not None
        assert row["subject"] == "#8a2be2"
    finally:
        await admin.execute(
            "DELETE FROM notifications.notification_template WHERE tenant_id = $1", tenant_id
        )
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)


async def test_notify_subject_newline_rejected(notify_seed: dict[str, Any]) -> None:
    """A stored template whose subject renders a newline is refused (header injection)."""
    admin: asyncpg.Connection = notify_seed["admin"]
    tenant_id = notify_seed["member"]["tenant_id"]
    await admin.execute(
        "INSERT INTO notifications.notification_template"
        " (tenant_id, name, template_key, subject, body_text, channels)"
        " VALUES ($1, 'NT-EVIL', 'comment_mentioned', $2, 'hi', '{in_app}')",
        tenant_id,
        "Evil\r\nBcc: attacker@x.example",
    )
    try:
        async with _EngineScope(tenant_id) as conn:
            with pytest.raises(errors.ValidationError):
                await notify_service.notify(
                    conn,
                    tenant_id=tenant_id,
                    template="comment_mentioned",
                    context=_MENTION_CONTEXT,
                    recipients=[notify_seed["seller_id"]],
                )
    finally:
        await admin.execute(
            "DELETE FROM notifications.notification_template WHERE tenant_id = $1", tenant_id
        )


async def test_notify_respects_email_opt_out(notify_seed: dict[str, Any]) -> None:
    """An opted-out user still gets the in-app row but no email is queued."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    async with _EngineScope(tenant_id) as conn:
        await notify_service.set_email_opt_out(
            conn, tenant_id=tenant_id, user_id=seller_id, opted_out=True
        )
        assert (
            await notify_service.email_opted_out(conn, tenant_id=tenant_id, user_id=seller_id)
            is True
        )
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id],
            channels=["in_app", "email"],
        )
        assert len(_nids(result)) == 1
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM notifications.notification_email WHERE tenant_id = $1",
                tenant_id,
            )
            == 0
        )
        await notify_service.set_email_opt_out(
            conn, tenant_id=tenant_id, user_id=seller_id, opted_out=False
        )
        assert (
            await notify_service.email_opted_out(conn, tenant_id=tenant_id, user_id=seller_id)
            is False
        )


async def test_recipient_email_is_tenant_scoped(notify_seed: dict[str, Any]) -> None:
    """The address lookup answers only for members of the given tenant (issue #362).

    Was the SQL function ``notifications.recipient_email``; the address now
    comes from the sign-in service, and only for a user holding a role in
    the tenant: another tenant's member and a stranger get nothing.
    """
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    outsider_tenant = notify_seed["outsider"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        assert (
            await notify_service.recipient_email(conn, tenant_id=tenant_id, user_id=seller_id)
            == f"res54api-seller-{seller_id.hex}@test.example"
        )
        assert (
            await notify_service.recipient_email(
                conn.unscoped, tenant_id=outsider_tenant, user_id=seller_id
            )
            is None
        )
        assert (
            await notify_service.recipient_email(conn, tenant_id=tenant_id, user_id=uuid.uuid4())
            is None
        )


# ---------------------------------------------------------------------------
# Inbox API
# ---------------------------------------------------------------------------
def _nids(result: Any) -> list[UUID]:
    """In-app row ids from a notify call (UUIDs, in recipient order)."""
    ids: list[UUID] = []
    for row in result.notifications:
        raw = row["id"]
        ids.append(raw if isinstance(raw, UUID) else UUID(str(raw)))
    return ids


async def _seed_inbox(tenant_id: UUID, seller_id: UUID, count: int) -> list[UUID]:
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id],
        )
        extra = [
            await notify_service.notify(
                conn,
                tenant_id=tenant_id,
                template="comment_mentioned",
                context={**_MENTION_CONTEXT, "excerpt": f"note {n}"},
                recipients=[seller_id],
            )
            for n in range(count - 1)
        ]
    return [_nids(result)[0], *(i for r in extra for i in _nids(r))]


async def test_inbox_list_count_and_read_flow(notify_seed: dict[str, Any]) -> None:
    """List (newest first), unread count, read one, read-all, delete."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    await _seed_inbox(tenant_id, seller_id, 2)
    app = _user_app(notify_seed, "seller_id", ("Sales User",))

    listed = await _request(app, "GET", "/api/v1/notifications")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 2
    assert listed.json()["next_cursor"] is None
    assert items[0]["subject"] != ""
    assert items[0]["created_at"] >= items[1]["created_at"]

    count = await _request(app, "GET", "/api/v1/notifications/unread-count")
    assert count.json() == {"count": 2, "newest_id": items[0]["id"]}

    older_id = items[1]["id"]
    read = await _request(app, "POST", f"/api/v1/notifications/{older_id}/read")
    assert read.status_code == 200, read.text
    assert read.json()["read_at"] is not None

    filtered = await _request(app, "GET", "/api/v1/notifications", params={"unread_only": True})
    assert [item["id"] for item in filtered.json()["items"]] == [items[0]["id"]]

    read_all = await _request(app, "POST", "/api/v1/notifications/read-all")
    assert read_all.json() == {"marked": 1}
    again = await _request(app, "POST", "/api/v1/notifications/read-all")
    assert again.json() == {"marked": 0}

    deleted = await _request(app, "DELETE", f"/api/v1/notifications/{older_id}")
    assert deleted.status_code == 204, deleted.text
    # Read or not, the newest one stays; a count alone would not say that one came.
    count = await _request(app, "GET", "/api/v1/notifications/unread-count")
    assert count.json() == {"count": 0, "newest_id": items[0]["id"]}
    remaining = await _request(app, "GET", "/api/v1/notifications")
    assert len(remaining.json()["items"]) == 1


async def test_inbox_keyset_paging(notify_seed: dict[str, Any]) -> None:
    """Limit + cursor walks the whole inbox without repeats."""
    tenant_id = notify_seed["member"]["tenant_id"]
    await _seed_inbox(tenant_id, notify_seed["seller_id"], 3)
    app = _user_app(notify_seed, "seller_id", ("Sales User",))

    first = await _request(app, "GET", "/api/v1/notifications", params={"limit": 2})
    assert first.status_code == 200, first.text
    body = first.json()
    assert len(body["items"]) == 2
    assert body["next_cursor"] is not None

    second = await _request(
        app, "GET", "/api/v1/notifications", params={"limit": 2, "cursor": body["next_cursor"]}
    )
    assert [item["id"] for item in second.json()["items"]] != [item["id"] for item in body["items"]]
    assert len(second.json()["items"]) == 1
    assert second.json()["next_cursor"] is None


@pytest.mark.parametrize(
    "payload",
    [
        "nope",
        "[]",
        "[" * 15_000,
        '{"at": "0001-01-01T00:00:00+14:00", "id": "00000000-0000-0000-0000-000000000000"}',
        '{"at": "2026-03-01T10:00:00+00:00", "id": "\\ud800"}',
        '{"at": "2026-03-01T10:00:00+00:00"}',
    ],
)
async def test_inbox_bad_cursor_is_400(notify_seed: dict[str, Any], payload: str) -> None:
    app = _user_app(notify_seed, "seller_id", ("Sales User",))
    cursor = base64.urlsafe_b64encode(payload.encode()).decode()
    for changed in ("nope", cursor):
        response = await _request(app, "GET", "/api/v1/notifications", params={"cursor": changed})
        assert response.status_code == 400, response.text
        assert response.json()["errors"][0]["field"] == "cursor"


async def test_inbox_never_serves_another_users_rows(
    notify_seed: dict[str, Any],
) -> None:
    """Same tenant, different user: read and delete of a foreign id 404; the list stays empty."""
    tenant_id = notify_seed["member"]["tenant_id"]
    ids = await _seed_inbox(tenant_id, notify_seed["seller_id"], 1)
    watcher_app = _user_app(notify_seed, "watcher_id", ())

    listed = await _request(watcher_app, "GET", "/api/v1/notifications")
    assert listed.json() == {"items": [], "next_cursor": None}

    read = await _request(watcher_app, "POST", f"/api/v1/notifications/{ids[0]}/read")
    assert read.status_code == 404, read.text
    deleted = await _request(watcher_app, "DELETE", f"/api/v1/notifications/{ids[0]}")
    assert deleted.status_code == 404, deleted.text


async def test_inbox_other_tenant_sees_nothing(notify_seed: dict[str, Any]) -> None:
    """Cross-tenant: the outsider's inbox is empty and foreign ids 404."""
    tenant_id = notify_seed["member"]["tenant_id"]
    ids = await _seed_inbox(tenant_id, notify_seed["seller_id"], 1)
    outsider = notify_seed["outsider"]
    app = _app_for(outsider["tenant_id"], outsider["user_id"], ("Tenant Admin",))

    listed = await _request(app, "GET", "/api/v1/notifications")
    assert listed.json() == {"items": [], "next_cursor": None}
    read = await _request(app, "POST", f"/api/v1/notifications/{ids[0]}/read")
    assert read.status_code == 404, read.text


async def test_email_preference_api_round_trip(notify_seed: dict[str, Any]) -> None:
    """GET defaults to on; PUT off sticks; PUT on restores."""
    app = _user_app(notify_seed, "seller_id", ("Sales User",))
    assert (await _request(app, "GET", "/api/v1/notifications/email-preference")).json() == {
        "email_enabled": True
    }
    put = await _request(
        app, "PUT", "/api/v1/notifications/email-preference", json={"email_enabled": False}
    )
    assert put.status_code == 200, put.text
    assert put.json() == {"email_enabled": False}
    assert (await _request(app, "GET", "/api/v1/notifications/email-preference")).json() == {
        "email_enabled": False
    }
    back = await _request(
        app, "PUT", "/api/v1/notifications/email-preference", json={"email_enabled": True}
    )
    assert back.json() == {"email_enabled": True}


# ---------------------------------------------------------------------------
# Template overrides through the metadata API (tenant customization)
# ---------------------------------------------------------------------------
async def test_template_override_replaces_default_subject(
    notify_seed: dict[str, Any],
) -> None:
    """A tenant-owned template row wins over the shipped YAML default."""
    app = _member_app(notify_seed)
    created = await _request(
        app,
        "POST",
        "/api/v1/resource/notifications.NotificationTemplate",
        json={
            "template_key": "comment_mentioned",
            "subject": "Custom ping for {{ commenter }}",
            "body_text": "See {{ document_label }}.",
            "channels": ["in_app"],
        },
    )
    assert created.status_code == 201, created.text
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[notify_seed["seller_id"]],
        )
        subject = await conn.fetchval(
            "SELECT subject FROM notifications.notification WHERE id = $1 AND tenant_id = $2",
            _nids(result)[0],
            tenant_id,
        )
    assert subject == "Custom ping for Admin User"


async def test_template_validation_rejects_bad_channel(
    notify_seed: dict[str, Any],
) -> None:
    """The validate hook refuses unknown channels on the metadata API."""
    app = _member_app(notify_seed)
    created = await _request(
        app,
        "POST",
        "/api/v1/resource/notifications.NotificationTemplate",
        json={
            "template_key": "bogus",
            "subject": "Hi {{ commenter }}",
            "body_text": "x",
            "channels": ["smoke-signal"],
        },
    )
    assert created.status_code == 400, created.text


# ---------------------------------------------------------------------------
# Mention wiring (comments → ctx.notify)
# ---------------------------------------------------------------------------
async def test_mention_creates_inapp_notification_for_mentioned_user(
    notify_seed: dict[str, Any],
) -> None:
    """Posting a comment that mentions the seller notifies the seller
    (linked to the document) but not the author; the mention event still flows.
    """
    app = _member_app(notify_seed)
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    doc = await _request(app, "POST", f"/api/v1/resource/{NOTE}", json={"title": "Ping me"})
    assert doc.status_code == 201, doc.text
    document_id = doc.json()["id"]

    posted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{NOTE}/{document_id}/comments",
        json={"body": f"hey <b>{seller_id}</b>", "mentions": [str(seller_id)]},
    )
    assert posted.status_code == 201, posted.text

    async with _EngineScope(tenant_id) as conn:
        rows = await conn.fetch(
            "SELECT user_id, link_entity, link_id, template FROM notifications.notification"
            " WHERE tenant_id = $1",
            tenant_id,
        )
    assert [(row["user_id"], row["link_entity"], row["template"]) for row in rows] == [
        (seller_id, NOTE, "comment_mentioned")
    ]
    assert rows[0]["link_id"] == UUID(document_id)

    admin: asyncpg.Connection = notify_seed["admin"]
    events = await admin.fetch(
        "SELECT event_type FROM events.outbox WHERE tenant_id = $1", tenant_id
    )
    assert "core.Comment.mentioned" in [row["event_type"] for row in events]


# ---------------------------------------------------------------------------
# Email job against the fake relay
# ---------------------------------------------------------------------------
def _handler_ctx(tenant_id: UUID, conn: asyncpg.Connection) -> HandlerContext:
    return HandlerContext(tenant_id=tenant_id, event_id=None, connection=conn)


async def _queued_email_id(tenant_id: UUID, seller_id: UUID) -> UUID:
    async with _EngineScope(tenant_id) as conn:
        result = await notify_service.notify(
            conn,
            tenant_id=tenant_id,
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[seller_id],
            channels=["email"],
        )
        email_id = await conn.fetchval(
            "SELECT id FROM notifications.notification_email"
            " WHERE notification_id = $1 AND tenant_id = $2",
            _nids(result)[0],
            tenant_id,
        )
        assert isinstance(email_id, UUID)
        return email_id


async def test_send_email_success_marks_sent(notify_seed: dict[str, Any], smtp_env: None) -> None:
    """A queued email sends through the relay: status sent, attempts 1."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _EngineScope(tenant_id) as conn:
        await send_email(_handler_ctx(tenant_id, conn), str(email_id))
        row = await conn.fetchrow(
            "SELECT status, attempts, last_error"
            " FROM notifications.notification_email WHERE id = $1 AND tenant_id = $2",
            email_id,
            tenant_id,
        )
        assert row is not None
    assert (row["status"], row["attempts"], row["last_error"]) == ("sent", 1, None)


async def test_send_email_transient_then_success(
    notify_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 421 on the first DATA retries with backoff and then sends."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _FakeSmtpServer(data_responses=["421 try later", "250 OK"]) as server:
        monkeypatch.setenv("JUSTERP_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("JUSTERP_SMTP_PORT", str(server.port))
        monkeypatch.setenv("JUSTERP_SMTP_USE_STARTTLS", "false")
        notify_config.get_smtp_settings.cache_clear()
        try:
            async with _EngineScope(tenant_id) as conn:
                await send_email(_handler_ctx(tenant_id, conn), str(email_id))
                failed = await conn.fetchrow(
                    "SELECT status, attempts FROM notifications.notification_email"
                    " WHERE id = $1 AND tenant_id = $2",
                    email_id,
                    tenant_id,
                )
                assert failed is not None
            assert (failed["status"], failed["attempts"]) == ("failed", 1)
            async with _EngineScope(tenant_id) as conn:
                await send_email(_handler_ctx(tenant_id, conn), str(email_id))
                done = await conn.fetchrow(
                    "SELECT status, attempts FROM notifications.notification_email"
                    " WHERE id = $1 AND tenant_id = $2",
                    email_id,
                    tenant_id,
                )
                assert done is not None
        finally:
            notify_config.get_smtp_settings.cache_clear()
        assert (done["status"], done["attempts"]) == ("sent", 2)
        assert len(server.messages) == 1
        assert "Admin User" in server.messages[0]["data"]


class _Away(DatabaseIdentityDirectory):
    """A sign-in service that does not answer."""

    async def users(self, user_ids: Any) -> Any:
        raise errors.IntegrationError("the sign-in service does not answer")


async def test_an_email_survives_the_sign_in_service_being_away(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    """Neither what the caller saves nor the email is lost (issue #397)."""
    tenant_id, seller_id = notify_seed["member"]["tenant_id"], notify_seed["seller_id"]

    async def state() -> tuple[Any, ...]:
        async with _EngineScope(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT status, attempts, to_email, last_error"
                " FROM notifications.notification_email WHERE id = $1 AND tenant_id = $2",
                email_id,
                tenant_id,
            )
        assert row is not None
        return tuple(row)

    async def send() -> None:
        async with _EngineScope(tenant_id) as conn:
            await send_email(_handler_ctx(tenant_id, conn), str(email_id))

    set_identity_directory(_Away())
    try:
        email_id = await _queued_email_id(tenant_id, seller_id)
        assert await state() == ("queued", 0, "", None)
        await send()
        status, attempts, address, error = await state()
        assert (status, attempts, address) == ("failed", 1, "")
        assert "does not answer" in error
    finally:
        set_identity_directory(DatabaseIdentityDirectory())
    await send()
    address = f"res54api-seller-{seller_id.hex}@test.example"
    assert await state() == ("sent", 2, address, None)


async def test_an_email_to_somebody_without_an_address_goes_dead(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    """Such as a member who was removed before it was sent."""
    tenant_id, seller_id = notify_seed["member"]["tenant_id"], notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _EngineScope(tenant_id) as conn:
        await conn.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            tenant_id,
            seller_id,
        )
        await send_email(_handler_ctx(tenant_id, conn), str(email_id))
        row = await conn.fetchrow(
            "SELECT status, last_error FROM notifications.notification_email"
            " WHERE id = $1 AND tenant_id = $2",
            email_id,
            tenant_id,
        )
    assert row is not None
    assert tuple(row) == ("dead", "no email address for this user")


class _Smuggler(DatabaseIdentityDirectory):
    """Knows an address that would add a header of its own."""

    async def users(self, user_ids: Any) -> dict[UUID, IdentityUser]:
        known = await super().users(user_ids)
        return {
            user_id: replace(user, email="a@test.example\r\nBcc: b@test.example")
            for user_id, user in known.items()
        }


async def test_an_address_with_a_line_break_gets_nothing(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    tenant_id, seller_id = notify_seed["member"]["tenant_id"], notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    set_identity_directory(_Smuggler())
    try:
        async with _EngineScope(tenant_id) as conn:
            await send_email(_handler_ctx(tenant_id, conn), str(email_id))
            row = await conn.fetchrow(
                "SELECT status, to_email, last_error FROM notifications.notification_email"
                " WHERE id = $1 AND tenant_id = $2",
                email_id,
                tenant_id,
            )
    finally:
        set_identity_directory(DatabaseIdentityDirectory())
    assert row is not None
    assert tuple(row) == ("dead", "", "no email address for this user")


async def test_send_email_permanent_refusal_goes_dead(
    notify_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 5xx refusal never retries: the row goes dead with a safe error."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _FakeSmtpServer(data_responses=["550 no such user"]) as server:
        monkeypatch.setenv("JUSTERP_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("JUSTERP_SMTP_PORT", str(server.port))
        monkeypatch.setenv("JUSTERP_SMTP_USE_STARTTLS", "false")
        notify_config.get_smtp_settings.cache_clear()
        try:
            async with _EngineScope(tenant_id) as conn:
                await send_email(_handler_ctx(tenant_id, conn), str(email_id))
                row = await conn.fetchrow(
                    "SELECT status, attempts, last_error FROM notifications.notification_email"
                    " WHERE id = $1 AND tenant_id = $2",
                    email_id,
                    tenant_id,
                )
                assert row is not None
        finally:
            notify_config.get_smtp_settings.cache_clear()
    assert row["status"] == "dead"
    assert row["attempts"] == 1
    assert "550" in (row["last_error"] or "")


async def test_send_email_dead_after_max_attempts(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    """The last attempt (connection refused) goes dead instead of requeueing."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _EngineScope(tenant_id) as conn:
        await conn.execute(
            "UPDATE notifications.notification_email SET attempts = $1"
            " WHERE id = $2 AND tenant_id = $3",
            MAX_ATTEMPTS - 1,
            email_id,
            tenant_id,
        )
    import socket as _socket

    closed = _socket.socket()
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    os.environ["JUSTERP_SMTP_PORT"] = str(closed_port)
    notify_config.get_smtp_settings.cache_clear()
    try:
        async with _EngineScope(tenant_id) as conn:
            await send_email(_handler_ctx(tenant_id, conn), str(email_id))
            row = await conn.fetchrow(
                "SELECT status, attempts, last_error"
                " FROM notifications.notification_email WHERE id = $1 AND tenant_id = $2",
                email_id,
                tenant_id,
            )
            assert row is not None
    finally:
        notify_config.get_smtp_settings.cache_clear()
    assert row["status"] == "dead"
    assert row["attempts"] == MAX_ATTEMPTS
    assert row["last_error"] is not None
    assert "attacker" not in row["last_error"].lower()


async def test_send_email_opt_out_goes_dead_without_sending(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    """Opt-out between queue and send: dead, and the relay sees nothing."""
    tenant_id = notify_seed["member"]["tenant_id"]
    seller_id = notify_seed["seller_id"]
    email_id = await _queued_email_id(tenant_id, seller_id)
    async with _EngineScope(tenant_id) as conn:
        await notify_service.set_email_opt_out(
            conn, tenant_id=tenant_id, user_id=seller_id, opted_out=True
        )
        await send_email(_handler_ctx(tenant_id, conn), str(email_id))
        row = await conn.fetchrow(
            "SELECT status, last_error FROM notifications.notification_email"
            " WHERE id = $1 AND tenant_id = $2",
            email_id,
            tenant_id,
        )
        assert row is not None
    assert row["status"] == "dead"
    assert "opted out" in (row["last_error"] or "")


async def test_send_email_unknown_id_is_dropped(
    notify_seed: dict[str, Any], smtp_env: None
) -> None:
    """A job for a pruned row returns normally (runner archives it)."""
    tenant_id = notify_seed["member"]["tenant_id"]
    async with _EngineScope(tenant_id) as conn:
        await send_email(_handler_ctx(tenant_id, conn), str(uuid.uuid4()))


async def test_deliver_rejects_header_injection_without_network() -> None:
    """Newlines in subject or addresses fail before any socket opens."""
    with pytest.raises(ValueError):
        delivery.deliver_email_message(
            host="127.0.0.1",
            port=1,
            username=None,
            password=None,
            use_starttls=False,
            timeout_seconds=1.0,
            from_address="erp@test.example",
            to_address="seller@test.example",
            subject="Hi\r\nBcc: evil@x.example",
            body_text="x",
            body_html=None,
        )
    with pytest.raises(ValueError):
        delivery.deliver_email_message(
            host="127.0.0.1",
            port=1,
            username=None,
            password=None,
            use_starttls=False,
            timeout_seconds=1.0,
            from_address="erp@test.example",
            to_address="seller@test.example\nBcc: evil@x.example",
            subject="Hi",
            body_text="x",
            body_html=None,
        )


_PERSON = uuid.uuid4()


@pytest.mark.parametrize(
    ("how", "goes"),
    [
        ({"link_entity": "crm.Lead", "link_id": _PERSON}, True),
        ({"link_entity": "crm.Lead", "link_id": uuid.uuid4()}, False),
        # Without a link nobody can tell whom the text quotes.
        ({}, True),
        ({"link_page": "/app/files"}, True),
        ({"link_page": "/app/files", "records": ()}, False),
        ({"records": (record_name("crm.Lead", _PERSON),)}, True),
    ],
)
async def test_an_anonymization_removes_the_texts_that_may_quote_the_record(
    notify_seed: dict[str, Any], how: dict[str, Any], goes: bool
) -> None:
    member = notify_seed["member"]
    async with _EngineScope(member["tenant_id"]) as conn:
        await notify_service.notify(
            conn,
            tenant_id=member["tenant_id"],
            template="comment_mentioned",
            context=_MENTION_CONTEXT,
            recipients=[member["user_id"]],
            **how,
        )
        records = {"crm.Lead": [_PERSON]}
        emptied = await forget_copies(conn, tenant_id=member["tenant_id"], records=records)
    assert emptied == int(goes)
    app = _app_for(member["tenant_id"], member["user_id"], ("Tenant Admin",))
    (item,) = (await _request(app, "GET", "/api/v1/notifications")).json()["items"]
    assert (item["emptied_at"] is not None, item["body_text"] == "") == (goes, goes)


async def test_an_email_without_its_text_is_not_sent(
    notify_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = notify_seed["member"]["tenant_id"]
    email_id = await _queued_email_id(tenant_id, notify_seed["seller_id"])
    async with _FakeSmtpServer() as server, _EngineScope(tenant_id) as conn:
        monkeypatch.setenv("JUSTERP_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("JUSTERP_SMTP_PORT", str(server.port))
        monkeypatch.setenv("JUSTERP_SMTP_USE_STARTTLS", "false")
        notify_config.get_smtp_settings.cache_clear()
        await forget_copies(conn, tenant_id=tenant_id, records={"crm.Lead": [_PERSON]})
        await send_email(_handler_ctx(tenant_id, conn), str(email_id))
        row = await conn.fetchrow(
            "SELECT status, body_text, subject FROM notifications.notification_email"
            " WHERE id = $1 AND tenant_id = $2",
            email_id,
            tenant_id,
        )
    notify_config.get_smtp_settings.cache_clear()
    assert tuple(row) == ("dead", "", "")
    assert server.messages == []
