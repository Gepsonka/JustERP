"""What a service account may do: its scopes, and nothing else (issue #412, ADR 0014).

Every test signs in with a secret and calls the real API, so the token, the
account's state and the permission checks are the ones a program meets.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio
from account_world import CUSTOMER, DRAFTING, ITEM, ORDER, Account, AccountWorld, account_world
from erp_core.permissions import PermissionBundle, PermissionRow, PermissionStore
from erp_core.service_accounts import load_account_access
from pilot_fixture import api_request, create, patch, transition

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

RESOURCE = "/api/v1/resource"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


def scopes(entity: str, *actions: str, levels: tuple[int, ...] = ()) -> list[dict[str, Any]]:
    """The drafting scopes with another set of actions on one record type."""
    rest = [scope for scope in DRAFTING if scope["entity"] != entity]
    return [{"entity": entity, "actions": list(actions), "field_levels": list(levels)}, *rest]


async def draft(world: AccountWorld, **values: Any) -> dict[str, Any]:
    """A sales order that a person made."""
    return await create(world.person(), ORDER, world.order_values(**values))


# ---------------------------------------------------------------------------
# Scopes
# ---------------------------------------------------------------------------
async def test_an_account_without_scopes_can_do_nothing(world: AccountWorld) -> None:
    order = await draft(world)
    account = await world.account([])
    assert (await account.call("GET", f"{RESOURCE}/{ORDER}")).status_code == 403
    assert (await account.call("GET", f"{RESOURCE}/{ORDER}/{order['id']}")).status_code == 403
    assert (await account.call("GET", f"/api/v1/meta/{ORDER}")).status_code == 403
    assert (await account.order()).status_code == 403


async def test_an_account_drafts_an_order_and_can_not_submit_it(world: AccountWorld) -> None:
    account = await world.account()
    made = await account.order()
    assert made.status_code == 201, made.text
    order = made.json()
    assert order["grand_total"] is not None
    assert len(order["lines"]) == 1

    path = f"{RESOURCE}/{ORDER}/{order['id']}"
    version = {"version": order["version"]}
    for action in ("submit", "cancel", "amend"):
        refused = await account.call("POST", f"{path}/actions/{action}", json=version)
        assert refused.status_code == 403, (action, refused.text)
        # A program can say which scope it needs without reading the sentence.
        assert refused.json()["details"] == {"entity": ORDER, "right": action}
    changed = await account.call("PATCH", path, json={**version, "notes": "changed"})
    assert changed.status_code == 403
    assert (await account.call("DELETE", path, json=version)).status_code == 403
    assert (await account.call("GET", path)).json()["docstatus"] == 0


async def test_each_action_opens_itself_only(world: AccountWorld) -> None:
    """An account with one action next to reading does that and none of the others."""

    async def attempt(account: Account, action: str) -> int:
        order = await draft(world)
        path = f"{RESOURCE}/{ORDER}/{order['id']}"
        if action in ("cancel", "amend"):
            done = await transition(world.person(), ORDER, order["id"], "submit", order["version"])
            order = done.json()
        if action == "amend":
            done = await transition(world.person(), ORDER, order["id"], "cancel", order["version"])
            order = done.json()
        version = {"version": order["version"]}
        if action == "create":
            return (await account.order()).status_code
        if action == "write":
            return (await account.call("PATCH", path, json={**version, "notes": "x"})).status_code
        if action == "delete":
            return (await account.call("DELETE", path, json=version)).status_code
        return (await account.call("POST", f"{path}/actions/{action}", json=version)).status_code

    actions = ("create", "write", "delete", "submit", "cancel", "amend")
    for given in actions:
        # Amending makes a new document, so it comes with creating.
        named = ("create", "amend") if given == "amend" else (given,)
        account = await world.account(scopes(ORDER, *named))
        allowed = {action for action in actions if await attempt(account, action) < 300}
        assert allowed == set(named), given


async def test_a_scope_opens_its_record_type_only(world: AccountWorld) -> None:
    account = await world.account([{"entity": CUSTOMER, "actions": ["read"]}])
    customers = await account.call("GET", f"{RESOURCE}/{CUSTOMER}")
    assert customers.status_code == 200
    assert customers.json()["items"]
    for other in (ITEM, ORDER, "sales.SalesOrderLine", "core.Company", "core.Comment"):
        assert (await account.call("GET", f"{RESOURCE}/{other}")).status_code == 403, other
        assert (await account.call("GET", f"/api/v1/meta/{other}")).status_code == 403, other


async def test_a_type_that_is_closed_later_refuses_its_scopes(world: AccountWorld) -> None:
    """Choosing `people_only` types is refused; a scope from before closes with the type.

    The change is never committed: every tenant shares the type, and tests that
    run beside this one need it.
    """
    account = await world.account()
    access = await load_account_access(
        world.admin,
        tenant_id=world.tenant_id,
        user_id=uuid.UUID(account.user_id),
        secret_id=uuid.UUID(account.secret_id),
    )

    async def opened() -> bool:
        bundle = await PermissionStore(account=access).for_entity(
            world.admin, tenant_id=world.tenant_id, entity_key=CUSTOMER
        )
        return bool(bundle.permissions)

    assert await opened()
    closing = world.admin.transaction()
    await closing.start()
    try:
        await world.admin.execute(
            "UPDATE meta.entity SET definition = definition || '{\"people_only\": true}'::jsonb"
            " WHERE key = $1",
            CUSTOMER,
        )
        assert not await opened()
    finally:
        await closing.rollback()
    assert await opened()


async def test_a_link_needs_a_scope_on_its_target(world: AccountWorld) -> None:
    """Naming a customer the account can't read would tell that it exists."""
    account = await world.account([scope for scope in DRAFTING if scope["entity"] != CUSTOMER])
    assert (await account.order()).status_code in {400, 403}


