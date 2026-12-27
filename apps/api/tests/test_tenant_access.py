"""Who may still work where, with every check of a request in place (issue #397).

The JWT layer hands out claims the test chooses; everything behind it is real.
So these prove what a token that is still valid is worth after its tenant was
suspended or its holder deactivated.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from account_world import ORDER, Account, AccountWorld, account_world
from erp_api.module_routers import iter_served_routes
from erp_core import errors
from erp_core.identity import set_identity_directory
from erp_core.kernel.session_end import END_SESSIONS_JOB
from erp_core.kernel.tenant_status import TENANT_ACTIVE, TENANT_SUSPENDED, set_tenant_status
from erp_core.testing.identity import DatabaseIdentityDirectory
from fastapi import FastAPI
from pilot_fixture import ADMIN_DSN, api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

ORDERS = f"/api/v1/resource/{ORDER}"
SWITCH = "/api/v1/session/switch-tenant"
TENANTS = "/api/v1/session/tenants"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


@pytest_asyncio.fixture(loop_scope="module")
async def elsewhere(world: AccountWorld) -> AsyncIterator[UUID]:
    """A second tenant the Sales User works in as well."""
    tenant, role = uuid.uuid4(), uuid.uuid4()
    await world.admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Elsewhere', $2)",
        tenant,
        f"t397-{tenant.hex[:12]}",
    )
    await world.admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Clerk')", role, tenant
    )
    await world.admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant,
        world.user_id("Sales User"),
        role,
    )
    try:
        yield tenant
    finally:
        await world.admin.execute(
            'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2',
            world.tenant_id,
            world.user_id("Sales User"),
        )
        await world.admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)


async def _set(world: AccountWorld, tenant_id: UUID, status: str) -> None:
    async with world.admin.transaction():
        await set_tenant_status(world.admin, tenant_id, status, reason="unpaid")


@pytest_asyncio.fixture(loop_scope="module")
async def suspended(world: AccountWorld) -> AsyncIterator[None]:
    await _set(world, world.tenant_id, TENANT_SUSPENDED)
    try:
        yield
    finally:
        await _set(world, world.tenant_id, TENANT_ACTIVE)


@pytest_asyncio.fixture(loop_scope="module")
async def deactivated(world: AccountWorld) -> AsyncIterator[None]:
    """The Sales User, put out of the tenant without the API."""
    member = (world.tenant_id, world.user_id("Sales User"))
    await world.admin.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
        " VALUES ($1, $2, FALSE, now()) ON CONFLICT (tenant_id, user_id)"
        " DO UPDATE SET is_active = FALSE, deactivated_at = now()",
        *member,
    )
    try:
        yield
    finally:
        await _reactivate(world)


async def _reactivate(world: AccountWorld) -> None:
    await world.admin.execute(
        "UPDATE core.tenant_member SET is_active = TRUE, deactivated_at = NULL,"
        " deactivated_by = NULL WHERE tenant_id = $1 AND user_id = $2",
        world.tenant_id,
        world.user_id("Sales User"),
    )


def _token(world: AccountWorld, role: str = "Sales User", tenant: UUID | None = None) -> str:
    token = uuid.uuid4().hex
    world.sign_in.claims[token] = {
        "sub": str(world.user_id(role)),
        "tenant_id": str(tenant or world.tenant_id),
        "principal_type": "user",
        "roles": [],
    }
    return token


def _assert_suspended(answer: httpx.Response) -> None:
    assert answer.status_code == 403, answer.text
    assert answer.json()["type"] == "tenant_suspended"
    assert answer.headers["content-type"] == "application/problem+json"


# --- a suspended tenant ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/v1/me"), ("GET", ORDERS), ("POST", ORDERS), ("GET", "/api/v1/meta/entities")],
)
@pytest.mark.usefixtures("suspended")
async def test_a_valid_token_ends_to_work_at_once(
    world: AccountWorld, method: str, path: str
) -> None:
    body = {"json": world.order_values()} if method == "POST" else {}
    _assert_suspended(await world.call(_token(world, "Tenant Admin"), method, path, **body))


async def test_the_answer_is_in_the_readers_language(world: AccountWorld, suspended: None) -> None:
    answer = await world.call(_token(world), "GET", "/api/v1/me", headers={"Accept-Language": "hu"})
    _assert_suspended(answer)
    assert answer.json()["detail"].startswith("Ez a cég fel van függesztve.")


async def test_it_works_again_once_it_is_reopened(world: AccountWorld) -> None:
    token = _token(world)
    await _set(world, world.tenant_id, TENANT_SUSPENDED)
    _assert_suspended(await world.call(token, "GET", ORDERS))
    await _set(world, world.tenant_id, TENANT_ACTIVE)
    assert (await world.call(token, "GET", ORDERS)).status_code == 200


#: Routes that are no tenant's. Every other one says that the tenant is suspended.
NOT_THE_TENANTS = {
    # The person's own: their tenants, and invitations to others.
    "GET /api/v1/session/tenants",
    "POST /api/v1/session/switch-tenant",
    "GET /api/v1/invitations/pending",
    "POST /api/v1/invitations/accept",
    # The same for everybody, signed in or not.
    "GET /api/v1/frontend-modules/{module}/{version}/{path:path}",
    "GET /docs",
    "GET /docs/docs-tenant.js",
    "GET /docs/redoc.standalone.js",
    "GET /docs/tenant",
    "GET /health",
    "GET /openapi.json",
    "GET /redoc",
}
#: The operator's, who may well work with a suspended tenant.
OPERATORS = "/api/v1/platform/"


def _every_route(app: FastAPI) -> list[str]:
    return sorted(
        f"{method} {path}"
        for path, methods in iter_served_routes(app.routes)
        for method in methods - {"HEAD", "OPTIONS"}
    )


@pytest.mark.parametrize("who", ["a person", "a service account"])
async def test_every_route_says_the_same_in_a_suspended_tenant(
    world: AccountWorld, who: str
) -> None:
    """The modules' routes included, and before anything is said about the request."""
    token = _token(world, "Tenant Admin") if who == "a person" else (await world.account()).token
    routes = [route for route in _every_route(world.app) if OPERATORS not in route]
    assert any("/api/v1/m/" in route for route in routes)
    others = set()
    await _set(world, world.tenant_id, TENANT_SUSPENDED)
    try:
        for route in routes:
            method, path = route.split(" ", 1)
            url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
            answer = await world.call(token, method, url)
            if answer.status_code != 403 or answer.json()["type"] != "tenant_suspended":
                others.add(route)
    finally:
        await _set(world, world.tenant_id, TENANT_ACTIVE)
    assert others == NOT_THE_TENANTS


