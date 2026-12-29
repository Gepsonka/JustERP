"""Engine database pool and per-request transaction context.

``ARCHITECTURE.md`` §6.4, §6.6, §11: every request runs in one transaction
on the application's database role (``DATABASE_URL``). Tenant isolation is
the engine's job (issue #343): the transaction hands out a
:class:`~erp_core.data.TenantConnection` scoped to the request's tenant, and
every statement carries the tenant predicate itself. The transaction's user
is the actor of its audit rows (:func:`erp_core.kernel.audit.audit_actor`, Python context, never SQL
session state); it grants nothing.

Pooler note (§6.6): when connecting through PgBouncer in transaction mode,
asyncpg prepared statements must be disabled, hence
``statement_cache_size=0`` below. With session mode / a direct connection
the setting is harmless.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

import asyncpg
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_core import errors
from erp_core.data.checked import CheckedConnection, TransactionRolledBackError
from erp_core.data.components import Component, acting_as
from erp_core.data.connection import TenantConnection
from erp_core.data.publish import PublishScope, commit_and_publish, publishing_transaction
from erp_core.data.writes import update
from erp_core.kernel.audit import audit_actor
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.kernel.tenant_status import TENANT_SUSPENDED
from erp_core.outbox import emit_event
from erp_core.tables import USER
from erp_core.time_zones import (
    ZONES_SQL,
    first_time_zone,
    person_time_zone,
    use_time_zone,
)

if TYPE_CHECKING:  # runtime uses lazy imports to avoid import cycles
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

__all__ = [
    "DEFAULT_DATABASE_URL",
    "AfterCommitCallback",
    "CheckedConnection",
    "CommitOutcomeUnknownError",
    "EngineSettings",
    "EngineTransaction",
    "MembershipRevokedError",
    "MissingDatabaseUrlError",
    "NoFreeConnectionError",
    "TransactionRolledBackError",
    "cancel_requested",
    "close_pool",
    "cut_after",
    "engine_transaction_for",
    "get_naming_pool",
    "get_pool",
    "is_member_active",
    "list_user_tenants",
    "resolve_database_url",
    "settled_transaction",
    "update_active_tenant",
]

logger = logging.getLogger(__name__)

#: Connection handed out by :func:`get_pool`. ``Pool.acquire()`` returns a
#: ``PoolConnectionProxy`` (not a ``Connection``), so both are accepted.
#: (asyncpg ships no type stubs, so this resolves to ``Any`` under mypy;
#: every use is still annotated at our boundary.)
type EngineConnection = asyncpg.Connection | asyncpg.pool.PoolConnectionProxy

#: Callbacks run after the transaction commits (§11 step 18: cache busts,
#: realtime hints). They run after the transaction's connection went back to
#: the pool, so callbacks that need the database acquire their own. A request
#: answers only after they finished: keep them short.
AfterCommitCallback = Callable[[], "Awaitable[None] | None"]


#: The local development database (docker-compose.yml). Every service — the
#: API, the worker and the CLI — connects with the one application role in
#: ``DATABASE_URL`` (issue #362); Postgres holds no per-component roles.
DEFAULT_DATABASE_URL: Final = "postgresql://postgres:postgres@127.0.0.1:55433/justerp"


class MissingDatabaseUrlError(ValueError):
    """Neither ``--database-url`` nor ``$DATABASE_URL`` names a database."""


def resolve_database_url(value: str) -> str:
    """Use an explicit ``--database-url`` or fall back to ``$DATABASE_URL``.

    Shared by the operator CLI and module CLI plugins (``erp config``), so
    a plugin needs only the kernel, never the CLI package.

    :raises MissingDatabaseUrlError: When both are empty.
    """
    url = value or os.environ.get("DATABASE_URL", "")
    if not url:
        raise MissingDatabaseUrlError("set DATABASE_URL or pass --database-url")
    return url


class MembershipRevokedError(ValueError):
    """A verified JWT no longer authorizes its tenant.

    Raised when the token's user is no longer a member of the token's tenant
    (``core.user_role``), the service account is disabled or missing
    (``core.service_account``), or the ids are not usable UUIDs. The API maps
    this to 401 so revocation takes effect before token expiry (§15.1).
    ``code`` is stable for logs and tests: ``membership_revoked`` by default,
    ``tenant_context_missing`` when a transaction has no tenant at all.
    """

    def __init__(self, message: str, *, code: str = "membership_revoked") -> None:
        super().__init__(message)
        self.code = code


class NoFreeConnectionError(TimeoutError):
    """The pool had no connection to give within the caller's time limit."""


