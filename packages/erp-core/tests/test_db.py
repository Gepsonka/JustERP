"""Tests for erp_core.db: tenant-scoped transactions (ARCHITECTURE.md §6.4, §11, §15.1).

Integration tests against the shared local database (no resets): every test
seeds its own tenant/users under unique ids and deletes them afterwards.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import Table, TenantConnection, TenantScopeError, insert
from erp_core.data.publish import publish
from erp_core.db import (
    EngineTransaction,
    MembershipRevokedError,
    close_pool,
    engine_transaction_for,
    engine_transaction_for_job,
    get_pool,
)
from erp_core.errors import TenantSuspendedError
from erp_core.kernel.audit import current_actor
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

#: A kernel entity table, as the write layer sees it (audited by the kernel hook).
_COMPANY = Table("core.company", columns=("name", "company_name"), register=False)


@dataclass
class SeedTenant:
    """Ids seeded for one test tenant (unique per test)."""

    tenant_id: UUID
    user_id: UUID
    role_id: UUID


@dataclass
class SeedState:
    """Tracks everything a test seeds so teardown can delete it."""

    admin: asyncpg.Connection
    tenants: list[SeedTenant] = field(default_factory=list)
    service_auth_ids: list[UUID] = field(default_factory=list)
    auth_ids: list[UUID] = field(default_factory=list)

    async def make_user_tenant(self, *, member: bool = True) -> SeedTenant:
        """Seed tenant + auth user + core.user + role (+ membership)."""
        tenant_id = uuid.uuid4()
        user_id = uuid.uuid4()
        role_id = uuid.uuid4()
        email = f"issue5-{user_id.hex}@test.example"
        slug = f"t5-{tenant_id.hex[:12]}"
        await create_identity_user(self.admin, user_id, email)
        await self.admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"Issue5 {slug}",
            slug,
        )
        await self.admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        await self.admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
            role_id,
            tenant_id,
        )
        if member:
            await self.admin.execute(
                "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                tenant_id,
                user_id,
                role_id,
            )
        seed = SeedTenant(tenant_id=tenant_id, user_id=user_id, role_id=role_id)
        self.tenants.append(seed)
        self.auth_ids.append(user_id)
        return seed

    async def make_service_account(self, tenant_id: UUID, *, enabled: bool) -> UUID:
        """Seed one service account (auth user + core.service_account row)."""
        auth_id = uuid.uuid4()
        await create_identity_user(self.admin, auth_id, f"svc5-{auth_id.hex}@test.example")
        await self.admin.execute(
            "INSERT INTO core.service_account (tenant_id, auth_user_id, enabled, name)"
            " VALUES ($1, $2, $3, 'issue-5 ' || gen_random_uuid())",
            tenant_id,
            auth_id,
            enabled,
        )
        self.service_auth_ids.append(auth_id)
        self.auth_ids.append(auth_id)
        return auth_id

    async def cleanup(self) -> None:
        """Delete every seeded row (reverse dependency order)."""
        for seed in self.tenants:
            await self.admin.execute(
                "DELETE FROM events.outbox WHERE tenant_id = $1", seed.tenant_id
            )
            await self.admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", seed.tenant_id
            )
            await self.admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", seed.tenant_id
            )
            await self.admin.execute(
                "DELETE FROM core.service_account WHERE tenant_id = $1", seed.tenant_id
            )
            await self.admin.execute("DELETE FROM core.role WHERE tenant_id = $1", seed.tenant_id)
            # Last: the audit hooks on role/user_role fire during teardown,
            # so their rows are cleaned up here too.
            await self.admin.execute(
                "DELETE FROM audit.change_log WHERE tenant_id = $1", seed.tenant_id
            )
            await self.admin.execute('DELETE FROM core."user" WHERE id = $1', seed.user_id)
            await self.admin.execute("DELETE FROM core.tenant WHERE id = $1", seed.tenant_id)
        for auth_id in self.auth_ids:
            await delete_identity_user(self.admin, auth_id)


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[SeedState]:
    admin = await asyncpg.connect(ADMIN_DSN)
    state = SeedState(admin=admin)
    try:
        yield state
    finally:
        try:
            await state.cleanup()
        finally:
            await admin.close()


@pytest_asyncio.fixture
async def _pool_teardown() -> AsyncIterator[None]:
    yield
    await close_pool()


async def test_transaction_scopes_connection_to_tenant_and_sets_user(
    seed: SeedState, _pool_teardown: None
) -> None:
    member = await seed.make_user_tenant()
    async with engine_transaction_for(
        user_id=str(member.user_id),
        tenant_id=str(member.tenant_id),
        principal_type="user",
    ) as tx:
        connection = tx.connection
        actor = current_actor()
        user_setting = await connection.fetchval("SELECT current_setting('app.user_id', true)")
        tenant_setting = await connection.fetchval("SELECT current_setting('app.tenant_id', true)")

    # Isolation is the connection's tenant (issue #343) and the audit actor
    # is Python context (issue #357): no session setting carries either.
    assert isinstance(connection, TenantConnection)
    assert connection.tenant_id == member.tenant_id
    assert tx.tenant_id == member.tenant_id
    assert actor == member.user_id
    assert current_actor() is None
    assert user_setting in (None, "")
    assert tenant_setting in (None, "")


async def test_tenant_connection_refuses_unscoped_and_foreign_statements(
    seed: SeedState, _pool_teardown: None
) -> None:
    member = await seed.make_user_tenant()
    other = await seed.make_user_tenant()
    async with engine_transaction_for(
        user_id=str(member.user_id),
        tenant_id=str(member.tenant_id),
        principal_type="user",
    ) as tx:
        own = await tx.connection.fetchval(
            "SELECT count(*) FROM core.company WHERE tenant_id = $1", member.tenant_id
        )
        with pytest.raises(TenantScopeError, match="no tenant predicate"):
            await tx.connection.fetchval("SELECT count(*) FROM core.company")
        with pytest.raises(TenantScopeError, match="not bound to the scoped tenant"):
            await tx.connection.fetchval(
                "SELECT count(*) FROM core.company WHERE tenant_id = $1", other.tenant_id
            )
        with pytest.raises(TenantScopeError, match="not bound to the scoped tenant"):
            await tx.connection.fetchval(
                "SELECT count(*) FROM core.tenant WHERE id = $1", other.tenant_id
            )

    assert own is not None


async def test_rollback_discards_document_audit_and_outbox(
    seed: SeedState, _pool_teardown: None
) -> None:
    member = await seed.make_user_tenant()
    doc_name = f"TEST-{uuid.uuid4().hex}"
    with pytest.raises(RuntimeError, match="boom"):
        async with engine_transaction_for(
            user_id=str(member.user_id),
            tenant_id=str(member.tenant_id),
            principal_type="user",
        ) as tx:
            doc_id = await tx.connection.fetchval(
                "INSERT INTO core.company (tenant_id, name, company_name)"
                " VALUES ($1, $2, $3) RETURNING id",
                member.tenant_id,
                doc_name,
                "Rollback Co",
            )
            await tx.connection.execute(
                "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id)"
                " VALUES ($1, 'core.Company.created', 'core.Company', $2)",
                member.tenant_id,
                doc_id,
            )
            raise RuntimeError("boom")

    assert (
        await seed.admin.fetchval(
            "SELECT count(*) FROM core.company WHERE tenant_id = $1 AND name = $2",
            member.tenant_id,
            doc_name,
        )
        == 0
    )
    assert (
        await seed.admin.fetchval(
            "SELECT count(*) FROM events.outbox WHERE tenant_id = $1", member.tenant_id
        )
        == 0
    )
    # Scoped to the rolled-back document: membership seeding commits its
    # own role/user_role audit rows, which the rollback must not erase.
    assert (
        await seed.admin.fetchval(
            "SELECT count(*) FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = 'core.company'",
            member.tenant_id,
        )
        == 0
    )


async def test_commit_persists_document_audit_and_outbox(
    seed: SeedState, _pool_teardown: None
) -> None:
    member = await seed.make_user_tenant()
    doc_name = f"TEST-{uuid.uuid4().hex}"
    async with engine_transaction_for(
        user_id=str(member.user_id),
        tenant_id=str(member.tenant_id),
        principal_type="user",
    ) as tx:
        company = await insert(
            tx.connection, _COMPANY, {"name": doc_name, "company_name": "Commit Co"}
        )
        doc_id = company["id"]
        await tx.connection.execute(
            "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id)"
            " VALUES ($1, 'core.Company.created', 'core.Company', $2)",
            member.tenant_id,
            doc_id,
        )

    assert doc_id is not None
    assert await seed.admin.fetchval("SELECT count(*) FROM core.company WHERE id = $1", doc_id) == 1
    assert (
        await seed.admin.fetchval(
            "SELECT count(*) FROM events.outbox WHERE document_id = $1", doc_id
        )
        == 1
    )
    audit = await seed.admin.fetchrow(
        "SELECT entity, action, actor FROM audit.change_log WHERE document_id = $1", doc_id
    )
    assert audit is not None
    assert audit["entity"] == "core.company"
    assert audit["action"] == "insert"
    assert audit["actor"] == member.user_id


async def test_after_commit_runs_on_commit_in_order(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    calls: list[str] = []
    async with engine_transaction_for(
        user_id=str(member.user_id),
        tenant_id=str(member.tenant_id),
        principal_type="user",
    ) as tx:
        tx.on_commit(lambda: calls.append("sync-first"))
        tx.on_commit(_append_async(calls, "async-second"))

    assert calls == ["sync-first", "async-second"]


def _append_async(calls: list[str], label: str) -> Callable[[], Awaitable[None]]:
    async def _append() -> None:
        calls.append(label)

    return _append


async def test_after_commit_skipped_on_rollback(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    calls: list[str] = []
    with pytest.raises(RuntimeError, match="boom"):
        async with engine_transaction_for(
            user_id=str(member.user_id),
            tenant_id=str(member.tenant_id),
            principal_type="user",
        ) as tx:
            tx.on_commit(lambda: calls.append("must-not-run"))
            raise RuntimeError("boom")

    assert calls == []


async def test_a_stray_cancelled_error_after_the_commit_is_only_logged(
    seed: SeedState, _pool_teardown: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody asked for it, and the work is saved (issue #403)."""
    member = await seed.make_user_tenant()
    calls: list[str] = []

    async def stray() -> None:
        raise asyncio.CancelledError

    async with engine_transaction_for(
        user_id=str(member.user_id), tenant_id=str(member.tenant_id)
    ) as tx:
        tx.on_commit(stray)
        tx.on_commit(lambda: calls.append("next"))

    assert calls == ["next"]
    assert "after_commit callback failed" in caplog.text