async def test_service_accounts_are_out_too_and_get_no_token(world: AccountWorld) -> None:
    account: Account = await world.account()
    assert (await account.order()).status_code == 201
    await _set(world, world.tenant_id, TENANT_SUSPENDED)
    try:
        _assert_suspended(await account.order())
        # Also where no transaction checks once more.
        _assert_suspended(await account.call("GET", "/api/v1/me"))
        assert await world.token(account.id, account.secret) is None
    finally:
        await _set(world, world.tenant_id, TENANT_ACTIVE)
    assert await world.token(account.id, account.secret) is not None


# --- the way out ----------------------------------------------------------------------


async def test_one_can_switch_away_from_a_suspended_tenant(
    world: AccountWorld, elsewhere: UUID, suspended: None
) -> None:
    token = _token(world)
    listed = (await world.call(token, "GET", TENANTS)).json()
    assert {row["id"]: (row["current"], row["status"]) for row in listed} == {
        str(world.tenant_id): (True, "suspended"),
        str(elsewhere): (False, "active"),
    }
    moved = await world.call(token, "POST", SWITCH, json={"tenant_id": str(elsewhere)})
    assert moved.status_code == 204, moved.text


async def test_nobody_switches_to_a_suspended_tenant(world: AccountWorld, elsewhere: UUID) -> None:
    await _set(world, elsewhere, TENANT_SUSPENDED)
    answer = await world.call(_token(world), "POST", SWITCH, json={"tenant_id": str(elsewhere)})
    _assert_suspended(answer)
    stranger = await world.call(
        _token(world, "Stock User"), "POST", SWITCH, json={"tenant_id": str(elsewhere)}
    )
    # Somebody who does not belong there learns nothing about it.
    assert (stranger.status_code, stranger.json()["type"]) == (403, "forbidden")


async def test_somebody_deactivated_goes_on_in_another_tenant(
    world: AccountWorld, elsewhere: UUID, deactivated: None
) -> None:
    token = _token(world)
    assert (await world.call(token, "GET", ORDERS)).status_code == 401
    listed = (await world.call(token, "GET", TENANTS)).json()
    assert [row["id"] for row in listed] == [str(elsewhere)]
    back = await world.call(token, "POST", SWITCH, json={"tenant_id": str(world.tenant_id)})
    assert (back.status_code, back.json()["type"]) == (403, "forbidden")

    # The next token names the other one, and /me says why it is not the first.
    there = _token(world, tenant=elsewhere)
    me = (await world.call(there, "GET", "/api/v1/me")).json()
    name = await world.admin.fetchval("SELECT name FROM core.tenant WHERE id = $1", world.tenant_id)
    assert (me["tenant_id"], me["left_tenant"]) == (str(elsewhere), name)
    moved = await world.call(there, "POST", SWITCH, json={"tenant_id": str(elsewhere)})
    assert moved.status_code == 204
    assert (await world.call(there, "GET", "/api/v1/me")).json()["left_tenant"] is None


async def test_nobody_is_told_they_left_a_tenant_they_are_in(world: AccountWorld) -> None:
    assert (await world.call(_token(world), "GET", "/api/v1/me")).json()["left_tenant"] is None