async def test_changing_a_document_changes_its_rows(world: AccountWorld) -> None:
    order = await draft(world)
    path = f"{RESOURCE}/{ORDER}/{order['id']}"
    rows = [{"id": order["lines"][0]["id"], "qty": "5"}]
    change = {"version": order["version"], "lines": rows}
    creator = await world.account(scopes(ORDER, "create"))
    assert (await creator.call("PATCH", path, json=change)).status_code == 403
    writer = await world.account(scopes(ORDER, "write"))
    changed = await writer.call("PATCH", path, json=change)
    assert changed.status_code == 200, changed.text
    assert float(changed.json()["lines"][0]["qty"]) == 5


async def test_metadata_shows_what_the_account_may_do(world: AccountWorld) -> None:
    drafter = await world.account()
    reader = await world.account(scopes(ORDER, "read"))
    first = await drafter.call("GET", f"/api/v1/meta/{ORDER}")
    second = await reader.call("GET", f"/api/v1/meta/{ORDER}")
    assert first.json()["caller_rights"]["create"] is True
    assert first.json()["caller_rights"]["submit"] is False
    assert second.json()["caller_rights"]["create"] is False
    # Imports are for people, also where the scopes would do for one.
    writer = await world.account(scopes(ORDER, "create", "write"))
    rights = (await writer.call("GET", f"/api/v1/meta/{ORDER}")).json()["caller_rights"]
    assert (rights["create"], rights["write"], rights["import"]) == (True, True, False)
    # A cached answer of one account must not serve another.
    assert first.headers["etag"] != second.headers["etag"]


async def test_me_names_the_scopes_and_no_roles(world: AccountWorld) -> None:
    account = await world.account(scopes(ORDER, "create"))
    body = (await account.call("GET", "/api/v1/me")).json()
    assert body["principal_type"] == "service"
    assert body["roles"] == []
    assert f"{ORDER}:create" in body["scopes"]
    assert f"{ORDER}:submit" not in body["scopes"]


async def test_bulk_creates_and_updates_ask_the_same(world: AccountWorld) -> None:
    account = await world.account()
    items = [world.order_values()]
    path = f"{RESOURCE}/{ORDER}/bulk"
    made = await account.call("POST", path, json={"mode": "create", "items": items})
    assert made.status_code == 201, made.text
    order = await draft(world)
    change = {"id": order["id"], "version": order["version"], "notes": "x"}
    refused = await account.call("POST", path, json={"mode": "update", "items": [change]})
    assert refused.status_code == 403


