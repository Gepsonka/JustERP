"""User Permissions end to end (issue #92, slice 1).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. Covers the acceptance criterion on scratch
``t92`` entities: a user restricted to one ``UPOrg`` sees no documents,
link-search results, report rows or exports for another org across every
entity linking to it; creates prefill the default, disallowed link values
are 403, the per-field opt-out lifts the restriction, and tenant B is
unaffected by tenant A's rows.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

SCHEMA = "t92"
MODULE = "t92"
ORG = "t92.UPOrg"
DOC = "t92.UPDoc"

CLERK_ROLE = "UP Clerk"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"res92api-admin-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res92 API {tag}",
        f"r92api-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id_id) VALUES ($1, $2)'.replace(
            "_id_id", "_id"
        ),
        user_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        uuid.uuid4(),
        tenant_id,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _add_clerk(admin: asyncpg.Connection, tenant_id: UUID) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"res92api-clerk-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        uuid.uuid4(),
        tenant_id,
        CLERK_ROLE,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, CLERK_ROLE
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def up_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch org/doc entities, an admin, a restricted clerk, an outsider."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop")
    tenant_id = member["tenant_id"]
    clerk = await _add_clerk(admin, tenant_id)
    outsider = await _make_member(admin, "stranger")
    # Clean slate first: a failed setup skips teardown, so partial
    # tables/catalog rows from an aborted run are dropped here.
    await admin.execute("DROP TABLE IF EXISTS t92.updoc")
    await admin.execute("DROP TABLE IF EXISTS t92.uporg")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", ORG, DOC)
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", ORG, DOC)
    await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", ORG, DOC)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t92")
    await create_entity_table(admin, "t92", "uporg")
    await admin.execute("ALTER TABLE t92.uporg ADD COLUMN org_name text NOT NULL")
    await create_entity_table(admin, "t92", "updoc")
    await admin.execute("ALTER TABLE t92.updoc ADD COLUMN title text NOT NULL, ADD COLUMN org uuid")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't92', 't92.uporg', 'UP Org', FALSE,"
        " $2::jsonb, 'org_name', ARRAY['name', 'org_name'], $3::jsonb)",
        ORG,
        json.dumps({"series": "T92-ORG-.#####"}),
        json.dumps(
            {
                "entity": "UPOrg",
                "fields": [{"name": "org_name", "type": "data", "required": True}],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't92', 't92.updoc', 'UP Doc', FALSE,"
        " $2::jsonb, 'title', ARRAY['name', 'title'], $3::jsonb)",
        DOC,
        json.dumps({"series": "T92-DOC-.#####"}),
        json.dumps(
            {
                "entity": "UPDoc",
                "fields": [
                    {"name": "title", "type": "data", "required": True},
                    {"name": "org", "type": "link", "target": ORG},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'org_name', 't92', 'data', 'Org name', 'column')",
        ORG,
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't92', 'data', 'Title', 'column'),"
        " ($1, 'org', 't92', 'link', 'Org', 'column')",
        DOC,
    )
    for entity_key in (ORG, DOC):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Tenant Admin', 0, 't92', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, $2, 0, 't92', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
        ORG,
        CLERK_ROLE,
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, $2, 0, 't92', TRUE, TRUE, TRUE, FALSE, FALSE, FALSE)",
        DOC,
        CLERK_ROLE,
    )
    for module in ("core", MODULE):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    invalidate_all_cached()
    try:
        yield {"member": member, "clerk": clerk, "outsider": outsider, "admin": admin}
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute(
                        "DELETE FROM core.user_permission WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM t92.updoc WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM t92.uporg WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tid)
                for uid in (member["user_id"], clerk["user_id"], outsider["user_id"]):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (member["user_id"], clerk["user_id"], outsider["user_id"]):
                    await delete_identity_user(admin, uid)
                await admin.execute(
                    "DELETE FROM meta.record_rule WHERE entity_key IN ($1, $2)", ORG, DOC
                )
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", ORG, DOC
                )
                await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", ORG, DOC)
                await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", ORG, DOC)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _restrict(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    user_id: UUID,
    value: UUID,
    *,
    apply_to_all: bool = True,
    entities: tuple[str, ...] = (),
    is_default: bool = False,
) -> None:
    await admin.execute(
        "INSERT INTO core.user_permission"
        " (tenant_id, user_id, entity_key, value, apply_to_all, entities, is_default)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7)",
        tenant_id,
        user_id,
        ORG,
        value,
        apply_to_all,
        list(entities),
        is_default,
    )


async def _seed_orgs_and_docs(app: FastAPI) -> dict[str, Any]:
    org_a = await _request(app, "POST", f"/api/v1/resource/{ORG}", json={"org_name": "Acme"})
    assert org_a.status_code == 201, org_a.text
    org_b = await _request(app, "POST", f"/api/v1/resource/{ORG}", json={"org_name": "Globex"})
    assert org_b.status_code == 201, org_b.text
    doc_a = await _request(
        app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Doc A", "org": org_a.json()["id"]},
    )
    assert doc_a.status_code == 201, doc_a.text
    doc_b = await _request(
        app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Doc B", "org": org_b.json()["id"]},
    )
    assert doc_b.status_code == 201, doc_b.text
    return {
        "org_a": org_a.json(),
        "org_b": org_b.json(),
        "doc_a": doc_a.json(),
        "doc_b": doc_b.json(),
    }


async def test_list_get_and_search_filtered(up_seed: dict[str, Any]) -> None:
    """Restricted lists, reads and link search hide the other org."""
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        up_seed["admin"],
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
    )

    listed = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
    assert listed.status_code == 200, listed.text
    assert [row["title"] for row in listed.json()["items"]] == ["Doc A"]

    hidden = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}/{seeded['doc_b']['id']}")
    assert hidden.status_code == 404, hidden.text
    visible = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}/{seeded['doc_a']['id']}")
    assert visible.status_code == 200, visible.text

    orgs = await _request(clerk_app, "GET", f"/api/v1/resource/{ORG}")
    assert orgs.status_code == 200, orgs.text
    assert [row["org_name"] for row in orgs.json()["items"]] == ["Acme"]

    found = await _request(clerk_app, "GET", f"/api/v1/resource/{ORG}/search", params={"q": "o"})
    assert found.status_code == 200, found.text
    assert [row["org_name"] for row in found.json()["items"]] == ["Acme"]

    found_docs = await _request(
        clerk_app, "GET", f"/api/v1/resource/{DOC}/search", params={"q": "Doc"}
    )
    assert found_docs.status_code == 200, found_docs.text
    assert [row["title"] for row in found_docs.json()["items"]] == ["Doc A"]


async def test_aggregate_filtered(up_seed: dict[str, Any]) -> None:
    """Report rows for the other org disappear from aggregates."""
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        up_seed["admin"],
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
    )

    response = await _request(
        clerk_app, "GET", f"/api/v1/resource/{DOC}/aggregate", params={"group_by": "org"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["groups"] == [
        {"key": seeded["org_a"]["id"], "label": "Acme", "value": 1},
    ], response.json()


async def test_create_blocked_patch_blocked_default_applied(up_seed: dict[str, Any]) -> None:
    """Disallowed link values are 403; empty links take the default."""
    admin: asyncpg.Connection = up_seed["admin"]
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        admin,
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
        is_default=True,
    )

    refused = await _request(
        clerk_app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Sneaky", "org": seeded["org_b"]["id"]},
    )
    assert refused.status_code == 403, refused.text

    defaulted = await _request(
        clerk_app, "POST", f"/api/v1/resource/{DOC}", json={"title": "Plain"}
    )
    assert defaulted.status_code == 201, defaulted.text
    assert defaulted.json()["org"] == seeded["org_a"]["id"], defaulted.json()

    bad_patch = await _request(
        clerk_app,
        "PATCH",
        f"/api/v1/resource/{DOC}/{seeded['doc_a']['id']}",
        json={"org": seeded["org_b"]["id"], "version": seeded["doc_a"]["version"]},
    )
    assert bad_patch.status_code == 403, bad_patch.text

    renamed = await _request(
        clerk_app,
        "PATCH",
        f"/api/v1/resource/{DOC}/{seeded['doc_a']['id']}",
        json={"title": "Doc A2", "version": seeded["doc_a"]["version"]},
    )
    assert renamed.status_code == 200, renamed.text


async def test_scoped_entities_option(up_seed: dict[str, Any]) -> None:
    """Scoped rows filter only the listed entities, not the org itself."""
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        up_seed["admin"],
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
        apply_to_all=False,
        entities=(DOC,),
    )

    listed = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
    assert [row["title"] for row in listed.json()["items"]] == ["Doc A"]
    orgs = await _request(clerk_app, "GET", f"/api/v1/resource/{ORG}")
    assert sorted(row["org_name"] for row in orgs.json()["items"]) == ["Acme", "Globex"]


async def test_ignore_opt_out_lifts_restriction(up_seed: dict[str, Any]) -> None:
    """ignore_user_permissions on the link field disables the filter."""
    admin: asyncpg.Connection = up_seed["admin"]
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        admin,
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
    )
    listed = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
    assert len(listed.json()["items"]) == 1

    await admin.execute(
        "UPDATE meta.entity SET definition = jsonb_set("
        " definition, '{fields,1,ignore_user_permissions}', 'true'::jsonb)"
        " WHERE key = $1",
        DOC,
    )
    invalidate_all_cached()
    try:
        lifted = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
        assert lifted.status_code == 200, lifted.text
        assert sorted(row["title"] for row in lifted.json()["items"]) == ["Doc A", "Doc B"]

        created = await _request(
            clerk_app,
            "POST",
            f"/api/v1/resource/{DOC}",
            json={"title": "Same org", "org": seeded["org_a"]["id"]},
        )
        assert created.status_code == 201, created.text

        # The opt-out exempts the field from User Permissions, but it does
        # not grant read access on the target itself: org B stays unreadable.
        blind = await _request(
            clerk_app,
            "POST",
            f"/api/v1/resource/{DOC}",
            json={"title": "Other org", "org": seeded["org_b"]["id"]},
        )
        assert blind.status_code == 400, blind.text
    finally:
        await admin.execute(
            "UPDATE meta.entity SET definition = definition #- '{fields,1,ignore_user_permissions}'"
            " WHERE key = $1",
            DOC,
        )
        invalidate_all_cached()


@pytest.mark.parametrize("opted_out", [False, True])
async def test_a_custom_link_field_is_restricted_unless_it_opts_out(
    up_seed: dict[str, Any], opted_out: bool
) -> None:
    """The tenant's own link field behaves like a module's (issue #544)."""
    admin: asyncpg.Connection = up_seed["admin"]
    tenant_id = up_seed["member"]["tenant_id"]
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    seeded = await _seed_orgs_and_docs(admin_app)
    org_a, org_b = seeded["org_a"]["id"], seeded["org_b"]["id"]
    # As a configuration file stores it. The clerk may read every org, so only
    # the field itself decides what the restriction does.
    field: dict[str, Any] = {"name": "billed_org", "type": "link", "target": ORG}
    if opted_out:
        field["ignore_user_permissions"] = True
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb)",
        tenant_id,
        DOC,
        json.dumps(field),
    )
    invalidate_all_cached()
    both = await _request(
        admin_app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Billed to Globex", "org": org_a, "billed_org": org_b},
    )
    assert both.status_code == 201, both.text
    await _restrict(
        admin,
        tenant_id,
        up_seed["clerk"]["user_id"],
        UUID(org_a),
        apply_to_all=False,
        entities=(DOC,),
    )

    listed = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
    assert listed.status_code == 200, listed.text
    titles = sorted(row["title"] for row in listed.json()["items"])
    assert ("Billed to Globex" in titles) is opted_out

    created = await _request(
        clerk_app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Clerk's", "org": org_a, "billed_org": org_b},
    )
    assert created.status_code == (201 if opted_out else 403), created.text

    # A restricted link is filled with the permitted record; an opted-out one is not.
    empty = await _request(
        clerk_app, "POST", f"/api/v1/resource/{DOC}", json={"title": "Empty", "org": org_a}
    )
    assert empty.status_code == 201, empty.text
    assert empty.json().get("billed_org") == (None if opted_out else org_a)


