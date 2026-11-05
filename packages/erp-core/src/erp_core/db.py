"""Engine database pool and per-request transaction context.

``ARCHITECTURE.md`` §6.4, §6.6, §11: every request runs in one transaction on
the ``erp_engine`` role (which has no ``BYPASSRLS``) with ``app.tenant_id`` /
``app.user_id`` set transaction-locally. A connection that never sets the
context sees no rows (RLS).

Pooler note (§6.6): when connecting through Supavisor in transaction mode,
asyncpg prepared statements must be disabled, hence
``statement_cache_size=0`` below. With session mode / a direct connection
the setting is harmless.
"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import asyncpg
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_core.outbox import emit_event

if TYPE_CHECKING:  # runtime uses lazy imports to avoid import cycles
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

__all__ = [
    "AfterCommitCallback",
    "EngineSettings",
    "EngineTransaction",
    "MembershipRevokedError",
    "close_pool",
    "engine_transaction_for",
    "get_naming_pool",
    "get_pool",
    "is_member_active",
    "list_user_tenants",
    "update_active_tenant",
]

logger = logging.getLogger(__name__)

#: Connection handed out by :func:`get_pool`. ``Pool.acquire()`` returns a
#: ``PoolConnectionProxy`` (not a ``Connection``), so both are accepted.
#: (asyncpg ships no type stubs, so this resolves to ``Any`` under mypy;
#: every use is still annotated at our boundary.)
type EngineConnection = asyncpg.Connection | asyncpg.pool.PoolConnectionProxy

#: Callbacks run after the transaction commits (§11 step 17: cache busts,
#: realtime hints). They run outside any transaction, so callbacks that need
#: the database must acquire their own connection.
AfterCommitCallback = Callable[[], "Awaitable[None] | None"]


class MembershipRevokedError(ValueError):
    """A verified JWT no longer authorizes its tenant.

    Raised when the token's user is no longer a member of the token's tenant
    (``core.user_role``), the service account is disabled or missing
    (``core.service_account``), or the ids are not usable UUIDs. The API maps
    this to 401 so revocation takes effect before token expiry (§15.1).
    """


class EngineSettings(BaseSettings):
    """Engine pool settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True)

    database_url: SecretStr = Field(
        default=SecretStr("postgresql://erp_engine:postgres@127.0.0.1:54322/postgres"),
        validation_alias="ENGINE_DATABASE_URL",
    )


_pool: asyncpg.Pool | None = None

#: Pool used only for default-mode naming allocation (issue #27). It must
#: stay separate from the request pool: every create already holds a request
#: connection when it allocates a name, so sharing one pool of 10 would
#: deadlock 10 concurrent creates waiting on an 11th connection. This pool
#: is only ever held for one short statement, so it cannot deadlock itself.
_naming_pool: asyncpg.Pool | None = None

#: Guards pool installation only — never held across an await, so unlike an
#: ``asyncio.Lock`` it cannot bind to one event loop and then explode on the
#: next (pytest gives every test a fresh loop; concurrent pool creation must
#: survive that). A lost creation race just closes the spare pool.
_install_lock = threading.Lock()


async def _create_engine_pool(
    resolved: EngineSettings, *, min_size: int, max_size: int
) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        resolved.database_url.get_secret_value(),
        min_size=min_size,
        max_size=max_size,
        # §6.6: prepared statements break under Supavisor in
        # transaction mode; harmless for session/direct connections.
        statement_cache_size=0,
    )


async def get_pool(settings: EngineSettings | None = None) -> asyncpg.Pool:
    """Return the process-wide ``erp_engine`` pool, creating it on first use."""
    global _pool
    if _pool is None:
        resolved = settings or EngineSettings()
        fresh = await _create_engine_pool(resolved, min_size=1, max_size=10)
        with _install_lock:
            if _pool is None:
                _pool = fresh
                return fresh
        await fresh.close()
    assert _pool is not None
    return _pool


