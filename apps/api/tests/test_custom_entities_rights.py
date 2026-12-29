"""Who may change what about an entity made in the app, and what others learn of it (#564)."""

from __future__ import annotations

import asyncio
import io
import os
import zipfile
from collections.abc import AsyncIterator
from importlib import import_module
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from account_world import AccountWorld, account_world
from erp_core.db import close_pool
from erp_core.deps import RequestContext
from erp_core.storage import S3Settings
from isolation_kit import Company, app_as, drop_companies, make_company
from made_entities import DEFINITIONS, TRIP, VEHICLE, apply, changed, make_vehicles, with_field
from pilot_fixture import api_request

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
KEY = "custom.Vehicle"
PATH = f"{DEFINITIONS}/{KEY}"
VEHICLES = f"/api/v1/resource/{KEY}"
ACCOUNTS = "/api/v1/access/service-accounts"
READ = [{"role": "Director", "rights": ["read", "write", "create"]}]


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()
        await close_pool()


@pytest_asyncio.fixture
async def company(admin: asyncpg.Connection) -> AsyncIterator[Company]:
    made = await make_company(admin, "rights", ["crm", "compliance"])
    try:
        yield made
    finally:
        await drop_companies(admin, [made])


def _clerk(company: Company) -> Company:
    context = RequestContext(
        user_id=str(company.user_id),
        tenant_id=str(company.tenant_id),
        roles=("Director",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    return company.acting(app_as(context))


async def _problems(person: Company, definition: dict[str, Any]) -> list[str]:
    """What the check says to a person about a change of the vehicle."""
    version = (await person.ok("GET", PATH))["version"]
    body = {"definition": definition, "permissions": READ, "version": version}
    await person.ok("PUT", PATH, json=body)
    checked = await person.ok("POST", f"{PATH}/check")
    return [".".join(map(str, item["path"][1:])) for item in checked["problems"]]


# ---------------------------------------------------------------------------
# What decides who sees what
# ---------------------------------------------------------------------------
async def test_only_administrators_change_what_decides_who_sees_what(company: Company) -> None:
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    await apply(company, TRIP)
    await apply(company, VEHICLE, READ)
    clerk = _clerk(company)
    names = [field["name"] for field in VEHICLE["fields"]]
    secret, link = f"fields.{names.index('secret')}", f"fields.{names.index('company')}"
    widening = {
        "people_only": changed(VEHICLE, people_only=True),
        f"{link}.ignore_user_permissions": with_field(
            VEHICLE, name="company", ignore_user_permissions=True
        ),
        f"{secret}.permlevel": with_field(VEHICLE, name="secret", permlevel=0),
        "naming": changed(VEHICLE, naming={"series": "VEH-{secret}-.####"}),
    }
    for path, definition in widening.items():
        assert await _problems(clerk, definition) == [path]
        assert await _problems(company, definition) == []
    # Anything else is the builder's own business, a visible field in the number too.
    assert await _problems(clerk, changed(VEHICLE, label="Car")) == []
    assert await _problems(clerk, changed(VEHICLE, naming={"series": "V-{kind}-.####"})) == []


def _without(definition: dict[str, Any], name: str) -> dict[str, Any]:
    kept = [field for field in definition["fields"] if field["name"] != name]
    return changed(definition, fields=kept)


@pytest.mark.parametrize(
    ("option", "limited", "wider"),
    [("permlevel", 1, 0), ("ignore_user_permissions", False, True)],
)
async def test_removing_a_field_and_adding_it_again_lifts_no_limit(
    company: Company, option: str, limited: Any, wider: Any
) -> None:
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    await apply(company, TRIP)
    boss = {"name": "boss", "type": "link", "label": "Boss", "target": "crm.Customer"}
    first = with_field(VEHICLE, **boss, **{option: limited})
    await apply(company, first, READ)
    clerk, gone = _clerk(company), _without(first, "boss")
    assert await _problems(clerk, gone) == (["fields"] if limited else [])
    # An administrator may, and a later version without the field does not make it a new one.
    await apply(company, gone, READ)
    await apply(company, changed(gone, label="Car"), READ)

    index = len(gone["fields"])
    again = with_field(gone, **boss, **{option: wider})
    assert await _problems(clerk, again) == [f"fields.{index}.{option}"]
    assert await _problems(company, again) == []
    assert await _problems(clerk, with_field(gone, **boss, **{option: limited})) == []


async def test_a_level_of_zero_is_no_change(company: Company) -> None:
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    await apply(company, TRIP)
    await apply(company, VEHICLE, READ)
    clerk = _clerk(company)
    assert await _problems(clerk, with_field(VEHICLE, name="title", permlevel=0)) == []
    assert (await clerk.ok("POST", f"{PATH}/check"))["changes"] == []


async def test_an_entity_for_people_is_closed_to_accounts() -> None:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as world:
            await _accounts_make_entities(world)


async def _accounts_make_entities(world: AccountWorld) -> None:
    types = await api_request(world.person(), "GET", f"{ACCOUNTS}/record-types")
    offered = {item["entity"]: item for item in types.json()["items"]}
    assert offered["custom.entities"]["actions"] == ["read", "write"]
    assert offered["custom.entities"]["label"] == "Making entities"

    name = f"Robot{uuid4().hex[:6]}"
    definition = {
        "entity": name,
        "label": "Robot",
        "fields": [{"name": "title", "type": "data", "label": "Title"}],
    }
    key, path = f"custom.{name}", f"{DEFINITIONS}/custom.{name}"
    body = {"definition": definition, "permissions": []}
    stranger = await world.account()
    assert (await stranger.call("POST", DEFINITIONS, json=body)).status_code == 403
    builder = await world.account([{"entity": "custom.entities", "actions": ["read", "write"]}])
    draft = await builder.call("POST", DEFINITIONS, json=body)
    assert draft.status_code == 201, draft.text
    assert draft.json()["modified_by"] == builder.user_id
    done = await builder.call("POST", f"{path}/apply", json={"version": 1})
    assert done.status_code == 200, done.text
    history = await builder.call("GET", f"{path}/versions")
    assert [item["applied_by"] for item in history.json()["items"]] == [builder.user_id]

    # What decides who sees the records is for people who administer the company.
    closed = {**body, "definition": {**definition, "people_only": True}}
    saved = await builder.call("PUT", path, json={**closed, "version": done.json()["version"]})
    refused = await builder.call("POST", f"{path}/apply", json={"version": saved.json()["version"]})
    assert refused.status_code == 400
    assert "only an administrator" in refused.text

    reader = await world.account([{"entity": key, "actions": ["read"]}])
    assert (await reader.call("GET", f"/api/v1/resource/{key}")).status_code == 200
    applied = await api_request(
        world.person(), "POST", f"{path}/apply", json={"version": saved.json()["version"]}
    )
    assert applied.status_code == 200, applied.text
    assert (await reader.call("GET", f"/api/v1/resource/{key}")).status_code == 403


async def test_a_wrong_sort_does_not_name_hidden_fields(company: Company) -> None:
    await apply(company, TRIP)
    await apply(company, with_field(VEHICLE, name="secret", in_list_view=True), READ)
    clerk = _clerk(company)
    for person, names_it in ((company, True), (clerk, False)):
        for order_by in ("nothing", "replaces.remarks"):
            answer = await person.send("GET", VEHICLES, params={"order_by": order_by})
            assert answer.status_code == 400
            assert ("secret" in answer.text) is names_it, answer.text
            assert "price" in answer.text


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------
async def test_a_company_has_limits(company: Company, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CUSTOM_ENTITY_MAX_COUNT", "2")
    monkeypatch.setenv("CUSTOM_ENTITY_MAX_CHOICES", "3")
    monkeypatch.setenv("CUSTOM_ENTITY_MAX_CHARACTERS", "3000")
    await make_vehicles(company)
    other = {"definition": changed(TRIP, entity="Third"), "permissions": []}
    refused = await company.send("POST", DEFINITIONS, json=other)
    assert refused.status_code == 400
    assert refused.json()["detail"] == "A company can make at most 2 entities."
    choices = with_field(VEHICLE, name="kind", options={"choices": ["Car", "Van", "a", "b"]})
    kind = [field["name"] for field in VEHICLE["fields"]].index("kind")
    assert await _problems(company, choices) == [f"fields.{kind}.options.choices"]
    version = (await company.ok("GET", PATH))["version"]
    large = {**other, "definition": changed(VEHICLE, description="x" * 3000), "version": version}
    refused = await company.send("PUT", PATH, json=large)
    assert refused.status_code == 400
    assert "too large" in refused.text


async def test_the_last_place_is_given_once(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CUSTOM_ENTITY_MAX_COUNT", "2")
    bodies = [
        {"definition": changed(TRIP, entity=f"Trip{number}"), "permissions": []}
        for number in range(6)
    ]
    answers = await asyncio.gather(
        *(company.send("POST", DEFINITIONS, json=body) for body in bodies)
    )
    assert sorted(answer.status_code for answer in answers) == [201, 201, 400, 400, 400, 400]


async def test_the_list_has_no_contents(company: Company) -> None:
    await make_vehicles(company)
    items = (await company.ok("GET", DEFINITIONS))["items"]
    assert {item["key"]: item["label"] for item in items} == {
        "custom.Trip": "Trip",
        KEY: "Vehicle",
    }
    assert not any("definition" in item for item in items)
    versions = (await company.ok("GET", f"{PATH}/versions"))["items"]
    assert [list(item) for item in versions] == [["version", "applied_at", "applied_by"]]
    one = await company.ok("GET", f"{PATH}/versions/1")
    assert one["definition"]["entity"] == "Vehicle"
    assert (await company.send("GET", f"{PATH}/versions/2")).status_code == 404


# ---------------------------------------------------------------------------
# Personal data
# ---------------------------------------------------------------------------
async def test_exports_and_anonymization_name_what_they_leave_out(company: Company) -> None:
    await make_vehicles(company)
    customer = await company.create("crm.Customer", {"customer_name": "Ann"})
    left_out = ["custom.Trip", KEY]
    api = "/api/v1/m/compliance"
    subject = {"kind": "subject", "entity": "crm.Customer", "document_id": customer["id"]}
    preview = await company.ok("POST", f"{api}/anonymizations/preview", json=subject)
    assert preview["entities_left_out"] == left_out
    job = await company.ok("POST", f"{api}/exports", json=subject)
    done = await company.ok("POST", f"{api}/exports/{job['id']}/run")
    assert done["manifest"]["entities_left_out"] == left_out
    result = await company.ok(
        "POST",
        f"{api}/anonymizations/execute",
        json={"run_id": preview["id"], "confirmation": preview["confirmation"], "scope": subject},
    )
    assert result["result"]["entities_left_out"] == left_out


async def test_a_full_export_names_what_it_leaves_out(company: Company) -> None:
    await make_vehicles(company)
    files: dict[str, bytes] = {}

    class Storage:
        def put_object(self, Bucket: str, Key: str, Body: Any, ContentType: str = "") -> None:
            files[Key] = Body.read()

    settings = S3Settings("http://unused", "key", "secret", "files")
    store = import_module("erp_compliance.api").compliance_store
    company.app.dependency_overrides[store] = lambda: (Storage(), settings)
    api = "/api/v1/m/compliance/exports"
    job = await company.ok("POST", api, json={"kind": "full"})
    manifest = (await company.ok("POST", f"{api}/{job['id']}/run"))["manifest"]
    assert manifest["entities_left_out"] == ["custom.Trip", KEY]
    assert KEY in {entry["table"] for entry in manifest["excluded"]}
    with zipfile.ZipFile(io.BytesIO(files[manifest["file"]])) as archive:
        assert KEY in archive.read("README.txt").decode()


async def test_forms_learn_which_fields_and_columns_a_person_may_fill_in(company: Company) -> None:
    """What the metadata and a record's rights say of a shipped entity (#538) holds here too."""
    bonus = {"name": "bonus", "type": "int", "label": "Bonus", "permlevel": 1}
    await apply(company, {**TRIP, "fields": [*TRIP["fields"], bonus]})
    await apply(company, VEHICLE, READ)
    vehicle = await company.ok("POST", VEHICLES, json={"title": "Van", "kind": "Van"})
    clerk = _clerk(company)

    async def told() -> tuple[set[str], list[str], list[str]]:
        """The fields and columns there are, and what is read-only on a new and on this one."""
        meta = await clerk.ok("GET", f"/api/v1/meta/{KEY}")
        rights = await clerk.ok("GET", f"{VEHICLES}/{vehicle['id']}/rights")
        assert rights["write"] is True
        shown = {field["name"] for field in meta["fields"]}
        for field in meta["fields"]:
            if field["type"] == "table":
                shown |= {f"{field['name']}.{one['name']}" for one in field["options"]["fields"]}
        return shown, meta["caller_read_only_fields"], rights["read_only_fields"]

    shown, on_new, on_this = await told()
    assert "trips.km" in shown
    assert not {"secret", "trips.bonus"} & shown
    assert (on_new, on_this) == ([], [])

    # The rows have no rights of their own: the level counts for both.
    await apply(company, VEHICLE, [*READ, {"role": "Director", "rights": ["read"], "permlevel": 1}])
    shown, on_new, on_this = await told()
    assert {"secret", "trips.bonus"} <= shown
    assert on_new == on_this == ["secret", "trips.bonus"]