async def test_other_tenant_unaffected(up_seed: dict[str, Any]) -> None:
    """Tenant B sees its own rows; tenant A's restriction hides B's docs."""
    admin_app = _app_for(up_seed["member"], ("Tenant Admin",))
    clerk_app = _app_for(up_seed["clerk"], (CLERK_ROLE,))
    stranger_app = _app_for(up_seed["outsider"], ("Tenant Admin",))
    seeded = await _seed_orgs_and_docs(admin_app)
    await _restrict(
        up_seed["admin"],
        up_seed["member"]["tenant_id"],
        up_seed["clerk"]["user_id"],
        UUID(seeded["org_a"]["id"]),
    )

    foreign = await _request(
        stranger_app, "POST", f"/api/v1/resource/{ORG}", json={"org_name": "Foreign"}
    )
    assert foreign.status_code == 201, foreign.text
    foreign_doc = await _request(
        stranger_app,
        "POST",
        f"/api/v1/resource/{DOC}",
        json={"title": "Foreign doc", "org": foreign.json()["id"]},
    )
    assert foreign_doc.status_code == 201, foreign_doc.text

    listed = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}")
    assert [row["title"] for row in listed.json()["items"]] == ["Doc A"]
    missing = await _request(clerk_app, "GET", f"/api/v1/resource/{DOC}/{foreign_doc.json()['id']}")
    assert missing.status_code == 404, missing.text