async def get_naming_pool(settings: EngineSettings | None = None) -> asyncpg.Pool:
    """Return the dedicated naming-allocation pool, creating it on first use.

    Same DSN, role, and settings as the request pool; small on purpose —
    default-mode allocation holds a connection for a single upsert."""
    global _naming_pool
    if _naming_pool is None:
        resolved = settings or EngineSettings()
        fresh = await _create_engine_pool(resolved, min_size=1, max_size=4)
        with _install_lock:
            if _naming_pool is None:
                _naming_pool = fresh
                return fresh
        await fresh.close()
    assert _naming_pool is not None
    return _naming_pool


async def close_pool() -> None:
    """Close the process-wide pools (FastAPI lifespan shutdown, tests)."""
    global _pool, _naming_pool
    pool, _pool = _pool, None
    naming_pool, _naming_pool = _naming_pool, None
    if pool is not None:
        await pool.close()
    if naming_pool is not None:
        await naming_pool.close()


class EngineTransaction:
    """One request transaction on a tenant-scoped ``erp_engine`` connection.

    Register post-commit work with :meth:`on_commit`; callbacks run once, in
    registration order, only after the transaction commits. They never run
    after a rollback. A failing callback is logged and does not block the
    remaining callbacks: the transaction has already committed, so there is
    nothing left to roll back.
    """

    def __init__(self, connection: EngineConnection, *, tenant_id: UUID | None = None) -> None:
        self._connection = connection
        self._tenant_id = tenant_id
        self._after_commit: list[AfterCommitCallback] = []

    @property
    def connection(self) -> EngineConnection:
        """The underlying tenant-scoped connection (still inside the transaction)."""
        return self._connection

    @property
    def features(self) -> FeaturesView:
        """Tenant-scoped feature facade for this request (``ARCHITECTURE.md`` §9.12).

        ``await tx.features.available("id")`` and ``await tx.features.call(...)``
        never raise for an absent provider. Enablement loads from
        ``meta.tenant_module`` on this transaction's connection on first use
        (then cached per process and tenant until invalidated).
        """
        from erp_core.modules.features import features_for

        connection = self._connection
        tenant_id = self._tenant_id

        async def _load_enabled() -> set[str]:
            if tenant_id is None:
                return set()
            rows = await connection.fetch(
                "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
                tenant_id,
            )
            return {str(row["module"]) for row in rows}

        return features_for(
            str(tenant_id) if tenant_id is not None else "",
            enabled_loader=_load_enabled,
        )

    @property
    def services(self) -> ServiceRegistry:
        """Process-wide services; ``services.optional(name)`` never raises."""
        from erp_core.services import get_service_registry

        return get_service_registry()

    def on_commit(self, callback: AfterCommitCallback) -> None:
        """Register ``callback`` to run once after a successful commit."""
        self._after_commit.append(callback)

    async def emit(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        entity_key: str | None = None,
        document_id: UUID | None = None,
    ) -> UUID:
        """Write one outbox row in this transaction (ARCHITECTURE.md §13.1).

        The row is dispatched only if the transaction commits; a rollback
        discards it. Returns the row id (the ``event_id`` for idempotency).
        """
        tenant_id = self._tenant_id
        if tenant_id is None:
            tenant_id = await self._connection.fetchval(
                "SELECT nullif(current_setting('app.tenant_id', true), '')::uuid"
            )
        if tenant_id is None:
            raise MembershipRevokedError("no tenant context set for this transaction")
        return await emit_event(
            self._connection,
            tenant_id=tenant_id,
            event_type=event_type,
            payload=payload,
            entity_key=entity_key,
            document_id=document_id,
        )

    async def _run_after_commit(self) -> None:
        for callback in list(self._after_commit):
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("after_commit callback failed; continuing")


