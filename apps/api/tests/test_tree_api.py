"""Tree API tests (issue #263, ``ARCHITECTURE.md`` §7, §12).

The scratch ``t99.Node`` (title plus a self-link parent, never a business
entity) exercises every list-like endpoint against the branch database
with per-test tenants: list, search, aggregate and export honor
``descendant_of``/``ancestor_of`` (by id and by name, with
``include_self``), the ``children``/``ancestors`` endpoints are
permission-checked like reads, and tenant isolation, grants and record
rules shape tree reads exactly like any other filter. Everything seeded
is deleted afterwards.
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
from fastapi import FastAPI
from scratch import delete_node_rows, disable_modules, drop_node, enable_modules, ensure_node

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

NODE = "t99.Node"


async def _make_member(
    admin: asyncpg.Connection, tag: str, role: str = "Tenant Admin"
) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"tree263-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Tree {tag}",
        f"tree263-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        role_id,
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"tree263-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        role_id,
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _seed_tree(admin: asyncpg.Connection, tenant_id: UUID, prefix: str) -> dict[str, UUID]:
    """Root with two children and one grandchild (names are queryable)."""
    ids = {key: uuid.uuid4() for key in ("root", "alpha", "beta", "gamma")}
    await admin.execute(
        "INSERT INTO t99.node (id, tenant_id, name, title, parent) VALUES "
        "($1, $5, $6, 'root', NULL),"
        "($2, $5, $7, 'alpha', $1),"
        "($3, $5, $8, 'beta', $1),"
        "($4, $5, $9, 'gamma', $2)",
        ids["root"],
        ids["alpha"],
        ids["beta"],
        ids["gamma"],
        tenant_id,
        f"{prefix}-ROOT",
        f"{prefix}-A",
        f"{prefix}-B",
        f"{prefix}-G",
    )
    return ids


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_node(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    viewer = await _add_user(admin, tenant_a["tenant_id"], "viewer", "Node Viewer")
    stranger = await _add_user(admin, tenant_a["tenant_id"], "nobody", "Nobody")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    tree_a = await _seed_tree(admin, tenant_a["tenant_id"], "N")
    tree_b = await _seed_tree(admin, tenant_b["tenant_id"], "M")
    try:
        yield {
            "tenant_a": tenant_a,
            "tenant_b": tenant_b,
            "viewer": viewer,
            "stranger": stranger,
            "tree_a": tree_a,
            "tree_b": tree_b,
        }
    finally:
        try:
            await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", NODE)
            for extra in (viewer, stranger):
                await admin.execute(
                    "DELETE FROM core.user_role WHERE user_id = $1", extra["user_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', extra["user_id"])
                await admin.execute("DELETE FROM auth.users WHERE id = $1", extra["user_id"])
            for tenant in (tenant_a, tenant_b):
                await delete_node_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await disable_modules(admin, tenant["tenant_id"])
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
        finally:
            await drop_node(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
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


def _titles(items: list[dict[str, Any]]) -> set[str]:
    return {str(item["title"]) for item in items}


# ---------------------------------------------------------------------------
# Filters on the list endpoint
# ---------------------------------------------------------------------------


async def test_list_descendant_of_and_ancestor_of(seed: dict[str, Any]) -> None:
    """Tree operators filter lists by id or by name, with include_self."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]

    by_id = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree["root"])}
            )
        },
    )
    assert by_id.status_code == 200, by_id.text
    assert _titles(by_id.json()["items"]) == {"alpha", "beta", "gamma"}

    by_name = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={"filters": json.dumps({"field": "parent", "op": "descendant_of", "value": "N-A"})},
    )
    assert by_name.status_code == 200, by_name.text
    assert _titles(by_name.json()["items"]) == {"gamma"}

    ancestors = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {"field": "parent", "op": "ancestor_of", "value": str(tree["gamma"])}
            )
        },
    )
    assert ancestors.status_code == 200, ancestors.text
    assert _titles(ancestors.json()["items"]) == {"root", "alpha"}

    include_self = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {
                    "field": "parent",
                    "op": "ancestor_of",
                    "value": str(tree["gamma"]),
                    "include_self": True,
                }
            )
        },
    )
    assert include_self.status_code == 200, include_self.text
    assert _titles(include_self.json()["items"]) == {"root", "alpha", "gamma"}

    combined = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {
                    "and": [
                        {
                            "field": "parent",
                            "op": "descendant_of",
                            "value": str(tree["root"]),
                        },
                        {"field": "title", "op": "=", "value": "beta"},
                    ]
                }
            )
        },
    )
    assert combined.status_code == 200, combined.text
    assert _titles(combined.json()["items"]) == {"beta"}