async def test_a_requested_cancellation_after_the_commit_is_raised(
    seed: SeedState, _pool_teardown: None
) -> None:
    member = await seed.make_user_tenant()
    waiting = asyncio.Event()

    async def wait_for_ever() -> None:
        waiting.set()
        await asyncio.Event().wait()

    async def request() -> None:
        async with engine_transaction_for(
            user_id=str(member.user_id), tenant_id=str(member.tenant_id)
        ) as tx:
            tx.on_commit(wait_for_ever)

    task = asyncio.create_task(request())
    async with asyncio.timeout(10):
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_after_commit_runs_once_the_connection_is_back(
    seed: SeedState, _pool_teardown: None
) -> None:
    """A callback may take a connection without the request holding a second one."""
    member = await seed.make_user_tenant()
    pool = await get_pool()
    idle: list[bool] = []
    async with engine_transaction_for(
        user_id=str(member.user_id), tenant_id=str(member.tenant_id)
    ) as tx:
        tx.on_commit(lambda: idle.append(pool.get_idle_size() == pool.get_size()))

    assert idle == [True]


async def _insert_company(tx: EngineTransaction, tenant_id: UUID) -> None:
    await insert(
        tx.connection,
        _COMPANY,
        {"name": "T409", "company_name": "Commit"},
        tenant_id=tenant_id,
    )