async def test_a_repeated_request_is_answered_once(world: AccountWorld) -> None:
    account = await world.account()
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    answers = [
        await account.call(
            "POST", f"{RESOURCE}/{ORDER}", json=world.order_values(), headers=headers
        )
        for _ in range(2)
    ]
    assert [answer.status_code for answer in answers] == [201, 201]
    assert answers[0].json()["id"] == answers[1].json()["id"]


# ---------------------------------------------------------------------------
# Field levels
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(loop_scope="module")
async def secret_note(world: AccountWorld) -> AsyncIterator[str]:
    """The notes of a customer raised to level 1, which Tenant Admins read and write."""
    name = "notes"
    payload = {"field": name, "property": "permlevel", "value": 1}
    await world.admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb)",
        world.tenant_id,
        CUSTOMER,
        json.dumps(payload),
    )
    await world.admin.execute(
        "INSERT INTO meta.permission (module, entity_key, role, permlevel, can_read, can_write)"
        " VALUES ('crm', $1, 'Tenant Admin', 1, true, true)",
        CUSTOMER,
    )
    _forget()
    yield name
    await world.admin.execute(
        "DELETE FROM meta.permission WHERE entity_key = $1 AND permlevel = 1", CUSTOMER
    )
    await world.admin.execute(
        "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'property_override'",
        world.tenant_id,
    )
    _forget()


def _forget() -> None:
    from erp_core.metadata.compiler import invalidate_all_cached

    invalidate_all_cached()


async def test_a_higher_field_level_must_be_named(world: AccountWorld, secret_note: str) -> None:
    person = world.person()
    made = await create(person, CUSTOMER, {"customer_name": "Level Ltd", secret_note: "pays late"})
    path = f"{RESOURCE}/{CUSTOMER}/{made['id']}"
    plain = await world.account([{"entity": CUSTOMER, "actions": ["write"]}])
    full = await world.account([{"entity": CUSTOMER, "actions": ["write"], "field_levels": [1]}])

    assert secret_note not in (await plain.call("GET", path)).json()
    assert (await full.call("GET", path)).json()[secret_note] == "pays late"
    change = {"version": made["version"], secret_note: "changed"}
    refused = await plain.call("PATCH", path, json=change)
    assert refused.status_code in {400, 403}
    assert (await full.call("PATCH", path, json=change)).status_code == 200