async def test_unknown_anchor_is_empty_never_an_error(seed: dict[str, Any]) -> None:
    """Unknown ids and names give an empty result (no existence leak)."""
    app = _app_for(seed["tenant_a"])
    foreign_root = seed["tree_b"]["root"]

    for value in (str(uuid.uuid4()), "N-NOPE", str(foreign_root), "M-ROOT"):
        response = await _request(
            app,
            "GET",
            f"/api/v1/resource/{NODE}",
            params={
                "filters": json.dumps({"field": "parent", "op": "descendant_of", "value": value})
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []


async def test_tree_filter_shape_errors(seed: dict[str, Any]) -> None:
    """Bad tree filters are 400s naming the clause."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]
    cases = [
        # Not the parent link field.
        {"field": "title", "op": "descendant_of", "value": str(tree["root"])},
        # Dotted tree operators are unsupported.
        {"field": "parent.title", "op": "descendant_of", "value": str(tree["root"])},
        # include_self is a strict boolean.
        {
            "field": "parent",
            "op": "descendant_of",
            "value": str(tree["root"]),
            "include_self": "yes",
        },
        # Values are ids or names, never numbers.
        {"field": "parent", "op": "descendant_of", "value": 42},
        # ancestor_of on the id field is not the tree path.
        {"field": "id", "op": "ancestor_of", "value": str(tree["root"])},
    ]
    for leaf in cases:
        response = await _request(
            app, "GET", f"/api/v1/resource/{NODE}", params={"filters": json.dumps(leaf)}
        )
        assert response.status_code == 400, (leaf, response.text)

    company = await _request(
        app,
        "GET",
        "/api/v1/resource/core.Company",
        params={
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree["root"])}
            )
        },
    )
    assert company.status_code == 400, company.text


# ---------------------------------------------------------------------------
# Search, aggregate, export
# ---------------------------------------------------------------------------


async def test_search_accepts_tree_filters(seed: dict[str, Any]) -> None:
    """The search endpoint narrows candidates with the same DSL."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]
    response = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}/search",
        params={
            "q": "N-",
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree["alpha"])}
            ),
        },
    )
    assert response.status_code == 200, response.text
    assert [item["name"] for item in response.json()["items"]] == ["N-G"]