class EngineSettings(BaseSettings):
    """Engine pool settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True)

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL),
        validation_alias="DATABASE_URL",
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
        # §6.6: prepared statements break under PgBouncer in
        # transaction mode; harmless for session/direct connections.
        statement_cache_size=0,
        connection_class=CheckedConnection,
    )


async def get_pool(settings: EngineSettings | None = None) -> asyncpg.Pool:
    """Return the process-wide engine pool, creating it on first use."""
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
    default-mode allocation holds a connection for a single upsert.
    """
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
    """One request transaction on a tenant-scoped engine connection.

    Register post-commit work with :meth:`on_commit`; callbacks run once, in
    registration order, only after the transaction commits. They never run
    after a rollback. A failing callback is logged and does not block the
    remaining callbacks: the transaction has already committed, so there is
    nothing left to roll back.
    """

    def __init__(self, connection: EngineConnection, *, tenant_id: UUID | None = None) -> None:
        if tenant_id is None and isinstance(connection, TenantConnection):
            tenant_id = connection.tenant_id
        self._connection: EngineConnection = (
            TenantConnection(connection, tenant_id) if tenant_id is not None else connection
        )
        self._tenant_id = tenant_id
        self._after_commit: list[AfterCommitCallback] = []
        #: Set once the ``COMMIT`` succeeded: a cancellation raised from the
        #: transaction then came too late to undo it.
        self.committed = False

    @property
    def tenant_id(self) -> UUID:
        """The tenant this transaction (and its connection) is scoped to."""
        if self._tenant_id is None:
            raise MembershipRevokedError(
                "no tenant context set for this transaction", code="tenant_context_missing"
            )
        return self._tenant_id

    @property
    def connection(self) -> EngineConnection:
        """The tenant-scoped connection (a :class:`TenantConnection`), inside the transaction."""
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
        records: Collection[str] | None = None,
    ) -> UUID:
        """Write one outbox row in this transaction (ARCHITECTURE.md §13.1).

        The row is dispatched only if the transaction commits; a rollback
        discards it. Returns the row id (the ``event_id`` for idempotency).
        ``records`` as in :func:`~erp_core.outbox.emit_event`.
        """
        tenant_id = self._tenant_id
        if tenant_id is None:
            raise MembershipRevokedError("no tenant context set for this transaction")
        return await emit_event(
            self._connection,
            tenant_id=tenant_id,
            event_type=event_type,
            payload=payload,
            entity_key=entity_key,
            document_id=document_id,
            records=records,
        )

    async def _run_after_commit(self) -> None:
        for callback in list(self._after_commit):
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await result
            except (Exception, asyncio.CancelledError) as exc:
                # The work is saved: only a cancellation somebody asked for
                # may still end the caller (issue #403).
                if isinstance(exc, asyncio.CancelledError) and cancel_requested():
                    raise
                logger.exception("after_commit callback failed; continuing")


def cancel_requested() -> bool:
    """Whether somebody asked the running task to cancel.

    Tells a real cancellation from a stray ``CancelledError``, such as one
    from awaiting a task that was cancelled on its own.
    """
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


@contextmanager
def cut_after(connection: EngineConnection, seconds: float | None) -> Iterator[None]:
    """Cut ``connection`` when the block is still running after ``seconds`` (``None``: never).

    For a connection that died without anybody being told. A timeout around the
    statement does not help there: asyncpg would ask the dead server to cancel
    it, and wait for the answer.
    """
    if seconds is None:
        yield
        return

    def cut() -> None:
        with suppress(asyncpg.InterfaceError):  # closed or returned to its pool already
            connection.terminate()

    limit = asyncio.get_running_loop().call_later(seconds, cut)
    try:
        yield
    finally:
        limit.cancel()