async def _enforce_membership(
    connection: EngineConnection,
    *,
    user_id: str,
    tenant_id: str,
    principal_type: Literal["user", "service"],
) -> None:
    """Reject tokens whose tenant access was revoked (§15.1).

    Runs inside the tenant-scoped transaction, so RLS confines every check
    to the token's own tenant: a user proves membership with a visible
    ``core.user_role`` row, a service account with an enabled
    ``core.service_account`` row.
    """
    try:
        tenant_uuid = UUID(tenant_id)
        user_uuid = UUID(user_id)
    except ValueError as exc:
        raise MembershipRevokedError(f"unusable tenant or user id: {exc}") from exc
    if principal_type == "service":
        row = await connection.fetchrow(
            "SELECT enabled FROM core.service_account WHERE auth_user_id = $1 AND tenant_id = $2",
            user_uuid,
            tenant_uuid,
        )
        if row is None or not row["enabled"]:
            raise MembershipRevokedError("service account is disabled or unknown")
        return
    member = await connection.fetchval(
        "SELECT EXISTS (SELECT 1 FROM core.user_role WHERE tenant_id = $1 AND user_id = $2)",
        tenant_uuid,
        user_uuid,
    )
    if not member:
        raise MembershipRevokedError("user is no longer a member of the tenant")
    if not await is_member_active(connection, tenant_id=tenant_uuid, user_id=user_uuid):
        raise MembershipRevokedError("user is deactivated in this tenant")


async def is_member_active(
    connection: EngineConnection,
    *,
    tenant_id: UUID | str,
    user_id: UUID | str,
) -> bool:
    """Whether ``(tenant_id, user_id)`` may act (issue #215).

    Deactivation flips ``core.tenant_member.is_active`` but keeps the
    ``core.user_role`` rows as history, so the membership check must consult
    this flag too. A missing row (predating the 0041 backfill) counts as
    active.
    """
    row = await connection.fetchval(
        "SELECT is_active FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",
        UUID(str(tenant_id)),
        UUID(str(user_id)),
    )
    return bool(row) if row is not None else True


async def current_roles_for(
    connection: EngineConnection,
    *,
    tenant_id: UUID | str,
    user_id: UUID | str,
) -> tuple[str, ...]:
    """Current role names for ``(tenant_id, user_id)`` from ``core.user_role``.

    The JWT ``roles`` claim is only a hint (§15.4, issue #92): the engine
    resolves roles from the database on every request, so role and Role
    Profile changes apply to the next request without waiting for a token
    refresh. Profile-derived grants live in ``core.user_role`` too (marked
    by ``granted_via_profile_id``), so they are included automatically.
    The caller must scope the connection first (``app.tenant_id``),
    because forced RLS hides every row otherwise.
    """
    rows = await connection.fetch(
        "SELECT r.name FROM core.role r"
        " JOIN core.user_role m ON m.role_id = r.id"
        " WHERE m.tenant_id = $1 AND m.user_id = $2"
        " ORDER BY r.name",
        UUID(str(tenant_id)),
        UUID(str(user_id)),
    )
    return tuple(str(row["name"]) for row in rows)


@asynccontextmanager
async def engine_transaction_for(
    *,
    user_id: str,
    tenant_id: str,
    principal_type: Literal["user", "service"] = "user",
    pool: asyncpg.Pool | None = None,
) -> AsyncIterator[EngineTransaction]:
    """Open one tenant-scoped transaction for ``(user_id, tenant_id)``.

    Sets ``app.tenant_id`` / ``app.user_id`` transaction-locally (§6.4),
    enforces the §15.1 membership check, then yields an
    :class:`EngineTransaction`. Commits on clean exit (running
    ``after_commit`` callbacks) and rolls back on any exception, in which
    case callbacks never run and the rollback discards everything written in
    the transaction, including audit and outbox rows.
    """
    resolved_pool = pool if pool is not None else await get_pool()
    connection = await resolved_pool.acquire()
    try:
        transaction = connection.transaction()
        await transaction.start()
        try:
            await connection.execute("SELECT set_config('app.tenant_id', $1, true)", tenant_id)
            await connection.execute("SELECT set_config('app.user_id', $1, true)", user_id)
            await _enforce_membership(
                connection,
                user_id=user_id,
                tenant_id=tenant_id,
                principal_type=principal_type,
            )
            tx = EngineTransaction(connection, tenant_id=UUID(tenant_id))
            yield tx
        except BaseException:
            await transaction.rollback()
            raise
        else:
            await transaction.commit()
            await tx._run_after_commit()
    finally:
        await resolved_pool.release(connection)


