"""Creating service accounts, their secrets and sign-in (issue #412, ADR 0014)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import asyncpg
import pytest
import pytest_asyncio
from account_world import (
    ACCOUNTS,
    CUSTOMER,
    DRAFTING,
    ITEM,
    ORDER,
    AccountWorld,
    account_world,
)
from erp_core.custom_entities.names import BUILDER
from erp_core.data import TenantConnection
from erp_core.db import EngineTransaction
from erp_core.deps import RequestContext
from erp_core.errors import ValidationError
from erp_core.kernel.account_admin import create_account, hash_secret, issue_secret
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entities, get_compiled_entity
from erp_core.permissions import PermissionBundle, PermissionRow, PermissionStore
from erp_core.testing.queries import logged_queries
from fastapi import FastAPI
from pilot_fixture import api_request, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

REPO_ROOT = Path(__file__).resolve().parents[3]
ORDERS = f"/api/v1/resource/{ORDER}"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


# ---------------------------------------------------------------------------
# Who may manage accounts, and what they may give
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["Sales Manager", "Director", "Stock User"])
async def test_only_administrators_manage_accounts(world: AccountWorld, role: str) -> None:
    account = (await world.create()).json()
    person = world.person(role)
    path = f"{ACCOUNTS}/{account['id']}"
    for method, target, body in (
        ("GET", ACCOUNTS, None),
        ("GET", f"{ACCOUNTS}/record-types", None),
        ("GET", path, None),
        ("POST", ACCOUNTS, {"name": "Mine"}),
        ("PATCH", path, {"version": 1, "enabled": False}),
        ("DELETE", path, None),
        ("POST", f"{path}/secrets", {}),
        ("DELETE", f"{path}/secrets/{uuid.uuid4()}", None),
    ):
        answer = await api_request(person, method, target, json=body)
        assert answer.status_code == 403, (method, target, answer.text)


async def test_nobody_gives_more_than_they_have(world: AccountWorld) -> None:
    """A System Manager may manage accounts here, and holds no right on documents."""
    sales = world.person("Sales User", "System Manager")
    refused = await world.create([{"entity": ORDER, "actions": ["cancel"]}], by=sales)
    assert refused.status_code == 403, refused.text
    assert f"{ORDER}: cancel" in refused.json()["detail"]
    # Read, create and submit are theirs, write only on their own orders.
    allowed = await world.create(
        [{"entity": ORDER, "actions": ["create", "submit", "write"]}], by=sales
    )
    assert allowed.status_code == 201, allowed.text


async def test_an_existing_account_is_no_way_around(world: AccountWorld) -> None:
    """Changing, enabling or issuing a secret needs every right the account has."""
    account = (await world.create([{"entity": ORDER, "actions": ["cancel"]}])).json()
    sales = world.person("Sales User", "System Manager")
    same = [{"entity": ORDER, "actions": ["cancel"]}]
    changes: tuple[dict[str, Any], ...] = ({"scopes": same}, {"limits": []})
    for change in changes:
        assert (await world.patch(account["id"], by=sales, **change)).status_code == 403, change
    assert (await world.issue(account["id"], by=sales)).status_code == 403
    # Taking away is always possible.
    assert (await world.patch(account["id"], by=sales, enabled=False)).status_code == 200
    assert (await world.patch(account["id"], by=sales, enabled=True)).status_code == 403
    assert (await world.patch(account["id"], enabled=True)).status_code == 200


async def test_whoever_issues_the_secret_bounds_it_too(world: AccountWorld) -> None:
    """The one who knows the secret may be somebody else than the one who set the scopes."""
    manager = world.person("Sales Manager", "System Manager")
    account = (await world.create(by=world.person())).json()
    issued = await world.issue(account["id"], by=manager)
    assert issued.status_code == 201, issued.text
    token = await world.token(account["id"], issued.json()["client_secret"])
    assert token is not None
    assert (await world.call(token, "GET", ORDERS)).status_code == 200
    async with world.without_role("Sales Manager", "Sales Manager"):
        assert (await world.call(token, "GET", ORDERS)).status_code == 403
        listed = (await api_request(world.person(), "GET", f"{ACCOUNTS}/{account['id']}")).json()
        # The page names the secret to replace; whoever set the scopes is all right.
        assert listed["secrets"][0]["not_in_effect"][ORDER] == ["read", "create"]
        assert listed["not_in_effect"] == {}


async def test_the_list_of_record_types_offers_what_the_caller_holds(world: AccountWorld) -> None:
    async def offered(*roles: str) -> dict[str, Any]:
        person = world.person(*roles)
        answer = await api_request(person, "GET", f"{ACCOUNTS}/record-types")
        assert answer.status_code == 200, answer.text
        return {item["entity"]: item for item in answer.json()["items"]}

    boss = await offered("Tenant Admin")
    assert {"read", "create", "write", "submit", "cancel", "amend"} <= set(boss[ORDER]["actions"])
    assert "submit" not in boss[CUSTOMER]["actions"]  # customers are never submitted
    assert boss[CUSTOMER]["label"] == "Customer"
    # Rows, settings, comments and modules that are off can't be named.
    assert not {
        "sales.SalesOrderLine",
        "core.TaxSettings",
        "core.Comment",
        "accounting.JournalEntry",
        "webhooks.WebhookSubscription",
    } & set(boss)
    seller = await offered("Sales User", "System Manager")
    assert "cancel" not in seller[ORDER]["actions"]


@pytest.mark.parametrize(
    "scope",
    [
        {"entity": "sales.SalesOrderLine", "actions": ["read"]},
        {"entity": "core.TaxSettings", "actions": ["read"]},
        {"entity": "core.Comment", "actions": ["read"]},
        {"entity": "accounting.JournalEntry", "actions": ["read"]},
        {"entity": "sales.*", "actions": ["read"]},
        {"entity": "nothing.Here", "actions": ["read"]},
        {"entity": CUSTOMER, "actions": ["submit"]},
        {"entity": CUSTOMER, "actions": ["share"]},
        {"entity": CUSTOMER, "actions": []},
        {"entity": ORDER, "actions": ["amend"]},
        {"entity": CUSTOMER, "actions": ["read"], "field_levels": [10]},
    ],
)
async def test_a_scope_must_make_sense(world: AccountWorld, scope: dict[str, Any]) -> None:
    answer = await world.create([scope])
    assert answer.status_code == 400, answer.text
    assert answer.json()["errors"][0]["field"] == "scopes"


async def test_a_limit_must_name_known_records(world: AccountWorld) -> None:
    for limit in (
        {"entity": CUSTOMER, "values": [str(uuid.uuid4())]},
        {"entity": "nothing.Here", "values": [str(uuid.uuid4())]},
    ):
        answer = await world.create(limits=[limit])
        assert answer.status_code == 400, answer.text
        assert answer.json()["errors"][0]["field"] == "limits"
    assert (await world.create(limits=[{"entity": CUSTOMER, "values": []}])).status_code == 422


async def test_a_limit_on_an_unseen_record_can_stay_or_go(world: AccountWorld) -> None:
    """Whoever takes an account over may not see its record; the answer never names it."""
    person = world.person()
    hidden = await create(person, CUSTOMER, {"customer_name": f"Hidden {uuid.uuid4().hex}"})
    seen = await create(person, CUSTOMER, {"customer_name": f"Seen {uuid.uuid4().hex}"})
    limit = {"entity": CUSTOMER, "values": [hidden["id"]]}
    account = (await world.create(limits=[limit])).json()
    await world.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, $3, $4)",
        world.tenant_id,
        world.user_id(),
        CUSTOMER,
        uuid.UUID(seen["id"]),
    )
    try:
        both = {"entity": CUSTOMER, "values": sorted([hidden["id"], seen["id"]])}
        kept = await world.patch(account["id"], limits=[both])
        assert kept.status_code == 200, kept.text
        assert kept.json()["limits"] == [both]
        assert (await world.patch(account["id"], limits=[])).status_code == 200
        # It is gone now, so it would be a new one.
        refused = await world.patch(account["id"], limits=[limit])
        assert refused.status_code == 400
        assert hidden["id"] not in refused.text
        hungarian = await api_request(
            person,
            "POST",
            ACCOUNTS,
            json={"name": "Limited", "limits": [limit]},
            headers={"Accept-Language": "hu"},
        )
        assert "nem létezik" in hungarian.json()["detail"]
    finally:
        await world.admin.execute(
            "DELETE FROM core.user_permission WHERE tenant_id = $1", world.tenant_id
        )


async def test_record_types_say_which_limits_narrow_them(world: AccountWorld) -> None:
    answer = await api_request(world.person(), "GET", f"{ACCOUNTS}/record-types")
    links = {item["entity"]: item["links"] for item in answer.json()["items"]}
    assert CUSTOMER in links[ORDER]
    assert CUSTOMER not in links[ITEM]


async def test_record_types_name_their_module_in_the_readers_language(world: AccountWorld) -> None:
    async def names(language: str) -> dict[str, str]:
        answer = await api_request(
            world.person(),
            "GET",
            f"{ACCOUNTS}/record-types",
            headers={"accept-language": language},
        )
        return {item["module"]: item["module_label"] for item in answer.json()["items"]}

    hungarian = await names("hu")
    assert (hungarian["crm"], hungarian["sales"]) == ("CRM", "Értékesítés")
    assert hungarian["inventory"] == "Készlet"
    # The company is closed to service accounts, and Core has no other record type for them.
    assert "core" not in hungarian
    assert (await names("en"))["sales"] == "Sales"


@pytest.mark.parametrize("language", ["en", "hu"])
async def test_no_two_modules_have_one_name(language: str) -> None:
    """Their record types would stand under one heading."""
    from erp_api.navigation import module_label

    modules = [path.parent.name for path in (REPO_ROOT / "modules").glob("*/module.yaml")]
    names = [module_label(language, module) for module in ["core", *modules]]
    assert len(set(names)) == len(names) > 10


async def test_a_module_without_a_menu_section_has_a_name_of_its_own() -> None:
    from erp_api.navigation import module_label

    assert module_label("hu", "core") == "Alap"
    assert module_label("hu", "tax_hu") == "Magyar áfa"
    assert module_label("hu", "exchange_rates") == "Árfolyamok"


async def test_the_list_of_record_types_takes_a_few_queries(world: AccountWorld) -> None:
    """However many types there are: about 200 queries became one per table."""
    ctx = RequestContext(
        user_id=str(world.user_id()),
        tenant_id=str(world.tenant_id),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )

    from erp_api.service_accounts import list_record_types

    async def ask() -> tuple[int, dict[str, Any]]:
        tx = EngineTransaction(cast("Any", world.admin), tenant_id=world.tenant_id)
        async with logged_queries(world.admin) as queries:
            offered = await list_record_types(ctx, tx, "en")
        return len(queries), {item.entity: item for item in offered.items}

    _, before = await ask()
    assert len(before) > 20
    count, again = await ask()
    assert again == before
    assert count <= 11, count
    # A change to one type costs that one type.
    await world.admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb),"
        " ($1, $2 || '.form', 'view_patch', $4::jsonb),"
        # On a row type: it belongs to every type with such a table as well.
        " ($1, $2 || 'Line', 'property_override', $5::jsonb)",
        world.tenant_id,
        ORDER,
        json.dumps({"field": "notes", "property": "permlevel", "value": 1}),
        json.dumps({"operations": [{"op": "hide", "ref": "sec_main"}]}),
        json.dumps({"field": "qty", "property": "label", "value": "Pieces"}),
    )
    try:
        changed, levels = await ask()
        assert count < changed <= count + 20
        assert levels[ORDER].field_levels == before[ORDER].field_levels
        tx = EngineTransaction(cast("Any", world.admin), tenant_id=world.tenant_id)
        types = [key for key in before if key != BUILDER]  # a right without records
        many = await get_compiled_entities(tx, tenant_id=world.tenant_id, entity_keys=types)
        for key, entity in many.items():
            alone, _ = await get_compiled_entity(tx, tenant_id=world.tenant_id, entity_key=key)
            assert entity is alone  # from the same place in the cache
        assert {field.name: field.permlevel for field in many[ORDER].fields}["notes"] == 1
    finally:
        await world.admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", world.tenant_id
        )


async def test_a_link_that_ignores_limits_is_no_reason_to_promise_one(
    world: AccountWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def compiled(*args: Any, **kwargs: Any) -> dict[str, CompiledEntity]:
        """Like the engine's, but the customer of an order ignores User Permissions."""
        entities = await get_compiled_entities(*args, **kwargs)
        order = entities[ORDER]
        fields = [
            field.model_copy(update={"ignore_user_permissions": field.target == CUSTOMER})
            for field in order.fields
        ]
        return {**entities, ORDER: order.model_copy(update={"fields": fields})}

    monkeypatch.setattr("erp_api.service_accounts.get_compiled_entities", compiled)
    answer = await api_request(world.person(), "GET", f"{ACCOUNTS}/record-types")
    links = {item["entity"]: item["links"] for item in answer.json()["items"]}
    assert CUSTOMER not in links[ORDER]


