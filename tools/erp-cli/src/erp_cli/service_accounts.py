"""Service accounts from the command line (ADR 0014), for self-hosters.

``erp service-account create`` makes an account with its scopes and first
secret, ``issue-secret`` gives it another one. The rules are the API's
(:mod:`erp_core.kernel.account_admin`): the account can do no more than the
member named by ``--granted-by``, who answers for it. The secret is printed
once and stored as a hash. Limits, disabling and deleting are in the web app
and the API.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import typer
from erp_core import errors
from erp_core.data.connection import TenantConnection
from erp_core.db import (
    CheckedConnection,
    CommitOutcomeUnknownError,
    resolve_database_url,
    settled_transaction,
)
from erp_core.identity import use_sidecar
from erp_core.kernel import account_admin
from erp_core.kernel.audit import audit_actor
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.kernel.directory import list_tenant_users

from erp_cli.tenant import (
    _auth_settings,
    _create_auth_user,
    _delete_auth_user,
    _fetch_tenant_id,
    _validate_slug,
)

service_account_app = typer.Typer(
    name="service-account",
    help="Create service accounts for programs that use the API.",
)

_GRANTED_BY = typer.Option(
    ..., "--granted-by", help="Email of the member who answers for the account"
)
_SCOPE = typer.Option(
    [],
    "--scope",
    help="Record type and actions, e.g. sales.SalesOrder=create,write; repeatable",
)
_ALLOW_REMOTE = typer.Option(False, "--allow-remote", help="Allow a non-local auth sidecar as well")
_DATABASE_URL = typer.Option("", "--database-url", envvar="DATABASE_URL", help="Postgres URL")
_AUTH_URL = typer.Option(
    "",
    "--auth-internal-url",
    envvar="AUTH_INTERNAL_URL",
    help="Auth sidecar internal listener URL",
)


@contextmanager
def _refusals_as_messages() -> Iterator[None]:
    """What the kernel refuses is an error message here, not a traceback."""
    try:
        yield
    except errors.DomainError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _wanted_scopes(options: Sequence[str]) -> list[dict[str, Any]]:
    """``sales.SalesOrder=create,write`` per option, in the JSON form of a scope."""
    wanted: list[dict[str, Any]] = []
    for option in options:
        entity, separator, actions = option.partition("=")
        if not separator:
            raise typer.BadParameter(
                f"invalid scope {option!r}: write it as sales.SalesOrder=create,write"
            )
        wanted.append(
            {"entity": entity.strip(), "actions": [a.strip() for a in actions.split(",")]}
        )
    return wanted


@dataclass(frozen=True, slots=True)
class _Session:
    connection: Any
    tenant_id: UUID
    person: UUID


@asynccontextmanager
async def _acting_for(url: str, slug: str, email: str) -> AsyncIterator[_Session]:
    """One transaction in the tenant that the member with ``email`` answers for."""
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenant_id = await _fetch_tenant_id(conn, slug)
        if tenant_id is None:
            raise typer.BadParameter(f"unknown tenant: {slug!r}")
        await ensure_catalog_hooks(conn)
        members = await list_tenant_users(conn, tenant_id)
        person = next(
            (m["user_id"] for m in members if m["email"] == email.lower() and m["is_active"]), None
        )
        if person is None:
            raise typer.BadParameter(f"{email} is not an active member of {slug!r}")
        async with settled_transaction(conn, url):
            with audit_actor(person):
                yield _Session(TenantConnection(conn, tenant_id), tenant_id, person)
    finally:
        await conn.close()


def _print_secret(account_id: UUID, issued: account_admin.IssuedSecret) -> None:
    typer.echo(f"client_id: {account_id}")
    typer.echo(f"client_secret (shown once, never stored): {issued.secret}")


@service_account_app.command("create")
def create(
    tenant: str = typer.Argument(..., help="Tenant slug"),
    name: str = typer.Argument(..., help="Name of the account, e.g. 'Web shop'"),
    *,
    granted_by: str = _GRANTED_BY,
    scope: list[str] = _SCOPE,
    allow_remote: bool = _ALLOW_REMOTE,
    database_url: str = _DATABASE_URL,
    auth_url: str = _AUTH_URL,
) -> None:
    """Create a service account with scopes, and print its secret once."""
    _validate_slug(tenant)
    url = resolve_database_url(database_url)
    api_url, api_key = _auth_settings(auth_url, allow_remote)

    wanted = _wanted_scopes(scope)

    async def run(identity: UUID) -> None:
        async with use_sidecar(api_url, api_key), _acting_for(url, tenant, granted_by) as session:
            scopes = await account_admin.checked_scopes(
                session.connection, session.tenant_id, wanted
            )
            account = await account_admin.create_account(
                session.connection,
                session.tenant_id,
                auth_user_id=identity,
                name=name,
                description=None,
                scopes=scopes,
                limits=(),
                person=session.person,
            )
            issued = await account_admin.issue_secret(
                session.connection, session.tenant_id, account["id"], person=session.person
            )
        _print_secret(account["id"], issued)

    # No password and an address without a mailbox: nobody signs in to the web app with it.
    identity = _create_auth_user(
        api_url, api_key, f"service-account-{uuid4()}@service-accounts.invalid", None
    )
    try:
        with _refusals_as_messages():
            asyncio.run(run(UUID(identity)))
    except CommitOutcomeUnknownError as exc:
        raise typer.BadParameter(
            f"{exc}; look in the web app whether the account {name!r} exists,"
            " and issue a new secret for it if it does"
        ) from exc
    except Exception:
        _delete_auth_user(api_url, api_key, identity)
        raise


@service_account_app.command("issue-secret")
def issue_secret(
    tenant: str = typer.Argument(..., help="Tenant slug"),
    name: str = typer.Argument(..., help="Name of the account"),
    *,
    granted_by: str = _GRANTED_BY,
    overlap_hours: int = typer.Option(
        24, "--overlap-hours", min=0, help="How long the secret before this one still works"
    ),
    allow_remote: bool = _ALLOW_REMOTE,
    database_url: str = _DATABASE_URL,
    auth_url: str = _AUTH_URL,
) -> None:
    """Issue a new secret for an account, and print it once."""
    _validate_slug(tenant)
    url = resolve_database_url(database_url)
    api_url, api_key = _auth_settings(auth_url, allow_remote)

    async def run() -> None:
        async with use_sidecar(api_url, api_key), _acting_for(url, tenant, granted_by) as session:
            account_id = await session.connection.fetchval(
                "SELECT id FROM core.service_account"
                " WHERE tenant_id = $1 AND lower(name) = lower($2) AND deleted_at IS NULL",
                session.tenant_id,
                name,
            )
            if account_id is None:
                raise typer.BadParameter(f"no service account named {name!r} in {tenant!r}")
            issued = await account_admin.issue_secret(
                session.connection,
                session.tenant_id,
                account_id,
                person=session.person,
                overlap=timedelta(hours=overlap_hours),
            )
        _print_secret(account_id, issued)

    with _refusals_as_messages():
        asyncio.run(run())