async def test_amending_ends_with_the_right_to_create(
    world: AccountWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person keeps fields of level 1, which is no reason to make new documents."""
    held = PermissionStore._role_bundle
    everything = {"at level 0"}

    async def grants(self: PermissionStore, *args: Any, **kwargs: Any) -> PermissionBundle:
        """Orders with a level 1 that admins write; later they only read level 0."""
        bundle = await held(self, *args, **kwargs)
        if bundle.entity_key != ORDER:
            return bundle
        level_1 = PermissionRow(
            ORDER, "Tenant Admin", 1, frozenset({"read", "write"}), if_owner=False
        )
        reading = PermissionRow(ORDER, "Tenant Admin", 0, frozenset({"read"}), if_owner=False)
        level_0 = bundle.permissions if everything else (reading,)
        return replace(bundle, permissions=(*level_0, level_1))

    monkeypatch.setattr(PermissionStore, "_role_bundle", grants)
    account = await world.account(
        [
            {"entity": ORDER, "actions": ["create", "write", "amend"], "field_levels": [1]},
            *DRAFTING[1:],
        ]
    )
    order = await draft(world)
    for action in ("submit", "cancel"):
        order = (
            await transition(world.person(), ORDER, order["id"], action, order["version"])
        ).json()
    amend = f"{RESOURCE}/{ORDER}/{order['id']}/actions/amend"
    everything.clear()
    version = {"version": order["version"]}
    assert (await api_request(world.person(), "POST", amend, json=version)).status_code == 403
    assert (await account.call("POST", amend, json=version)).status_code == 403
    assert (await account.order()).status_code == 403
    rights = (await account.call("GET", f"/api/v1/meta/{ORDER}")).json()["caller_rights"]
    assert rights["create"] is False
    comments = f"{RESOURCE}/{ORDER}/{order['id']}/comments"
    assert (await account.call("POST", comments, json={"body": "hi"})).status_code == 403
    everything.add("at level 0")
    assert (await account.call("POST", amend, json=version)).status_code < 300


# ---------------------------------------------------------------------------
# Limits to certain records
# ---------------------------------------------------------------------------
async def test_a_limit_on_items_leaves_orders_open_to_read(world: AccountWorld) -> None:
    """What the window says: the account sees all orders. Their rows count when it writes."""
    masters = world.shop["masters"]
    other_item = [{"item": masters["item_b"]["id"], "qty": "1", "rate": "1"}]
    foreign = await draft(world, lines=other_item)
    account = await world.account(limits=[{"entity": ITEM, "values": [masters["item_a"]["id"]]}])

    listed = (await account.call("GET", f"{RESOURCE}/{ORDER}")).json()["items"]
    assert foreign["id"] in {order["id"] for order in listed}
    assert (await account.call("GET", f"{RESOURCE}/{ORDER}/{foreign['id']}")).status_code == 200
    assert (await account.order()).status_code == 201
    assert (await account.order(lines=other_item)).status_code == 403


async def test_a_limit_narrows_reading_and_writing(world: AccountWorld) -> None:
    other = await create(world.person(), CUSTOMER, {"customer_name": "Elsewhere Ltd"})
    foreign = await draft(world, customer=other["id"])
    own = await draft(world)
    mine = world.shop["masters"]["customer"]["id"]
    account = await world.account(
        scopes(ORDER, "create", "write"), limits=[{"entity": CUSTOMER, "values": [mine]}]
    )

    listed = (await account.call("GET", f"{RESOURCE}/{ORDER}")).json()["items"]
    assert {order["customer"] for order in listed} == {mine}
    customers = (await account.call("GET", f"{RESOURCE}/{CUSTOMER}")).json()["items"]
    assert [customer["id"] for customer in customers] == [mine]
    assert (await account.call("GET", f"{RESOURCE}/{ORDER}/{foreign['id']}")).status_code == 404

    assert (await account.order()).status_code == 201
    assert (await account.order(customer=other["id"])).status_code in {400, 403, 404}
    moved = await account.call(
        "PATCH",
        f"{RESOURCE}/{ORDER}/{own['id']}",
        json={"version": own["version"], "customer": other["id"]},
    )
    assert moved.status_code in {400, 403, 404}


async def test_the_limits_of_the_person_hold_as_well(world: AccountWorld) -> None:
    """An administrator who sees one customer can't open the others through an account."""
    mine = world.shop["masters"]["customer"]["id"]
    other = await create(world.person(), CUSTOMER, {"customer_name": "Unseen Ltd"})
    account = await world.account(limits=[{"entity": CUSTOMER, "values": [mine, other["id"]]}])
    await world.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, $3, $4)",
        world.tenant_id,
        world.user_id(),
        CUSTOMER,
        uuid.UUID(other["id"]),
    )
    try:
        seen = (await account.call("GET", f"{RESOURCE}/{CUSTOMER}")).json()["items"]
        assert [customer["id"] for customer in seen] == [other["id"]]
        assert (await account.order(customer=mine)).status_code == 403
        assert (await account.order(customer=other["id"])).status_code == 201
        only_mine = await world.create(limits=[{"entity": CUSTOMER, "values": [mine]}])
        assert only_mine.status_code == 400  # a record the person can't see themselves
    finally:
        await world.admin.execute(
            "DELETE FROM core.user_permission WHERE tenant_id = $1", world.tenant_id
        )