async def _companies(seed: SeedState, tenant_id: UUID) -> int:
    count = await seed.admin.fetchval(
        "SELECT count(*) FROM core.company WHERE tenant_id = $1", tenant_id
    )
    return int(count)


async def test_a_connection_lost_after_the_commit_does_not_fail_the_save(
    seed: SeedState, _pool_teardown: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = await seed.make_user_tenant()
    pool = await get_pool()
    calls: list[str] = []

    async def _lost(_connection: object) -> None:
        raise ConnectionResetError("lost while resetting")

    async with engine_transaction_for(
        user_id=str(member.user_id), tenant_id=str(member.tenant_id)
    ) as tx:
        await _insert_company(tx, member.tenant_id)
        tx.on_commit(lambda: calls.append("ran"))
        monkeypatch.setattr(pool, "_reset", _lost)

    assert calls == ["ran"]
    assert await _companies(seed, member.tenant_id) == 1


async def test_cancellation_during_the_commit_still_saves_and_publishes(
    seed: SeedState, _pool_teardown: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted COMMIT would leave its outcome unknown and publish nothing."""
    member = await seed.make_user_tenant()
    committing, proceed = asyncio.Event(), asyncio.Event()
    real_commit = asyncpg.transaction.Transaction.commit
    published: list[str] = []

    async def _slow_commit(transaction: asyncpg.transaction.Transaction) -> None:
        committing.set()
        await proceed.wait()
        await real_commit(transaction)

    async def _record(_raw: object, messages: list[tuple[str, str]]) -> None:
        published.extend(channel for channel, _ in messages)

    monkeypatch.setattr(asyncpg.transaction.Transaction, "commit", _slow_commit)
    monkeypatch.setattr("erp_core.data.publish._send", _record)

    async def _save() -> None:
        async with engine_transaction_for(
            user_id=str(member.user_id), tenant_id=str(member.tenant_id)
        ) as tx:
            await _insert_company(tx, member.tenant_id)
            await publish(tx.connection, "t409")

    task = asyncio.create_task(_save())
    async with asyncio.timeout(10):
        await committing.wait()
    task.cancel()
    await asyncio.wait({task}, timeout=0.1)
    assert not task.done(), "the commit was interrupted"
    proceed.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await _companies(seed, member.tenant_id) == 1
    assert published == ["t409"]
    pool = await get_pool()
    assert pool.get_idle_size() == pool.get_size()


async def test_revoked_user_membership_is_rejected(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    # Sanity: membership present, the transaction opens.
    async with engine_transaction_for(
        user_id=str(member.user_id),
        tenant_id=str(member.tenant_id),
        principal_type="user",
    ):
        pass
    # Revoke: the same token must now fail before expiry (§15.1).
    await seed.admin.execute(
        "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
        member.tenant_id,
        member.user_id,
    )
    with pytest.raises(MembershipRevokedError, match="no longer a member"):
        async with engine_transaction_for(
            user_id=str(member.user_id),
            tenant_id=str(member.tenant_id),
            principal_type="user",
        ):
            pytest.fail("revoked user must not enter the transaction")


async def test_user_without_membership_is_rejected(seed: SeedState, _pool_teardown: None) -> None:
    outsider = await seed.make_user_tenant(member=False)
    with pytest.raises(MembershipRevokedError, match="no longer a member"):
        async with engine_transaction_for(
            user_id=str(outsider.user_id),
            tenant_id=str(outsider.tenant_id),
            principal_type="user",
        ):
            pytest.fail("non-member must not enter the transaction")


async def test_unusable_ids_are_rejected(_pool_teardown: None) -> None:
    with pytest.raises(MembershipRevokedError, match="unusable"):
        async with engine_transaction_for(
            user_id="not-a-uuid",
            tenant_id="tenant-abc",
            principal_type="user",
        ):
            pytest.fail("unusable ids must not enter the transaction")


async def test_enabled_service_account_is_accepted(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    auth_id = await seed.make_service_account(member.tenant_id, enabled=True)
    async with engine_transaction_for(
        user_id=str(auth_id),
        tenant_id=str(member.tenant_id),
        principal_type="service",
    ) as tx:
        scoped_to = tx.connection.tenant_id

    assert scoped_to == member.tenant_id


async def test_disabled_service_account_is_rejected(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    auth_id = await seed.make_service_account(member.tenant_id, enabled=False)
    with pytest.raises(MembershipRevokedError, match="disabled or unknown"):
        async with engine_transaction_for(
            user_id=str(auth_id),
            tenant_id=str(member.tenant_id),
            principal_type="service",
        ):
            pytest.fail("disabled service account must not enter the transaction")


async def test_no_transaction_starts_in_a_suspended_tenant(
    seed: SeedState, _pool_teardown: None
) -> None:
    """Also for a request that was let in just before."""
    member = await seed.make_user_tenant()
    auth_id = await seed.make_service_account(member.tenant_id, enabled=True)
    await seed.admin.execute(
        "UPDATE core.tenant SET status = 'suspended' WHERE id = $1", member.tenant_id
    )
    with pytest.raises(TenantSuspendedError):
        async with engine_transaction_for(
            user_id=str(auth_id), tenant_id=str(member.tenant_id), principal_type="service"
        ):
            pytest.fail("nothing may be done in a suspended tenant")


async def test_unknown_service_account_is_rejected(seed: SeedState, _pool_teardown: None) -> None:
    member = await seed.make_user_tenant()
    with pytest.raises(MembershipRevokedError, match="disabled or unknown"):
        async with engine_transaction_for(
            user_id=str(uuid.uuid4()),
            tenant_id=str(member.tenant_id),
            principal_type="service",
        ):
            pytest.fail("unknown service account must not enter the transaction")


def test_resolve_database_url_prefers_the_explicit_value(monkeypatch: pytest.MonkeyPatch) -> None:
    from erp_core.db import resolve_database_url

    monkeypatch.setenv("DATABASE_URL", "postgresql://env/db")
    assert resolve_database_url("postgresql://flag/db") == "postgresql://flag/db"
    assert resolve_database_url("") == "postgresql://env/db"


def test_resolve_database_url_refuses_when_nothing_names_a_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from erp_core.db import MissingDatabaseUrlError, resolve_database_url

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(MissingDatabaseUrlError, match="set DATABASE_URL"):
        resolve_database_url("")


async def test_a_slow_connect_without_a_limit_stays_a_timeout() -> None:
    class SlowPool:
        async def acquire(self, **_limit: Any) -> None:
            raise TimeoutError("connecting took too long")

    with pytest.raises(TimeoutError, match="connecting took too long"):
        async with engine_transaction_for_job(tenant_id=uuid.uuid4(), pool=SlowPool()):
            pass