async def test_deactivated_outweighs_suspended(
    world: AccountWorld, deactivated: None, suspended: None
) -> None:
    assert (await world.call(_token(world), "GET", ORDERS)).status_code == 401


@pytest.mark.parametrize(("method", "path"), [("GET", TENANTS), ("POST", SWITCH)])
async def test_service_accounts_belong_to_one_tenant(
    world: AccountWorld, method: str, path: str
) -> None:
    account = await world.account()
    body = {"json": {"tenant_id": str(world.tenant_id)}} if method == "POST" else {}
    assert (await account.call(method, path, **body)).status_code == 403


async def test_a_forged_token_opens_no_way_out(world: AccountWorld) -> None:
    assert (await world.call("made-up", "GET", TENANTS)).status_code == 401


# --- the sign-in service is away --------------------------------------------------------


class _Away:
    """Answers nothing at all: every call fails, or never comes back."""

    def __init__(self, *, silent: bool = False) -> None:
        self.silent = silent

    def __getattr__(self, name: str) -> Any:
        async def call(*_args: object, **_options: object) -> None:
            if self.silent:
                await asyncio.Event().wait()
            raise errors.IntegrationError("the sign-in service does not answer")

        return call


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("change", ["deactivate", "remove"])
async def test_a_member_is_out_at_once_while_the_sign_in_service_is_away(
    world: AccountWorld, change: str, silent: bool
) -> None:
    """The check of each request is the gate; the sessions are ended when it is back."""
    member = world.user_id("Sales User")
    token = _token(world)
    roles = await world.admin.fetch(
        "SELECT role_id FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
        world.tenant_id,
        member,
    )
    assert (await world.call(token, "GET", ORDERS)).status_code == 200
    set_identity_directory(_Away(silent=silent))  # type: ignore[arg-type]
    try:
        method, path = (
            ("POST", f"/api/v1/users/{member}/deactivate")
            if change == "deactivate"
            else ("DELETE", f"/api/v1/users/{member}")
        )
        answer = await api_request(world.person(), method, path)
        assert answer.status_code in (200, 204), answer.text
        if change == "deactivate":
            shown = answer.json()
            assert (shown["is_active"], shown["email"]) == (False, None)
        assert (await world.call(token, "GET", ORDERS)).status_code == 401
        assert await _end_sessions_jobs(world.admin, member) == 1
    finally:
        set_identity_directory(DatabaseIdentityDirectory())
        await world.admin.execute(
            "DELETE FROM queue.q_default WHERE message->>'handler' = $1"
            " AND message->>'tenant_id' = $2",
            END_SESSIONS_JOB,
            str(world.tenant_id),
        )
        await world.admin.executemany(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)"
            " ON CONFLICT DO NOTHING",
            [(world.tenant_id, member, row["role_id"]) for row in roles],
        )
        await _reactivate(world)


async def test_members_are_managed_while_the_sign_in_service_is_away(
    world: AccountWorld, deactivated: None
) -> None:
    member = world.user_id("Sales User")
    set_identity_directory(_Away())  # type: ignore[arg-type]
    try:
        path = f"/api/v1/users/{member}"
        back = await api_request(world.person(), "POST", f"{path}/reactivate")
        assert (back.status_code, back.json()["is_active"]) == (200, True), back.text
        named = await api_request(world.person(), "PATCH", path, json={"display_name": "Sal"})
        assert (named.status_code, named.json()["display_name"]) == (200, "Sal"), named.text
        listed = await api_request(world.person(), "GET", "/api/v1/users")
        assert listed.status_code == 200, listed.text
        assert str(member) in {row["id"] for row in listed.json()["users"]}
        stranger = await api_request(
            world.person(), "POST", f"/api/v1/users/{uuid.uuid4()}/deactivate"
        )
        assert stranger.status_code == 404
    finally:
        set_identity_directory(DatabaseIdentityDirectory())
        await world.admin.execute(
            'UPDATE core."user" SET display_name = NULL WHERE id = $1', member
        )


async def test_suspending_does_not_wait_for_an_open_write(world: AccountWorld) -> None:
    """A row that refers to the tenant holds its key until the write is over."""
    writer = await asyncpg.connect(ADMIN_DSN)
    write = writer.transaction()
    await write.start()
    try:
        await writer.execute(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Half written')", world.tenant_id
        )
        async with asyncio.timeout(10):
            await _set(world, world.tenant_id, TENANT_SUSPENDED)
    finally:
        await write.rollback()
        await writer.close()
        await _set(world, world.tenant_id, TENANT_ACTIVE)


async def _end_sessions_jobs(connection: asyncpg.Connection, user_id: UUID) -> Any:
    return await connection.fetchval(
        "SELECT count(*) FROM queue.q_default WHERE message->>'handler' = $1"
        " AND message->'payload'->'args'->>0 = $2",
        END_SESSIONS_JOB,
        str(user_id),
    )