async def _enforce_membership(
    connection: EngineConnection,
    *,
    user_id: str,
    tenant_id: str,
    principal_type: Literal["user", "service"],
) -> None:
    """Reject tokens whose tenant access was revoked (§15.1).

    Every check names the token's own tenant: a user proves membership with
    a ``core.user_role`` row, a service account with an enabled
    ``core.service_account`` row.
    """
    try:
        tenant_uuid = UUID(tenant_id)
        user_uuid = UUID(user_id)
    except ValueError as exc:
        raise MembershipRevokedError(f"unusable tenant or user id: {exc}") from exc
    if principal_type == "service":
        row = await connection.fetchrow(
            "SELECT a.enabled, t.status FROM core.service_account a"
            " JOIN core.tenant t ON t.id = a.tenant_id"
            " WHERE a.auth_user_id = $1 AND a.tenant_id = $2 AND a.deleted_at IS NULL",
            user_uuid,
            tenant_uuid,
        )
        if row is None or not row["enabled"]:
            raise MembershipRevokedError("service account is disabled or unknown")
        if row["status"] == TENANT_SUSPENDED:
            raise errors.TenantSuspendedError
        return
    member = await connection.fetchval(
        "SELECT EXISTS (SELECT 1 FROM core.user_role WHERE tenant_id = $1 AND user_id = $2)",
        tenant_uuid,
        user_uuid,
    )
    if not member:
        raise MembershipRevokedError("user is no longer a member of the tenant")
    await require_open_membership(connection, tenant_id=tenant_uuid, user_id=user_uuid)