async def test_record_rules_of_the_person_bind_the_account(world: AccountWorld) -> None:
    order = await draft(world, notes="hidden 412")
    account = await world.account()
    path = f"{RESOURCE}/{ORDER}/{order['id']}"
    assert (await account.call("GET", path)).status_code == 200
    await world.admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'record_rule', $3::jsonb)",
        world.tenant_id,
        ORDER,
        json.dumps(
            {
                "entity": ORDER,
                "roles": ["Tenant Admin"],
                "apply_to": ["read"],
                "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
            }
        ),
    )
    _forget()
    try:
        hidden = await account.call("GET", path)
        assert hidden.status_code == 404, hidden.text
        # "Own" is what the account made, not what the person made.
        made = await account.order()
        assert made.status_code == 201, made.text
        mine = f"{RESOURCE}/{ORDER}/{made.json()['id']}"
        assert (await account.call("GET", mine)).status_code == 200
    finally:
        await world.admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'record_rule'",
            world.tenant_id,
        )
        _forget()


# ---------------------------------------------------------------------------
# The people behind an account
# ---------------------------------------------------------------------------
async def test_an_account_loses_what_its_person_loses(world: AccountWorld) -> None:
    account = await world.account()
    assert (await account.order()).status_code == 201
    async with world.without_role("Tenant Admin", "Tenant Admin"):
        assert (await account.order()).status_code == 403
        assert (await account.call("GET", f"{RESOURCE}/{ORDER}")).status_code == 403
    assert (await account.order()).status_code == 201


async def test_a_grant_for_own_records_covers_what_the_account_made(world: AccountWorld) -> None:
    """A Sales User writes their own orders only; for the account "own" is what it made.

    Files show it: ordinary changes take such grants on every document that can
    be read, for people as well (#433).
    """
    sales = world.person("Sales User", "System Manager")
    account = await world.account(scopes(ORDER, "read", "create", "write"), by=sales)
    made = await account.order()
    assert made.status_code == 201, made.text
    foreign = await create(world.person("Sales User"), ORDER, world.order_values())
    file = {"filename": "a.pdf", "content_type": "application/pdf", "size": 10}
    for order_id, allowed in ((made.json()["id"], True), (foreign["id"], False)):
        path = f"{RESOURCE}/{ORDER}/{order_id}/attachments"
        assert (await account.call("GET", path)).status_code == 200
        answer = await account.call("POST", f"{path}/uploads", json=file)
        assert (answer.status_code != 403) is allowed, answer.text


async def test_a_deactivated_person_leaves_the_account_without_rights(world: AccountWorld) -> None:
    account = await world.account()
    member = (world.tenant_id, world.user_id())
    await world.admin.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
        " VALUES ($1, $2, false, now()) ON CONFLICT (tenant_id, user_id)"
        " DO UPDATE SET is_active = false, deactivated_at = now()",
        *member,
    )
    try:
        assert (await account.order()).status_code == 403
    finally:
        await world.admin.execute(
            "UPDATE core.tenant_member SET is_active = true, deactivated_at = NULL"
            " WHERE tenant_id = $1 AND user_id = $2",
            *member,
        )
    assert (await account.order()).status_code == 201


@asynccontextmanager
async def _without_sales(world: AccountWorld, role: str) -> AsyncIterator[None]:
    """The module `sales` blocked for one person."""
    profile = await world.admin.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'No sales 412', ARRAY['sales']) RETURNING id",
        world.tenant_id,
    )
    await world.admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        world.tenant_id,
        world.user_id(role),
        profile,
    )
    try:
        yield
    finally:
        await world.admin.execute("DELETE FROM core.module_profile WHERE id = $1", profile)


async def test_a_blocked_module_is_blocked_for_the_account(world: AccountWorld) -> None:
    account = await world.account()
    async with _without_sales(world, "Tenant Admin"):
        assert (await account.order()).status_code == 403
        assert (await account.call("GET", f"{RESOURCE}/{CUSTOMER}")).status_code == 200


async def _account_of_two(world: AccountWorld) -> tuple[str, str]:
    """The id and a token of an account: the admin set its scopes, a manager issued the secret."""
    manager = world.person("Sales Manager", "System Manager")
    made = (await world.create([{"entity": ORDER, "actions": ["read"]}])).json()
    issued = (await world.issue(made["id"], by=manager)).json()
    token = await world.token(made["id"], issued["client_secret"])
    assert token is not None
    return made["id"], token