async def test_a_type_without_read_is_not_offered(
    world: AccountWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = PermissionStore._role_bundle

    async def writes_only(self: PermissionStore, *args: Any, **kwargs: Any) -> PermissionBundle:
        bundle = await held(self, *args, **kwargs)
        if bundle.entity_key != ITEM:
            return bundle
        row = PermissionRow(ITEM, "Tenant Admin", 0, frozenset({"write"}), if_owner=False)
        return replace(bundle, permissions=(row,))

    monkeypatch.setattr(PermissionStore, "_role_bundle", writes_only)
    answer = await api_request(world.person(), "GET", f"{ACCOUNTS}/record-types")
    offered = {item["entity"] for item in answer.json()["items"]}
    assert CUSTOMER in offered
    assert ITEM not in offered


async def test_texts_have_a_length(world: AccountWorld) -> None:
    longest = "x" * 500
    made = await world.create(description=longest)
    assert made.json()["description"] == longest
    assert (await world.create(description=f"{longest}x")).status_code == 422
    too_long = await world.patch(made.json()["id"], description=f"{longest}x")
    assert too_long.status_code == 422
    assert (await world.create(name="x" * 101)).status_code == 422
    # The kernel checks it for the command line.
    connection = TenantConnection(world.admin, world.tenant_id)
    with pytest.raises(ValidationError, match="at most 500"):
        await create_account(
            connection,
            world.tenant_id,
            auth_user_id=uuid.uuid4(),
            name="Too long",
            description=f"{longest}x",
            scopes=(),
            limits=(),
            person=world.user_id(),
        )


async def test_names_are_unique_until_an_account_is_deleted(world: AccountWorld) -> None:
    first = await world.create(name="  Web shop  ")
    assert first.json()["name"] == "Web shop"
    before = set(world.sign_in.identities)
    assert (await world.create(name="Web shop")).status_code == 409
    assert (await world.create(name="web SHOP")).status_code == 409
    assert world.sign_in.identities == before  # no identity is left behind
    assert (await world.create(name=" ")).status_code == 400
    path = f"{ACCOUNTS}/{first.json()['id']}"
    assert (await api_request(world.person(), "DELETE", path)).status_code == 204
    assert (await world.create(name="Web shop")).status_code == 201


# ---------------------------------------------------------------------------
# Who answers for an account
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _deactivated(world: AccountWorld, role: str) -> AsyncIterator[None]:
    """One person deactivated, with a name."""
    person = world.user_id(role)
    await world.admin.execute(
        'UPDATE core."user" SET display_name = $2 WHERE id = $1', person, f"{role} Person"
    )
    change = (
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
        " VALUES ($1, $2, $3, $4) ON CONFLICT (tenant_id, user_id)"
        " DO UPDATE SET is_active = $3, deactivated_at = $4"
    )
    await world.admin.execute(change, world.tenant_id, person, False, datetime.now(UTC))
    try:
        yield
    finally:
        await world.admin.execute(change, world.tenant_id, person, True, None)


async def _read(world: AccountWorld, account_id: str, by: FastAPI) -> dict[str, Any]:
    answer = await api_request(by, "GET", f"{ACCOUNTS}/{account_id}")
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    return body


async def test_another_administrator_takes_an_account_over(world: AccountWorld) -> None:
    """Saving the same scopes is enough, then a new secret, then the old one goes."""
    account = await world.account([{"entity": ORDER, "actions": ["read"]}])
    successor = world.person("Sales Manager", "System Manager")
    async with _deactivated(world, "Tenant Admin"):
        left = await _read(world, account.id, successor)
        assert left["granted_by_name"] == "Tenant Admin Person"
        assert left["granted_by_left"] is True
        assert left["not_in_effect"] == {ORDER: ["read"]}
        assert left["secrets"][0]["created_by_left"] is True

        renamed = await world.patch(account.id, by=successor, name=f"New {uuid.uuid4().hex}")
        assert renamed.json()["granted_by_left"] is True  # a name is no taking over
        taken = await world.patch(account.id, by=successor, scopes=left["scopes"])
        assert taken.status_code == 200, taken.text
        assert taken.json()["granted_by_left"] is False
        assert taken.json()["not_in_effect"] == {}
        # The old secret still belongs to who left.
        assert taken.json()["secrets"][0]["not_in_effect"] == {ORDER: ["read"]}
        assert (await account.call("GET", ORDERS)).status_code == 403

        issued = (await world.issue(account.id, by=successor)).json()
        path = f"{ACCOUNTS}/{account.id}/secrets/{account.secret_id}"
        assert (await api_request(successor, "DELETE", path)).status_code == 204
        after = await _read(world, account.id, successor)
        assert [secret["not_in_effect"] for secret in after["secrets"]] == [{}]
        token = await world.token(account.id, issued["client_secret"])
        assert token is not None
        assert (await world.call(token, "GET", ORDERS)).status_code == 200


async def test_a_deleted_person_has_no_name_and_has_left(world: AccountWorld) -> None:
    account = (await world.create()).json()
    await world.admin.execute(
        "UPDATE core.service_account SET granted_by = NULL WHERE id = $1",
        uuid.UUID(account["id"]),
    )
    read = await _read(world, account["id"], world.person())
    assert (read["granted_by_name"], read["granted_by_left"]) == (None, True)
    assert set(read["not_in_effect"]) == {scope["entity"] for scope in DRAFTING}


async def test_the_list_costs_the_same_for_more_accounts(world: AccountWorld) -> None:
    """The page reads each person and each record type once, however many accounts there are."""
    from erp_api.service_accounts import _present

    manager = world.person("Sales Manager", "System Manager")
    for _ in range(4):
        made = (await world.create([{"entity": ORDER, "actions": ["read"]}])).json()
        await world.issue(made["id"])
        await world.issue(made["id"], by=manager)
    rows = await world.admin.fetch(
        "SELECT * FROM core.service_account WHERE tenant_id = $1 AND deleted_at IS NULL"
        " AND scopes @> $2::jsonb ORDER BY created_at DESC LIMIT 4",
        world.tenant_id,
        json.dumps([{"entity": ORDER, "actions": ["read"]}]),
    )
    counts = []
    for some in (rows[:1], rows[:1], rows):
        tx = EngineTransaction(cast("Any", world.admin), tenant_id=world.tenant_id)
        async with logged_queries(world.admin) as queries:
            shown = await _present(tx, world.tenant_id, some)
        assert len(shown) == len(some)
        assert all(len(account.secrets) == 2 for account in shown)
        counts.append(len(queries))
    # The first round includes what the driver asks once about types.
    assert counts[1] == counts[2]


async def test_a_stale_change_is_refused(world: AccountWorld) -> None:
    account = (await world.create()).json()
    path = f"{ACCOUNTS}/{account['id']}"
    change = {"version": account["version"], "name": f"Renamed {uuid.uuid4().hex}"}
    assert (await api_request(world.person(), "PATCH", path, json=change)).status_code == 200
    assert (await api_request(world.person(), "PATCH", path, json=change)).status_code == 409


# ---------------------------------------------------------------------------
# Secrets and sign-in
# ---------------------------------------------------------------------------
async def test_a_secret_is_shown_once_and_stored_as_a_hash(world: AccountWorld) -> None:
    account = (await world.create()).json()
    issued = await world.issue(account["id"])
    assert issued.headers["cache-control"] == "no-store"
    secret = issued.json()["client_secret"]
    assert len(secret) > 40
    listed = await api_request(world.person(), "GET", ACCOUNTS)
    read = await api_request(world.person(), "GET", f"{ACCOUNTS}/{account['id']}")
    for answer in (listed, read):
        assert secret not in answer.text
        assert hash_secret(secret) not in answer.text
    assert read.json()["secrets"][0]["hint"] == secret[-4:]
    row = await world.admin.fetchrow(
        "SELECT * FROM core.service_account_secret WHERE id = $1", uuid.UUID(issued.json()["id"])
    )
    assert row["secret_hash"] == hash_secret(secret)
    assert secret not in str(dict(row))


async def test_every_wrong_sign_in_looks_the_same(world: AccountWorld) -> None:
    good = await world.account()
    off = await world.account()
    await world.patch(off.id, enabled=False)
    gone = await world.account()
    await api_request(world.person(), "DELETE", f"{ACCOUNTS}/{gone.id}")
    for account_id, secret in (
        (good.id, "wrong"),
        (good.id, off.secret),
        (str(uuid.uuid4()), good.secret),
        (off.id, off.secret),
        (gone.id, gone.secret),
    ):
        assert await world.token(account_id, secret) is None
    assert await world.token(good.id, good.secret) is not None


async def test_rotating_keeps_the_old_secret_for_a_while(world: AccountWorld) -> None:
    account = await world.account()
    second = (await world.issue(account.id, overlap_hours=2)).json()
    for secret in (account.secret, second["client_secret"]):
        assert await world.token(account.id, secret) is not None
    assert (await world.issue(account.id)).status_code == 409  # two at most

    await world.admin.execute(
        "UPDATE core.service_account_secret SET expires_at = now() WHERE id = $1",
        uuid.UUID(account.secret_id),
    )
    assert await world.token(account.id, account.secret) is None
    assert (await account.call("GET", ORDERS)).status_code == 401
    assert await world.token(account.id, second["client_secret"]) is not None

    third = (await world.issue(account.id, overlap_hours=0)).json()
    assert await world.token(account.id, second["client_secret"]) is None
    assert await world.token(account.id, third["client_secret"]) is not None


async def _secret_row(world: AccountWorld, secret_id: str) -> asyncpg.Record:
    row = await world.admin.fetchrow(
        "SELECT created_at, expires_at, revoked_at FROM core.service_account_secret WHERE id = $1",
        uuid.UUID(secret_id),
    )
    assert row is not None
    return row


async def test_the_overlap_runs_by_the_clock_of_the_database(world: AccountWorld) -> None:
    """Every check compares with the database's clock; the server's may be ahead of it."""
    account = await world.account()
    second = (await world.issue(account.id, overlap_hours=2, expires_in_days=1)).json()
    earlier, later = [
        await _secret_row(world, secret) for secret in (account.secret_id, second["id"])
    ]
    assert earlier["expires_at"] - later["created_at"] == timedelta(hours=2)
    assert later["expires_at"] - later["created_at"] == timedelta(days=1)

    path = f"{ACCOUNTS}/{account.id}/secrets/{account.secret_id}"
    assert (await api_request(world.person(), "DELETE", path)).status_code == 204
    # Without an overlap no clock is asked: the secret is revoked.
    assert (await world.issue(account.id, overlap_hours=0)).status_code == 201
    assert (await _secret_row(world, second["id"]))["revoked_at"] is not None


async def test_a_new_secret_never_lengthens_the_one_before(world: AccountWorld) -> None:
    account = await world.account()
    soon = await world.admin.fetchval(
        "UPDATE core.service_account_secret SET expires_at = now() + interval '1 hour'"
        " WHERE id = $1 RETURNING expires_at",
        uuid.UUID(account.secret_id),
    )
    assert (await world.issue(account.id, overlap_hours=24)).status_code == 201
    assert (await _secret_row(world, account.secret_id))["expires_at"] == soon


async def test_an_overlap_has_an_end(world: AccountWorld) -> None:
    account = await world.account()
    assert (await world.issue(account.id, overlap_hours=24 * 30 + 1)).status_code == 422
    connection = TenantConnection(world.admin, world.tenant_id)
    for overlap in (timedelta(days=30, seconds=1), timedelta(seconds=-1)):
        with pytest.raises(ValidationError, match="Invalid overlap"):
            await issue_secret(
                connection,
                world.tenant_id,
                uuid.UUID(account.id),
                person=world.user_id(),
                overlap=overlap,
            )


async def test_two_requests_at_once_leave_two_secrets(world: AccountWorld) -> None:
    account = await world.account()
    answers = await asyncio.gather(*(world.issue(account.id) for _ in range(4)))
    assert sorted(answer.status_code for answer in answers) == [201, 409, 409, 409]


async def test_changes_hold_from_the_next_request(world: AccountWorld) -> None:
    """The token stays valid for minutes; what it opens is read on every request."""
    account = await world.account()
    assert (await account.order()).status_code == 201

    await world.patch(account.id, scopes=[{"entity": ORDER, "actions": ["read"]}])
    assert (await account.order()).status_code == 403
    assert (await account.call("GET", ORDERS)).status_code == 200

    await world.patch(account.id, enabled=False)
    assert (await account.call("GET", ORDERS)).status_code == 401
    # Also where no transaction checks the caller once more.
    assert (await account.call("GET", "/api/v1/me")).status_code == 401
    await world.patch(account.id, enabled=True)
    assert (await account.call("GET", ORDERS)).status_code == 200

    path = f"{ACCOUNTS}/{account.id}"
    revoked = await api_request(world.person(), "DELETE", f"{path}/secrets/{account.secret_id}")
    assert revoked.status_code == 204
    assert (await account.call("GET", ORDERS)).status_code == 401
    assert await world.token(account.id, account.secret) is None
    again = await api_request(world.person(), "DELETE", f"{path}/secrets/{account.secret_id}")
    assert again.status_code == 404


async def test_deleting_ends_the_account(world: AccountWorld) -> None:
    account = await world.account()
    path = f"{ACCOUNTS}/{account.id}"
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    made = await account.call("POST", ORDERS, json=world.order_values(), headers=headers)
    assert made.status_code == 201
    stored = "SELECT count(*) FROM core.idempotency_key WHERE tenant_id = $1 AND user_id = $2"
    whose = (world.tenant_id, uuid.UUID(account.user_id))
    assert await world.admin.fetchval(stored, *whose) == 1
    assert (await api_request(world.person(), "DELETE", path)).status_code == 204
    assert await world.admin.fetchval(stored, *whose) == 0
    row = await world.admin.fetchrow(
        "SELECT scopes, limits, enabled FROM core.service_account WHERE id = $1",
        uuid.UUID(account.id),
    )
    assert (json.loads(row["scopes"]), json.loads(row["limits"]), row["enabled"]) == ([], [], False)
    assert (await account.call("GET", ORDERS)).status_code == 401
    assert (await account.call("GET", "/api/v1/me")).status_code == 401
    assert (await api_request(world.person(), "GET", path)).status_code == 404
    assert (await world.issue(account.id)).status_code == 404
    assert uuid.UUID(account.user_id) not in world.sign_in.identities
    # No secret of a deleted account looks alive, whoever reads the table.
    revoked = await world.admin.fetchval(
        "SELECT revoked_at IS NOT NULL FROM core.service_account_secret WHERE id = $1",
        uuid.UUID(account.secret_id),
    )
    assert revoked is True


async def test_another_tenant_sees_nothing(world: AccountWorld) -> None:
    from erp_core.deps import RequestContext, get_request_context
    from pilot_fixture import app_for

    account = (await world.create()).json()
    stranger = app_for({"tenant_id": uuid.uuid4(), "user_id": world.user_id()}, ("Tenant Admin",))
    assert isinstance(stranger.dependency_overrides[get_request_context](), RequestContext)
    path = f"{ACCOUNTS}/{account['id']}"
    for method, target in (("GET", path), ("DELETE", path), ("POST", f"{path}/secrets")):
        answer = await api_request(stranger, method, target, json={} if method == "POST" else None)
        assert answer.status_code in {401, 403, 404}, answer.text
    assert (await api_request(world.person(), "GET", path)).status_code == 200


# ---------------------------------------------------------------------------
# Audit, logs
# ---------------------------------------------------------------------------
async def test_the_audit_trail_names_the_person_and_no_secret(
    world: AccountWorld, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        account = await world.account(name=f"Audited {uuid.uuid4().hex}")
        await world.patch(account.id, scopes=list(DRAFTING[:1]))
        path = f"{ACCOUNTS}/{account.id}"
        await api_request(world.person(), "DELETE", f"{path}/secrets/{account.secret_id}")
        await world.token(account.id, account.secret)
    rows = await world.admin.fetch(
        "SELECT entity, action, actor, diff::text AS diff FROM audit.change_log"
        " WHERE tenant_id = $1 AND document_id = ANY($2::uuid[]) ORDER BY created_at",
        world.tenant_id,
        [uuid.UUID(account.id), uuid.UUID(account.secret_id)],
    )
    assert {row["actor"] for row in rows} == {world.user_id()}
    by_entity = {
        entity: [row for row in rows if row["entity"] == entity]
        for entity in ("core.service_account", "core.service_account_secret")
    }
    assert len(by_entity["core.service_account"]) == 2
    assert "scopes" in by_entity["core.service_account"][1]["diff"]
    assert len(by_entity["core.service_account_secret"]) == 2
    assert "revoked_at" in by_entity["core.service_account_secret"][1]["diff"]
    written = json.dumps([row["diff"] for row in rows]) + caplog.text
    assert account.secret not in written
    assert hash_secret(account.secret) not in written
    assert account.token not in caplog.text


# ---------------------------------------------------------------------------
# Identities
# ---------------------------------------------------------------------------
async def test_an_account_needs_an_identity_of_its_own(world: AccountWorld) -> None:
    """Else its secret would act under a person's name."""
    values: dict[str, Any] = {
        "name": f"Impostor {uuid.uuid4().hex}",
        "description": None,
        "scopes": [],
        "limits": [],
        "person": world.user_id(),
    }
    connection = TenantConnection(world.admin, world.tenant_id)
    for identity in (world.user_id("Sales User"), uuid.uuid4()):
        with pytest.raises(ValidationError, match="sign-in user"):
            await create_account(connection, world.tenant_id, auth_user_id=identity, **values)


async def test_the_identity_of_an_account_never_becomes_a_member(world: AccountWorld) -> None:
    from erp_core.data import insert
    from erp_core.tables import USER

    account = (await world.create()).json()
    with pytest.raises(ValidationError, match="service account"):
        await insert(
            world.admin,
            USER,
            {"id": uuid.UUID(account["user_id"]), "active_tenant_id": world.tenant_id},
        )


async def test_the_identity_gets_no_claims_as_a_person(world: AccountWorld) -> None:
    from account_world import INTERNAL_SECRET
    from erp_api.internal import create_internal_app

    account = (await world.create()).json()
    answer = await api_request(
        create_internal_app(),
        "GET",
        f"/internal/v1/token-claims/{account['user_id']}",
        headers={"Authorization": f"Bearer {INTERNAL_SECRET}"},
    )
    assert answer.status_code == 404


async def test_the_claims_endpoint_needs_the_internal_secret(world: AccountWorld) -> None:
    from erp_api.internal import create_internal_app

    account = await world.account()
    answer = await api_request(
        create_internal_app(),
        "POST",
        "/internal/v1/service-account-claims",
        json={"account_id": account.id, "secret_hash": hash_secret(account.secret)},
    )
    assert answer.status_code == 401
    public = await account.call("POST", "/internal/v1/service-account-claims", json={})
    assert public.status_code == 404


async def test_signing_in_notes_when(world: AccountWorld) -> None:
    account = await world.account()
    answer = await api_request(world.person(), "GET", f"{ACCOUNTS}/{account.id}")
    assert answer.json()["secrets"][0]["last_used_at"] is not None