@asynccontextmanager
async def engine_transaction_for_job(
    *,
    tenant_id: UUID | str,
    user_id: str | None = None,
    pool: asyncpg.Pool | None = None,
) -> AsyncIterator[EngineTransaction]:
    """Open one tenant-scoped transaction for a worker job or handler.

    Like :func:`engine_transaction_for` it sets ``app.tenant_id``
    transaction-locally on the ``erp_engine`` role, so forced RLS still
    confines every query to the job's tenant. Unlike requests, jobs carry
    no live user session, so there is **no membership check**: the message
    was enqueued from an authorized context (request, schedule, or another
    job) that already proved access. ``user_id`` records the actor for
    audit columns when the message carries one; ``None`` leaves
    ``app.user_id`` unset.
    """
    resolved_pool = pool if pool is not None else await get_pool()
    connection = await resolved_pool.acquire()
    try:
        transaction = connection.transaction()
        await transaction.start()
        try:
            await connection.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            await connection.execute(
                "SELECT set_config('app.user_id', $1, true)", user_id if user_id is not None else ""
            )
            tx = EngineTransaction(connection, tenant_id=UUID(str(tenant_id)))
            yield tx
        except BaseException:
            await transaction.rollback()
            raise
        else:
            await transaction.commit()
            await tx._run_after_commit()
    finally:
        await resolved_pool.release(connection)


async def update_active_tenant(tx: EngineTransaction, *, user_id: UUID, tenant_id: UUID) -> None:
    """Point ``core.user.active_tenant_id`` at ``tenant_id`` (§15.1).

    Must run in a transaction scoped to the *target* tenant, so the
    membership check that opened the transaction already proved the user
    belongs there. A zero rowcount (user row invisible or missing) is treated
    as revoked membership and raises :class:`MembershipRevokedError`.
    """
    status = await tx.connection.execute(
        'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2',
        tenant_id,
        user_id,
    )
    if status != "UPDATE 1":
        raise MembershipRevokedError("user row is not visible in the target tenant")


async def list_user_tenants(user_id: UUID) -> list[dict[str, Any]]:
    """List the tenants ``user_id`` holds a role in (§15.1).

    Runs on the engine pool outside any tenant scope: a tenant-scoped
    transaction would hide every other tenant by RLS. The connection sets
    only ``app.user_id``, so the ``user_role_self_read`` /
    ``tenant_member_read`` policies (migration 0016) plus
    ``tenant_member_self_read`` (migration 0062) reveal exactly the
    caller's own memberships — one row per membership with ``{"id",
    "name", "slug", "default_company_id"}`` ordered by name. Only
    id/name/slug and the caller's own default company cross the tenant
    boundary, never tenant data. Deactivated memberships (issue #215)
    are hidden, so switching back requires reactivation.
    """
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("SELECT set_config('app.user_id', $1, true)", str(user_id))
        rows = await connection.fetch(
            "SELECT t.id, t.name, t.slug, tm.default_company_id"
            " FROM core.tenant t"
            " LEFT JOIN core.tenant_member tm"
            " ON tm.tenant_id = t.id AND tm.user_id = $1"
            " WHERE EXISTS (SELECT 1 FROM core.user_role m"
            " WHERE m.tenant_id = t.id AND m.user_id = $1)"
            " AND COALESCE((SELECT tm2.is_active FROM core.tenant_member tm2"
            " WHERE tm2.tenant_id = t.id AND tm2.user_id = $1), TRUE)"
            " ORDER BY t.name",
            user_id,
        )
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "default_company_id": row["default_company_id"],
        }
        for row in rows
    ]