@pytest.mark.parametrize("role", ["Tenant Admin", "Sales Manager"])
async def test_each_of_two_people_bounds_the_account(world: AccountWorld, role: str) -> None:
    _, token = await _account_of_two(world)
    orders = f"{RESOURCE}/{ORDER}"
    assert (await world.call(token, "GET", orders)).status_code == 200
    async with _without_sales(world, role):
        assert (await world.call(token, "GET", orders)).status_code == 403
    async with world.without_role(role, role):
        assert (await world.call(token, "GET", orders)).status_code == 403
    assert (await world.call(token, "GET", orders)).status_code == 200


@pytest.mark.parametrize(
    "forgotten",
    [
        "UPDATE core.service_account SET granted_by = NULL WHERE id = $1",
        "UPDATE core.service_account_secret SET created_by = NULL WHERE account_id = $1",
    ],
)
async def test_an_account_stops_when_one_of_its_people_is_deleted(
    world: AccountWorld, forgotten: str
) -> None:
    """What deleting a user leaves behind: the other person alone is not enough."""
    account_id, token = await _account_of_two(world)
    await world.admin.execute(forgotten, uuid.UUID(account_id))
    assert (await world.call(token, "GET", f"{RESOURCE}/{ORDER}")).status_code == 403


# ---------------------------------------------------------------------------
# Shares, files, comments, history
# ---------------------------------------------------------------------------
async def test_a_share_with_everyone_opens_nothing_for_an_account(world: AccountWorld) -> None:
    order = await draft(world)
    account = await world.account([{"entity": CUSTOMER, "actions": ["read"]}])
    await world.admin.execute(
        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, can_write, created_by)"
        " VALUES ($1, $2, $3, true, $4)",
        world.tenant_id,
        ORDER,
        uuid.UUID(order["id"]),
        world.user_id(),
    )
    path = f"{RESOURCE}/{ORDER}/{order['id']}"
    assert (await account.call("GET", path)).status_code == 403
    change = {"version": order["version"], "notes": "x"}
    assert (await account.call("PATCH", path, json=change)).status_code == 403


async def test_files_follow_the_document(world: AccountWorld) -> None:
    order = await draft(world)
    path = f"{RESOURCE}/{ORDER}/{order['id']}/attachments"
    reader = await world.account(scopes(ORDER, "read"))
    stranger = await world.account([{"entity": CUSTOMER, "actions": ["read"]}])
    file = {"filename": "a.pdf", "content_type": "application/pdf", "size": 10}
    assert (await reader.call("GET", path)).status_code == 200
    assert (await stranger.call("GET", path)).status_code == 403
    assert (await reader.call("POST", f"{path}/uploads", json=file)).status_code == 403


async def test_the_history_names_the_account(world: AccountWorld) -> None:
    account = await world.account(scopes(ORDER, "create", "write"), name="Web shop 412")
    order = (await account.order()).json()
    path = f"{RESOURCE}/{ORDER}/{order['id']}"
    change = {"version": order["version"], "notes": "from the shop"}
    assert (await account.call("PATCH", path, json=change)).status_code == 200
    said = await account.call("POST", f"{path}/comments", json={"body": "Drafted by the shop"})
    assert said.status_code == 201, said.text

    actor = await world.admin.fetchval(
        "SELECT actor FROM audit.change_log WHERE tenant_id = $1 AND document_id = $2"
        " ORDER BY id DESC LIMIT 1",
        world.tenant_id,
        uuid.UUID(order["id"]),
    )
    assert str(actor) == account.user_id
    timeline = await api_request(world.person(), "GET", f"{path}/timeline")
    assert "Web shop 412" in timeline.text
    await api_request(world.person(), "DELETE", f"/api/v1/access/service-accounts/{account.id}")
    timeline = await api_request(world.person(), "GET", f"{path}/timeline")
    assert "Web shop 412" in timeline.text


async def test_comments_need_the_document(world: AccountWorld) -> None:
    order = await draft(world)
    account = await world.account([{"entity": CUSTOMER, "actions": ["read"]}])
    path = f"{RESOURCE}/{ORDER}/{order['id']}/comments"
    assert (await account.call("GET", path)).status_code == 403
    assert (await account.call("POST", path, json={"body": "hello"})).status_code == 403