async def require_open_membership(
    connection: EngineConnection, *, tenant_id: UUID, user_id: UUID
) -> None:
    """Refuse a person who is deactivated in the tenant, and everybody in a suspended one.

    One query, on every request (§15.1), so both take effect with the next one.
    Being deactivated comes first: whoever is out learns nothing about the
    tenant any more. Whether the person holds a role there is not asked here.
    """
    row = await connection.fetchrow(
        "SELECT t.status, COALESCE(m.is_active, TRUE) AS is_active"
        " FROM core.tenant t"
        " LEFT JOIN core.tenant_member m ON m.tenant_id = t.id AND m.user_id = $2"
        " WHERE t.id = $1",
        tenant_id,
        user_id,
    )
    if row is None:
        return
    if not row["is_active"]:
        raise MembershipRevokedError("user is deactivated in this tenant")
    if row["status"] == TENANT_SUSPENDED:
        raise errors.TenantSuspendedError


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
    """
    rows = await connection.fetch(
        "SELECT r.name FROM core.role r"
        " JOIN core.user_role m ON m.tenant_id = r.tenant_id AND m.role_id = r.id"
        " WHERE m.tenant_id = $1 AND m.user_id = $2"
        " ORDER BY r.name",
        UUID(str(tenant_id)),
        UUID(str(user_id)),
    )
    return tuple(str(row["name"]) for row in rows)


async def _commit(
    tx: EngineTransaction, transaction: asyncpg.transaction.Transaction, publishes: PublishScope
) -> None:
    """Commit ``tx`` and publish, also when cancelled (:func:`commit_and_publish`)."""

    async def _mark_committed() -> None:
        await transaction.commit()
        tx.committed = True

    await commit_and_publish(_mark_committed, publishes)


async def _release_committed(pool: asyncpg.Pool, connection: EngineConnection) -> None:
    """Return a connection whose transaction committed.

    A connection lost after the commit fails its reset here. The pool has
    already discarded it, and the saved work must not be reported as failed.
    """
    try:
        await pool.release(connection)
    except Exception:
        logger.exception("releasing a connection after its commit failed; continuing")


@asynccontextmanager
async def engine_transaction_for(
    *,
    user_id: str,
    tenant_id: str,
    principal_type: Literal["user", "service"] = "user",
    pool: asyncpg.Pool | None = None,
) -> AsyncIterator[EngineTransaction]:
    """Open one tenant-scoped transaction for ``(user_id, tenant_id)``.

    Attributes its audit rows to ``user_id``
    (:func:`~erp_core.kernel.audit.audit_actor`), enforces the §15.1
    membership check, then yields an :class:`EngineTransaction` whose
    connection is scoped to ``tenant_id`` (§6.4). Commits on clean exit (running
    ``after_commit`` callbacks) and rolls back on any exception, in which
    case callbacks never run and the rollback discards everything written in
    the transaction, including audit and outbox rows. A cancellation during
    the commit takes effect after it, so the work is either saved and
    published or rolled back; once it is saved, only a cancellation raises.
    """
    resolved_pool = pool if pool is not None else await get_pool()
    connection = await resolved_pool.acquire()
    try:
        transaction = connection.transaction()
        await transaction.start()
        publishes = PublishScope.open(connection)
        try:
            await ensure_catalog_hooks(connection)
            await _enforce_membership(
                connection,
                user_id=user_id,
                tenant_id=tenant_id,
                principal_type=principal_type,
            )
            tx = EngineTransaction(connection, tenant_id=UUID(tenant_id))
            with audit_actor(user_id):
                yield tx
        except BaseException:
            publishes.rolled_back()
            await transaction.rollback()
            raise
        await _commit(tx, transaction, publishes)
    except BaseException:
        await resolved_pool.release(connection)
        raise
    await _release_committed(resolved_pool, connection)
    await tx._run_after_commit()


@asynccontextmanager
async def engine_transaction_for_job(
    *,
    tenant_id: UUID | str,
    user_id: str | None = None,
    pool: asyncpg.Pool | None = None,
    acquire_timeout: float | None = None,
    step_timeout: float | None = None,
) -> AsyncIterator[EngineTransaction]:
    """Open one tenant-scoped transaction for a worker job or handler.

    Like :func:`engine_transaction_for` its connection is scoped to the
    job's tenant, so every query carries that tenant. Unlike requests, jobs carry
    no live user session, so there is **no membership check**: the message
    was enqueued from an authorized context (request, schedule, or another
    job) that already proved access. ``user_id`` records the actor of the
    audit rows when the message carries one; ``None`` records none. Waiting
    longer than ``acquire_timeout`` seconds for a connection raises
    :class:`NoFreeConnectionError`. ``step_timeout`` limits each thing done here
    around the caller's block, such as the commit: the connection is cut then.
    """
    resolved_pool = pool if pool is not None else await get_pool()
    try:
        connection = await resolved_pool.acquire(timeout=acquire_timeout)
    except TimeoutError as exc:
        if acquire_timeout is None:
            raise  # connecting took too long, not waiting
        raise NoFreeConnectionError(
            f"no database connection within {acquire_timeout:g}s"
            f" ({resolved_pool.get_size()} open, at most {resolved_pool.get_max_size()})"
        ) from exc
    try:
        transaction = connection.transaction()
        with cut_after(connection, step_timeout):
            await transaction.start()
        publishes = PublishScope.open(connection)
        try:
            with cut_after(connection, step_timeout):
                await ensure_catalog_hooks(connection)
            tx = EngineTransaction(connection, tenant_id=UUID(str(tenant_id)))
            person = UUID(user_id) if user_id else None
            # A job transaction is engine work, even inside the worker process.
            with audit_actor(user_id), acting_as(Component.ENGINE):
                with cut_after(connection, step_timeout):
                    zone = await person_time_zone(
                        tx.connection, tenant_id=tx.tenant_id, user_id=person
                    )
                with use_time_zone(zone):
                    yield tx
        except BaseException:
            publishes.rolled_back()
            # On a closed connection there is nothing left to roll back. The
            # worker closes that of a handler that will not stop (issue #403).
            with (
                suppress(asyncpg.InterfaceError, asyncpg.PostgresConnectionError, OSError),
                cut_after(connection, step_timeout),
            ):
                await transaction.rollback()
            raise
        with cut_after(connection, step_timeout):
            await _commit(tx, transaction, publishes)
    except BaseException:
        await resolved_pool.release(connection)
        raise
    await _release_committed(resolved_pool, connection)
    try:
        async with asyncio.timeout(step_timeout):
            await tx._run_after_commit()
    except TimeoutError:
        logger.warning("after_commit callbacks took over %gs; going on without them", step_timeout)


class CommitOutcomeUnknownError(Exception):
    """A commit failed and nobody can tell whether it went through."""


@asynccontextmanager
async def settled_transaction(
    connection: EngineConnection, database_url: str
) -> AsyncIterator[None]:
    """A publishing transaction for work that something outside the database follows.

    A connection lost during the ``COMMIT`` says nothing about its outcome.
    This asks Postgres on a new connection instead: a commit that went
    through ends normally, one that did not raises its error, and
    :class:`CommitOutcomeUnknownError` means the caller must undo nothing.
    """
    transaction_id: str | None = None
    try:
        async with publishing_transaction(connection):
            yield
            transaction_id = await connection.fetchval("SELECT pg_current_xact_id()::text")
    except Exception as exc:
        if transaction_id is None:
            raise  # before the commit: rolled back
        committed = await _was_committed(database_url, transaction_id)
        if committed is None:
            raise CommitOutcomeUnknownError(
                "the connection broke during the commit and its outcome is unknown"
            ) from exc
        if not committed:
            raise
        logger.warning("a commit reported an error but went through", exc_info=True)


async def _was_committed(
    database_url: str, transaction_id: str, *, timeout_seconds: float = 10.0
) -> bool | None:
    """Whether a transaction committed; ``None`` when Postgres cannot tell in time.

    Waits while the broken connection's server process is still committing.
    """
    try:
        async with asyncio.timeout(timeout_seconds):
            connection = await asyncpg.connect(database_url, connection_class=CheckedConnection)
            try:
                while True:
                    status = await connection.fetchval(
                        "SELECT pg_xact_status($1::text::xid8)", transaction_id
                    )
                    if status != "in progress":
                        return None if status is None else bool(status == "committed")
                    await asyncio.sleep(0.1)
            finally:
                connection.terminate()
    except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
        logger.warning("could not determine the outcome of a commit", exc_info=True)
        return None


async def update_active_tenant(tx: EngineTransaction, *, user_id: UUID, tenant_id: UUID) -> None:
    """Point ``core.user.active_tenant_id`` at ``tenant_id`` (§15.1).

    Must run in a transaction scoped to the *target* tenant, so the
    membership check that opened the transaction already proved the user
    belongs there. A zero rowcount (user row invisible or missing) is treated
    as revoked membership and raises :class:`MembershipRevokedError`.
    """
    row = await update(tx.connection, USER, user_id, {"active_tenant_id": tenant_id})
    if row is None:
        raise MembershipRevokedError("user row is not visible in the target tenant")


async def list_user_tenants(user_id: UUID) -> list[dict[str, Any]]:
    """List the tenants ``user_id`` holds a role in (§15.1).

    Runs on the engine pool outside any tenant scope, the one deliberate
    cross-tenant read of a request: every row is keyed by the caller's own
    ``user_id`` (``core.user_role`` / ``core.tenant_member``), so it reveals
    exactly the caller's own memberships — one row per membership with
    ``{"id", "name", "slug", "status", "default_company_id", "time_zone"}``
    ordered by name. Only these, the caller's own default company and the time
    zone that applies to them cross the tenant boundary, never tenant data.
    Deactivated memberships (issue #215) are hidden, so switching back requires
    reactivation. A suspended tenant is listed with its status, though nobody can
    switch to it.
    """
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        rows = await connection.fetch(
            "SELECT t.id, t.name, t.slug, t.status, c.id AS default_company_id, "  # noqa: S608 a constant
            + ZONES_SQL
            + " AS time_zones FROM core.tenant t"
            " LEFT JOIN core.tenant_member tm"
            " ON tm.tenant_id = t.id AND tm.user_id = $1"
            # The caller's own default company, only while it is a live
            # company of the same tenant: a dead or foreign reference reads
            # back as "no company" (issue #109).
            " LEFT JOIN core.company c"
            " ON c.tenant_id = t.id AND c.id = tm.default_company_id AND c.deleted_at IS NULL"
            " WHERE EXISTS (SELECT 1 FROM core.user_role m"
            " WHERE m.tenant_id = t.id AND m.user_id = $1)"
            " AND COALESCE(tm.is_active, TRUE)"
            " ORDER BY t.name",
            user_id,
        )
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "status": row["status"],
            "default_company_id": row["default_company_id"],
            "time_zone": first_time_zone(row["time_zones"]),
        }
        for row in rows
    ]


async def left_tenant_name(user_id: UUID) -> str | None:
    """The name of the tenant ``user_id`` last chose and has been put out of since.

    ``None`` while they may still work there, or never chose one. The token
    claims fall back to another tenant then (:mod:`erp_core.kernel.claims`),
    and the app says so. Outside any tenant scope, keyed by the caller's own
    id, like :func:`list_user_tenants`.
    """
    pool = await get_pool()
    async with pool.acquire() as connection:
        name = await connection.fetchval(
            'SELECT t.name FROM core."user" u JOIN core.tenant t ON t.id = u.active_tenant_id'
            " LEFT JOIN core.tenant_member m ON m.tenant_id = t.id AND m.user_id = u.id"
            " WHERE u.id = $1 AND (NOT COALESCE(m.is_active, TRUE) OR NOT EXISTS ("
            " SELECT 1 FROM core.user_role r WHERE r.tenant_id = t.id AND r.user_id = u.id))",
            user_id,
        )
    return None if name is None else str(name)