async def test_aggregate_accepts_tree_filters(seed: dict[str, Any]) -> None:
    """Aggregate groups the visible subtree, not the whole table."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]
    response = await _request(
        app,
        "GET",
        f"/api/v1/resource/{NODE}/aggregate",
        params={
            "group_by": "parent",
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree["root"])}
            ),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert {group["key"]: group["value"] for group in body["groups"]} == {
        str(tree["root"]): 2,
        str(tree["alpha"]): 1,
    }


async def test_export_accepts_tree_filters(seed: dict[str, Any]) -> None:
    """The export job pages through the same filtered list path."""
    from erp_api.module_routers import clear_module_enabled_cache

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'import_export', 'enabled')",
            seed["tenant_a"]["tenant_id"],
        )
        clear_module_enabled_cache()
        app = _app_for(seed["tenant_a"])
        tree = seed["tree_a"]
        started = await _request(
            app,
            "POST",
            f"/api/v1/import_export/export/{NODE}",
            json={
                "format": "csv",
                "columns": ["name", "title"],
                "filters": json.dumps(
                    {"field": "parent", "op": "descendant_of", "value": str(tree["alpha"])}
                ),
            },
        )
        assert started.status_code == 201, started.text
        job_id = started.json()["job_id"]
        download = await _request(
            app, "GET", f"/api/v1/import_export/export/{NODE}/{job_id}/download"
        )
        assert download.status_code == 200, download.text
        assert "N-G" in download.text
        assert "N-B" not in download.text
    finally:
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'import_export'",
            seed["tenant_a"]["tenant_id"],
        )
        await admin.execute(
            "DELETE FROM import_export.transfer_job WHERE tenant_id = $1",
            seed["tenant_a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


# ---------------------------------------------------------------------------
# Children and ancestors endpoints
# ---------------------------------------------------------------------------


async def test_children_endpoint(seed: dict[str, Any]) -> None:
    """Direct children list with list semantics (limit, cursor, 404s)."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]

    page = await _request(app, "GET", f"/api/v1/resource/{NODE}/{tree['root']}/children")
    assert page.status_code == 200, page.text
    assert _titles(page.json()["items"]) == {"alpha", "beta"}

    leaf = await _request(app, "GET", f"/api/v1/resource/{NODE}/{tree['gamma']}/children")
    assert leaf.status_code == 200, leaf.text
    assert leaf.json()["items"] == []

    limited = await _request(
        app, "GET", f"/api/v1/resource/{NODE}/{tree['root']}/children", params={"limit": 1}
    )
    assert limited.status_code == 200, limited.text
    assert len(limited.json()["items"]) == 1
    assert limited.json()["next_cursor"] is not None

    missing = await _request(app, "GET", f"/api/v1/resource/{NODE}/{uuid.uuid4()}/children")
    assert missing.status_code == 404, missing.text

    foreign = await _request(
        app, "GET", f"/api/v1/resource/{NODE}/{seed['tree_b']['root']}/children"
    )
    assert foreign.status_code == 404, foreign.text

    not_a_tree = await _request(
        app, "GET", f"/api/v1/resource/core.Company/{uuid.uuid4()}/children"
    )
    assert not_a_tree.status_code == 400, not_a_tree.text

    malformed = await _request(app, "GET", f"/api/v1/resource/{NODE}/nope/children")
    assert malformed.status_code == 404, malformed.text


async def test_ancestors_endpoint_returns_root_first(seed: dict[str, Any]) -> None:
    """The path to the root comes back root-first as full reads."""
    app = _app_for(seed["tenant_a"])
    tree = seed["tree_a"]

    response = await _request(app, "GET", f"/api/v1/resource/{NODE}/{tree['gamma']}/ancestors")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["title"] for item in items] == ["root", "alpha"]

    bare = await _request(app, "GET", f"/api/v1/resource/{NODE}/{tree['root']}/ancestors")
    assert bare.status_code == 200, bare.text
    assert bare.json()["items"] == []

    missing = await _request(app, "GET", f"/api/v1/resource/{NODE}/{uuid.uuid4()}/ancestors")
    assert missing.status_code == 404, missing.text

    foreign = await _request(
        app, "GET", f"/api/v1/resource/{NODE}/{seed['tree_b']['gamma']}/ancestors"
    )
    assert foreign.status_code == 404, foreign.text

    not_a_tree = await _request(
        app, "GET", f"/api/v1/resource/core.Company/{uuid.uuid4()}/ancestors"
    )
    assert not_a_tree.status_code == 400, not_a_tree.text


# ---------------------------------------------------------------------------
# Permissions, record rules, tenant isolation
# ---------------------------------------------------------------------------