async def test_reading_alone_is_not_enough_to_comment(world: AccountWorld) -> None:
    """A comment notifies people, so a program that only reads can't write one."""
    order = await draft(world)
    path = f"{RESOURCE}/{ORDER}/{order['id']}/comments"
    comment = {"body": "hello", "mentions": [str(world.user_id())]}
    for actions, status in ((("read",), 403), (("create",), 201), (("write",), 201)):
        account = await world.account(scopes(ORDER, *actions))
        assert (await account.call("GET", path)).status_code == 200
        said = await account.call("POST", path, json=comment)
        assert said.status_code == status, (actions, said.text)
    # Nor change one it wrote when it could.
    await world.patch(account.id, scopes=scopes(ORDER, "read"))
    edited = await account.call("PATCH", f"{path}/{said.json()['id']}", json={"body": "more"})
    assert edited.status_code == 403


async def test_a_mention_goes_to_people_who_can_read_the_document(world: AccountWorld) -> None:
    """By their own rights: the scopes of the account that mentions them say nothing."""
    order = await draft(world)
    account = await world.account()
    path = f"{RESOURCE}/{ORDER}/{order['id']}/comments"
    for role, status in (("Sales Manager", 201), ("Director", 400)):
        comment = {"body": "please look", "mentions": [str(world.user_id(role))]}
        said = await account.call("POST", path, json=comment)
        assert said.status_code == status, (role, said.text)


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------
async def test_an_unknown_action_is_not_found(world: AccountWorld) -> None:
    order = await draft(world)
    account = await world.account(scopes(ORDER, "create", "submit"))
    path = f"{RESOURCE}/{ORDER}/{order['id']}/actions/sumbit"
    version = {"version": order["version"]}
    assert (await api_request(world.person(), "POST", path, json=version)).status_code == 404
    assert (await account.call("POST", path, json=version)).status_code == 404


async def test_a_workflow_step_needs_a_person(world: AccountWorld) -> None:
    """With every scope on the record type, an account still approves nothing."""
    workflow = {
        "workflow": "Order approval 412",
        "states": [
            {"name": "Draft", "docstatus": 0, "edit_roles": ["Tenant Admin"]},
            {"name": "Approved", "docstatus": 1},
        ],
        "transitions": [
            {"name": "Approve", "from": "Draft", "to": "Approved", "roles": ["Tenant Admin"]}
        ],
    }
    saved = await api_request(
        world.person(), "PUT", f"/api/v1/meta/{ORDER}/workflow", json=workflow
    )
    if saved.status_code >= 400:
        pytest.fail(saved.text)
    _forget()
    try:
        account = await world.account(scopes(ORDER, "create", "write", "submit", "cancel"))
        order = (await account.order()).json()
        path = f"{RESOURCE}/{ORDER}/{order['id']}"
        version = {"version": order["version"]}
        for answer in (
            await account.call("POST", f"{path}/actions/Approve", json=version),
            await account.call("PATCH", path, json={**version, "notes": "x"}),
        ):
            assert answer.status_code == 403, answer.text
            assert "service account" in answer.json()["detail"]
            assert "person" in answer.json()["detail"]
        submitted = await account.call("POST", f"{path}/actions/submit", json=version)
        assert submitted.status_code in {400, 403}
        assert (await account.call("GET", path)).json()["docstatus"] == 0
        approved = await transition(world.person(), ORDER, order["id"], "Approve", order["version"])
        assert approved.status_code == 200, approved.text
    finally:
        await world.admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'workflow'",
            world.tenant_id,
        )
        _forget()


# ---------------------------------------------------------------------------
# People are untouched
# ---------------------------------------------------------------------------
async def test_a_person_still_needs_write_to_fill_in_a_document(world: AccountWorld) -> None:
    """`create` covers the fields for an account; for a role it does not."""
    seller = world.person("Sales User")
    order = await create(seller, ORDER, world.order_values())
    changed = await patch(seller, ORDER, order["id"], order["version"], {"notes": "own"})
    assert changed.status_code == 200


