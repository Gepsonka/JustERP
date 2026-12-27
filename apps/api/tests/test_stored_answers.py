"""A stored answer is given only to someone who may still read it (issue #536).

Each of the generic routes that take an ``Idempotency-Key`` is called once, the
caller loses rights, and the same request comes again.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
import pytest_asyncio
from account_world import CUSTOMER, DRAFTING, ORDER, AccountWorld, account_world
from erp_core.metadata.compiler import invalidate_all_cached
from pilot_fixture import api_request, app_for, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

RESOURCE = "/api/v1/resource"
SCOPES = [{"entity": ORDER, "actions": ["create", "write", "submit"]}, *DRAFTING[1:]]
ROUTES = ("create", "change", "bulk", "comment", "action")

Call = Callable[..., Awaitable[httpx.Response]]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def elsewhere(world: AccountWorld) -> str:
    """A customer that no order of these tests is for."""
    made = await create(world.person(), CUSTOMER, {"customer_name": "Elsewhere Ltd"})
    return str(made["id"])


def as_person(world: AccountWorld, *roles: str) -> Call:
    """Requests of the administrator, or of the same person with other roles."""
    app = app_for(world.shop["users"]["Tenant Admin"], roles or ("Tenant Admin",))

    async def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
        return await api_request(app, method, path, **kwargs)

    return call


async def request_for(world: AccountWorld, route: str) -> dict[str, Any]:
    """What to send to one of the routes, with a new key."""
    method, path, body = "POST", f"{RESOURCE}/{ORDER}", world.order_values()
    if route == "bulk":
        path, body = f"{path}/bulk", {"mode": "create", "items": [body, body]}
    elif route != "create":
        order = await create(world.person(), ORDER, body)
        path = f"{path}/{order['id']}"
        if route == "comment":
            path, body = f"{path}/comments", {"body": "Call before delivery"}
        elif route == "change":
            method, body = "PATCH", {"version": order["version"], "notes": "Call before delivery"}
        else:
            path, body = f"{path}/actions/submit", {"version": order["version"]}
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    return {"method": method, "path": path, "json": body, "headers": headers}


async def send(call: Call, request: dict[str, Any]) -> httpx.Response:
    content = {"json": request["json"], "headers": request["headers"]}
    return await call(request["method"], request["path"], **content)


async def answered(call: Call, request: dict[str, Any]) -> Any:
    """The first answer, which a repetition gives again while nothing has changed."""
    first = await send(call, request)
    assert first.status_code in {200, 201}, first.text
    await replayed(call, request, first.json())
    return first.json()


async def replayed(call: Call, request: dict[str, Any], body: Any) -> None:
    again = await send(call, request)
    assert again.status_code in {200, 201}, again.text
    assert again.headers["idempotent-replay"] == "true"
    assert again.json() == body


async def orders(world: AccountWorld) -> int:
    count = await world.admin.fetchval(
        "SELECT count(*) FROM sales.sales_order WHERE tenant_id = $1", world.tenant_id
    )
    return int(count)


@pytest.mark.parametrize("route", ROUTES)
async def test_an_account_without_the_scope_gets_no_stored_answer(
    world: AccountWorld, route: str
) -> None:
    account = await world.account(SCOPES)
    request = await request_for(world, route)
    body = await answered(account.call, request)
    before = await orders(world)

    assert (await world.patch(account.id, scopes=list(DRAFTING[1:]))).status_code == 200
    refused = await send(account.call, request)
    assert refused.status_code == 403, refused.text
    assert refused.json()["type"] == "forbidden"

    # The answer is still there, so nothing is made twice.
    assert (await world.patch(account.id, scopes=SCOPES)).status_code == 200
    await replayed(account.call, request, body)
    assert await orders(world) == before


@pytest.mark.parametrize("route", ROUTES)
async def test_a_later_limit_hides_the_stored_answer(
    world: AccountWorld, elsewhere: str, route: str
) -> None:
    account = await world.account(SCOPES)
    request = await request_for(world, route)
    body = await answered(account.call, request)
    before = await orders(world)

    limit = {"entity": CUSTOMER, "values": [elsewhere]}
    assert (await world.patch(account.id, limits=[limit])).status_code == 200
    hidden = await send(account.call, request)
    assert hidden.status_code == 404, hidden.text

    assert (await world.patch(account.id, limits=[])).status_code == 200
    await replayed(account.call, request, body)
    assert await orders(world) == before


@pytest.mark.parametrize("route", ROUTES)
async def test_a_person_without_the_role_gets_no_stored_answer(
    world: AccountWorld, route: str
) -> None:
    request = await request_for(world, route)
    body = await answered(as_person(world), request)
    refused = await send(as_person(world, "Purchase User"), request)
    assert refused.status_code == 403, refused.text
    await replayed(as_person(world), request, body)


@pytest.mark.parametrize("route", ROUTES)
async def test_a_person_with_a_new_limit_gets_no_stored_answer(
    world: AccountWorld, elsewhere: str, route: str
) -> None:
    call = as_person(world)
    request = await request_for(world, route)
    body = await answered(call, request)
    whose = (world.tenant_id, world.user_id())
    await world.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, $3, $4)",
        *whose,
        CUSTOMER,
        uuid.UUID(elsewhere),
    )
    try:
        assert (await send(call, request)).status_code == 404
    finally:
        await world.admin.execute(
            "DELETE FROM core.user_permission WHERE tenant_id = $1 AND user_id = $2", *whose
        )
    await replayed(call, request, body)


async def test_one_hidden_document_hides_the_answer_of_a_bulk(
    world: AccountWorld, elsewhere: str
) -> None:
    account = await world.account(SCOPES)
    mine = world.shop["masters"]["customer"]["id"]
    request = await request_for(world, "bulk")
    request["json"]["items"][1] = world.order_values(customer=elsewhere)
    await answered(account.call, request)
    limit = {"entity": CUSTOMER, "values": [mine]}
    assert (await world.patch(account.id, limits=[limit])).status_code == 200
    assert (await send(account.call, request)).status_code == 404


async def test_a_bulk_with_failed_items_is_repeated_as_it_was(world: AccountWorld) -> None:
    request = await request_for(world, "bulk")
    request["path"] += "?atomic=false"
    request["json"]["items"][0] = {"notes": "no customer"}
    call = as_person(world)
    first = await send(call, request)
    assert first.status_code == 207, first.text
    again = await send(call, request)
    assert (again.status_code, again.json()) == (207, first.json())


async def test_a_deleted_document_is_not_answered(world: AccountWorld) -> None:
    call = as_person(world)
    request = await request_for(world, "create")
    made = await answered(call, request)
    path = f"{RESOURCE}/{ORDER}/{made['id']}"
    assert (await call("DELETE", path, json={"version": made["version"]})).status_code == 204
    before = await orders(world)
    assert (await send(call, request)).status_code == 404
    assert await orders(world) == before


@pytest.mark.parametrize(
    ("entity", "field_name"), [(ORDER, "notes"), ("sales.SalesOrderLine", "rate")]
)
async def test_a_field_above_the_level_is_left_out(
    world: AccountWorld, entity: str, field_name: str
) -> None:
    call = as_person(world)
    request = await request_for(world, "create")
    request["json"]["notes"] = "pays late"
    body = await answered(call, request)
    await world.admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb)",
        world.tenant_id,
        entity,
        json.dumps({"field": field_name, "property": "permlevel", "value": 1}),
    )
    invalidate_all_cached()
    try:
        again = await send(call, request)
        read = await call("GET", f"{RESOURCE}/{ORDER}/{body['id']}")
    finally:
        await world.admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", world.tenant_id
        )
        invalidate_all_cached()
    assert again.headers["idempotent-replay"] == "true"
    assert again.json() == read.json()
    shown = again.json() if entity == ORDER else again.json()["lines"][0]
    stored = body if entity == ORDER else body["lines"][0]
    assert field_name in stored
    assert field_name not in shown
