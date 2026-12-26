"""Creating service accounts, their secrets and sign-in (issue #412, ADR 0014)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from account_world import (
    ACCOUNTS,
    CUSTOMER,
    DRAFTING,
    ORDER,
    AccountWorld,
    account_world,
)
from erp_core.data import TenantConnection
from erp_core.errors import ValidationError
from erp_core.kernel.account_admin import create_account, hash_secret
from pilot_fixture import api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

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
        assert listed["not_in_effect"][ORDER] == ["read", "create"]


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


async def test_names_are_unique_until_an_account_is_deleted(world: AccountWorld) -> None:
    first = await world.create(name="  Web shop  ")
    assert first.json()["name"] == "Web shop"
    before = set(world.sign_in.identities)
    assert (await world.create(name="Web shop")).status_code == 409
    assert world.sign_in.identities == before  # no identity is left behind
    assert (await world.create(name=" ")).status_code == 400
    path = f"{ACCOUNTS}/{first.json()['id']}"
    assert (await api_request(world.person(), "DELETE", path)).status_code == 204
    assert (await world.create(name="Web shop")).status_code == 201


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
    assert (await api_request(world.person(), "DELETE", path)).status_code == 204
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