# ---------------------------------------------------------------------------
# Exports and reports
# ---------------------------------------------------------------------------
EXPORT = f"/api/v1/m/import_export/export/{ORDER}"
REPORT = "/api/v1/m/reporting/run/builder"


async def test_an_export_needs_its_own_action_and_stays_with_the_account(
    world: AccountWorld,
) -> None:
    await draft(world)
    reader = await world.account(scopes(ORDER, "read"))
    assert (await reader.call("POST", EXPORT, json={"columns": ["name"]})).status_code == 403

    exporter = await world.account(scopes(ORDER, "export"))
    started = await exporter.call("POST", EXPORT, json={"columns": ["name"]})
    assert started.status_code == 201, started.text
    job = f"{EXPORT}/{started.json()['job_id']}"
    assert (await exporter.call("GET", job)).status_code == 200
    assert "SAL-ORD-" in (await exporter.call("GET", f"{job}/download")).text

    other = await world.account(scopes(ORDER, "export"))
    for path in (job, f"{job}/download"):
        assert (await other.call("GET", path)).status_code == 404
    # The file goes with the scope.
    await world.patch(exporter.id, scopes=scopes(ORDER, "read"))
    assert (await exporter.call("GET", f"{job}/download")).status_code == 404


async def test_an_export_holds_the_limited_records_only(world: AccountWorld) -> None:
    other = await create(world.person(), CUSTOMER, {"customer_name": "Not exported Ltd"})
    foreign = await draft(world, customer=other["id"])
    own = await draft(world)
    account = await world.account(
        scopes(ORDER, "export"),
        limits=[{"entity": CUSTOMER, "values": [world.shop["masters"]["customer"]["id"]]}],
    )
    started = await account.call("POST", EXPORT, json={"columns": ["name"]})
    text = (await account.call("GET", f"{EXPORT}/{started.json()['job_id']}/download")).text
    assert own["name"] in text
    assert foreign["name"] not in text


async def test_a_report_needs_its_own_action(world: AccountWorld) -> None:
    await draft(world)
    grouped = {
        "fields": ["status"],
        "group_by": "status",
        "measures": [{"measure": "count"}],
    }
    for definition in (
        {"fields": ["name", "status"]},
        grouped,
    ):
        body = {"entity": ORDER, "definition": definition}
        reader = await world.account(scopes(ORDER, "read"))
        assert (await reader.call("POST", REPORT, json=body)).status_code == 403, body
        reporter = await world.account(scopes(ORDER, "report"))
        answer = await reporter.call("POST", REPORT, json=body)
        assert answer.status_code == 200, answer.text
        assert answer.json().get("rows") or answer.json()["groups"]
        # People need the right to read, as before.
        assert (await api_request(world.person(), "POST", REPORT, json=body)).status_code == 200


async def test_a_report_file_is_not_for_accounts(world: AccountWorld) -> None:
    """The worker that writes it knows roles only; with every scope the answer is no."""
    linked = {"fields": ["name", "customer.customer_name"]}
    account = await world.account(
        [
            {"entity": ORDER, "actions": ["export", "report"]},
            {"entity": CUSTOMER, "actions": ["export"]},
        ]
    )
    shown = await account.call("POST", REPORT, json={"entity": ORDER, "definition": linked})
    assert shown.status_code == 200, shown.text
    assert shown.json()["can_export"] is False
    ordered = await account.call(
        "POST",
        "/api/v1/m/reporting/runs",
        json={"kind": "export", "entity_key": ORDER, "definition": linked},
    )
    assert ordered.status_code == 403


async def test_the_menu_lists_what_the_account_can_read(world: AccountWorld) -> None:
    """How the MCP server finds out what an agent can use, without pages for people."""
    account = await world.account()
    menu = (await account.call("GET", "/api/v1/meta/navigation")).json()["navigation"]
    assert {entry["path"] for entry in menu} == {f"/app/{key}" for key in (ORDER, CUSTOMER, ITEM)}
    nothing = await world.account([])
    assert (await nothing.call("GET", "/api/v1/meta/navigation")).json()["navigation"] == []