async def test_grants_and_record_rules_shape_tree_reads(seed: dict[str, Any]) -> None:
    """No grant is 403; record rules scope the subtree and omit hidden kin."""
    tree = seed["tree_a"]
    leaf: dict[str, Any] = {
        "field": "parent",
        "op": "descendant_of",
        "value": str(tree["root"]),
    }

    stranger_app = _app_for(seed["stranger"], ("Nobody",))
    for path in (
        f"/api/v1/resource/{NODE}",
        f"/api/v1/resource/{NODE}/{tree['root']}/children",
        f"/api/v1/resource/{NODE}/{tree['gamma']}/ancestors",
    ):
        denied = await _request(stranger_app, "GET", path, params={"filters": json.dumps(leaf)})
        assert denied.status_code == 403, (path, denied.text)

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ($1, 't99', $2, $3, $4::jsonb, TRUE)",
            NODE,
            ["Node Viewer"],
            ["read"],
            json.dumps({"field": "title", "op": "=", "value": "alpha"}),
        )
        invalidate_all_cached()
        viewer_app = _app_for(seed["viewer"], ("Node Viewer",))

        narrowed = await _request(
            viewer_app,
            "GET",
            f"/api/v1/resource/{NODE}",
            params={"filters": json.dumps(leaf)},
        )
        assert narrowed.status_code == 200, narrowed.text
        assert _titles(narrowed.json()["items"]) == {"alpha"}

        ancestors = await _request(
            viewer_app, "GET", f"/api/v1/resource/{NODE}/{tree['alpha']}/ancestors"
        )
        assert ancestors.status_code == 200, ancestors.text
        assert ancestors.json()["items"] == []

        hidden_anchor = await _request(
            viewer_app, "GET", f"/api/v1/resource/{NODE}/{tree['gamma']}/ancestors"
        )
        assert hidden_anchor.status_code == 404, hidden_anchor.text
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", NODE)
        invalidate_all_cached()
        await admin.close()


async def test_saved_filters_resolve_tree_names(seed: dict[str, Any]) -> None:
    """Saved tree filters store the resolved anchor id (issue #263)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.view (key, entity_key, view_type, module, layout)"
            " VALUES ('t99.Node.list', 't99.Node', 'list', 't99', '[]'::jsonb)"
        )
        invalidate_all_cached()
        app = _app_for(seed["tenant_a"])
        tree = seed["tree_a"]
        path = f"/api/v1/meta/{NODE}/views/list/preferences"
        put = await _request(
            app,
            "PUT",
            path,
            json={
                "columns": ["title"],
                "saved_filters": [
                    {
                        "name": "Sub",
                        "filter": {
                            "field": "parent",
                            "op": "descendant_of",
                            "value": "N-A",
                        },
                    }
                ],
                "default_sort": None,
            },
        )
        assert put.status_code == 200, put.text
        stored = put.json()["saved_filters"][0]["filter"]
        assert stored["value"] == str(tree["alpha"])

        got = await _request(app, "GET", path)
        assert got.status_code == 200, got.text
        assert got.json()["saved_filters"][0]["filter"] == stored

        unknown = await _request(
            app,
            "PUT",
            path,
            json={
                "columns": None,
                "saved_filters": [
                    {
                        "name": "Ghost",
                        "filter": {
                            "field": "parent",
                            "op": "descendant_of",
                            "value": "N-NOPE",
                        },
                    }
                ],
                "default_sort": None,
            },
        )
        assert unknown.status_code == 400, unknown.text
    finally:
        await admin.execute("DELETE FROM meta.view WHERE key = 't99.Node.list'")
        invalidate_all_cached()
        await admin.close()


async def test_tenant_isolation(seed: dict[str, Any]) -> None:
    """Tenant B never sees tenant A's tree through any endpoint."""
    app_b = _app_for(seed["tenant_b"])
    tree_a = seed["tree_a"]
    tree_b = seed["tree_b"]

    listed = await _request(
        app_b,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree_a["root"])}
            )
        },
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []

    children = await _request(app_b, "GET", f"/api/v1/resource/{NODE}/{tree_a['root']}/children")
    assert children.status_code == 404, children.text

    ancestors = await _request(app_b, "GET", f"/api/v1/resource/{NODE}/{tree_a['gamma']}/ancestors")
    assert ancestors.status_code == 404, ancestors.text

    own = await _request(
        app_b,
        "GET",
        f"/api/v1/resource/{NODE}",
        params={
            "filters": json.dumps(
                {"field": "parent", "op": "descendant_of", "value": str(tree_b["root"])}
            )
        },
    )
    assert own.status_code == 200, own.text
    assert _titles(own.json()["items"]) == {"alpha", "beta", "gamma"}
