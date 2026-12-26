"""Format versioning (issue #91, slice 1).

Every save pins an immutable ``printing.print_format_version`` row; each
job records the format id AND version; the editor lists versions and
restores one as a new version (history is never mutated).
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.sdk import delete
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_printing.service import PRINT_FORMAT
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
FORMATS = "/api/v1/m/printing/formats"
TEMPLATE_V1 = "<h1>{{ doc.customer_name }} v1</h1>"
TEMPLATE_V2 = "<h1>{{ doc.customer_name }} v2</h1>"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"pver-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print Ver {tag}",
        f"pver-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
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
    for module in ("core", "crm", "printing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _remove_member(admin: asyncpg.Connection, created: dict[str, Any]) -> None:
    tenant_id = created["tenant_id"]
    await admin.execute("DELETE FROM printing.print_batch WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM printing.print_log WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM printing.print_format_version WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    await admin.execute('DELETE FROM core."user" WHERE id = $1', created["user_id"])
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    await delete_identity_user(admin, created["user_id"])


async def _member_of_new_tenant(tag: str) -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    created = await _make_member(admin, tag)
    try:
        yield created
    finally:
        try:
            await _remove_member(admin, created)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


@pytest_asyncio.fixture
async def member() -> AsyncIterator[dict[str, Any]]:
    async for created in _member_of_new_tenant("a"):
        yield created


@pytest_asyncio.fixture
async def other_member() -> AsyncIterator[dict[str, Any]]:
    async for created in _member_of_new_tenant("b"):
        yield created


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, Any]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=("Tenant Admin",),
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


async def test_every_save_pins_a_version(member: dict[str, Any]) -> None:
    app = _app_for(member)
    created = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Ver", "template": TEMPLATE_V1}
    )
    assert created.status_code == 201, created.text
    format_id = created.json()["id"]
    assert created.json()["template_version"] == 1

    versions = await _request(app, "GET", f"{FORMATS}/{format_id}/versions")
    assert versions.status_code == 200, versions.text
    assert [row["version"] for row in versions.json()] == [1]
    assert versions.json()[0]["template"] == TEMPLATE_V1

    # A non-template patch does not bump the version.
    untouched = await _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"disabled": False})
    assert untouched.json()["template_version"] == 1
    assert len((await _request(app, "GET", f"{FORMATS}/{format_id}/versions")).json()) == 1

    # A template edit bumps and pins v2.
    updated = await _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"template": TEMPLATE_V2})
    assert updated.json()["template_version"] == 2
    listed = (await _request(app, "GET", f"{FORMATS}/{format_id}/versions")).json()
    assert [row["version"] for row in listed] == [2, 1]
    assert listed[0]["template"] == TEMPLATE_V2


async def _create(app: FastAPI, title: str, template: str) -> str:
    created = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": title, "template": template}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _history(app: FastAPI, format_id: str) -> list[tuple[int, str]]:
    listed = await _request(app, "GET", f"{FORMATS}/{format_id}/versions")
    assert listed.status_code == 200, listed.text
    return [(row["version"], row["template"]) for row in listed.json()]


async def test_formats_created_together_keep_their_own_history(member: dict[str, Any]) -> None:
    """Ids made within a minute start alike; their versions stay apart (#425)."""
    app = _app_for(member)
    ids = {title: await _create(app, title, f"<p>{title} 1</p>") for title in ("A", "B", "C")}
    for title, format_id in ids.items():
        assert await _history(app, format_id) == [(1, f"<p>{title} 1</p>")]

    for number in (2, 3):
        for title, format_id in ids.items():
            updated = await _request(
                app,
                "PATCH",
                f"{FORMATS}/{format_id}",
                json={"template": f"<p>{title} {number}</p>"},
            )
            assert updated.status_code == 200, updated.text
    for title, format_id in ids.items():
        assert await _history(app, format_id) == [(n, f"<p>{title} {n}</p>") for n in (3, 2, 1)]


async def _wait_for_blocked_backends(watcher: asyncpg.Connection, count: int) -> None:
    for _ in range(600):
        blocked = await watcher.fetchval(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        if blocked >= count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{count} saves never queued on the locked format")


async def test_two_saves_at_once_both_keep_their_version(member: dict[str, Any]) -> None:
    """Both requests read version 1, then write: neither save is lost (#425)."""
    app = _app_for(member)
    format_id = await _create(app, "Both", TEMPLATE_V1)
    holder = await asyncpg.connect(ADMIN_DSN)
    watcher = await asyncpg.connect(ADMIN_DSN)
    try:
        lock = holder.transaction()
        await lock.start()
        await holder.execute(
            "SELECT id FROM printing.print_format WHERE id = $1 FOR UPDATE", UUID(format_id)
        )
        saves = [
            asyncio.create_task(
                _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"template": template})
            )
            for template in ("<p>mine</p>", "<p>theirs</p>")
        ]
        try:
            await _wait_for_blocked_backends(watcher, len(saves))
        finally:
            await lock.rollback()
        responses = await asyncio.gather(*saves)
    finally:
        await holder.close()
        await watcher.close()

    assert [response.status_code for response in responses] == [200, 200]
    saved = {r.json()["template_version"]: r.json()["template"] for r in responses}
    assert sorted(saved) == [2, 3]
    assert await _history(app, format_id) == [(3, saved[3]), (2, saved[2]), (1, TEMPLATE_V1)]


async def test_taken_version_number_is_a_conflict_not_a_silent_skip(
    member: dict[str, Any],
) -> None:
    app = _app_for(member)
    format_id = await _create(app, "Taken", TEMPLATE_V1)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO printing.print_format_version"
            " (tenant_id, name, format_id, version_number, entity_key, title, template)"
            " VALUES ($1, 'taken', $2, 2, $3, 'Taken', '<p>other</p>')",
            member["tenant_id"],
            UUID(format_id),
            CUSTOMER,
        )
    finally:
        await admin.close()

    saved = await _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"template": TEMPLATE_V2})
    assert saved.status_code == 409, saved.text
    assert "version 2" in saved.json()["detail"]
    # The whole save is rolled back: the format did not move on without its version.
    current = (await _request(app, "GET", f"{FORMATS}/{format_id}")).json()
    assert (current["template_version"], current["template"]) == (1, TEMPLATE_V1)


async def test_tenants_with_equal_format_titles_keep_their_own_versions(
    member: dict[str, Any], other_member: dict[str, Any]
) -> None:
    from erp_printing.fixtures import ensure_default_formats

    formats: dict[str, tuple[FastAPI, str, str]] = {}
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for tag, who in (("a", member), ("b", other_member)):
            await ensure_default_formats(admin, tenant_id=who["tenant_id"])
            app = _app_for(who)
            formats[tag] = (app, await _create(app, "Same", f"<p>{tag}</p>"), f"<p>{tag}</p>")
    finally:
        await admin.close()

    for app, format_id, template in formats.values():
        assert await _history(app, format_id) == [(1, template)]
        listed = (await _request(app, "GET", FORMATS, params={"entity": CUSTOMER})).json()
        system = next(row for row in listed if row["is_system"])
        assert [version for version, _ in await _history(app, system["id"])] == [1]

    app_a = formats["a"][0]
    foreign = await _request(app_a, "GET", f"{FORMATS}/{formats['b'][1]}/versions")
    assert foreign.status_code == 404


async def test_restore_creates_a_new_version(member: dict[str, Any]) -> None:
    app = _app_for(member)
    created = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Hist", "template": TEMPLATE_V1}
    )
    format_id = created.json()["id"]
    await _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"template": TEMPLATE_V2})
    restored = await _request(app, "POST", f"{FORMATS}/{format_id}/restore", json={"version": 1})
    assert restored.status_code == 200, restored.text
    assert restored.json()["template_version"] == 3
    assert restored.json()["template"] == TEMPLATE_V1
    listed = (await _request(app, "GET", f"{FORMATS}/{format_id}/versions")).json()
    assert [row["version"] for row in listed] == [3, 2, 1]
    # History is immutable: v1 still holds the original template.
    by_version = {row["version"]: row for row in listed}
    assert by_version[1]["template"] == TEMPLATE_V1
    assert by_version[3]["template"] == TEMPLATE_V1

    unknown = await _request(app, "POST", f"{FORMATS}/{format_id}/restore", json={"version": 99})
    assert unknown.status_code == 404


async def test_job_pins_format_id_and_version(
    member: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    app = _app_for(member)
    customer = (
        await _request(
            app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Pinned Co"}
        )
    ).json()
    created = (
        await _request(
            app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Pin", "template": TEMPLATE_V1}
        )
    ).json()
    first = (
        await _request(
            app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": customer["id"]},
        )
    ).json()
    assert first["format_version"] == 1
    await _request(app, "PATCH", f"{FORMATS}/{created['id']}", json={"template": TEMPLATE_V2})
    second = (
        await _request(
            app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": customer["id"]},
        )
    ).json()
    assert second["format_version"] == 2
    assert second["job_id"] != first["job_id"]

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT format_id, format_version FROM printing.print_job WHERE id = $1",
            UUID(second["job_id"]),
        )
        assert str(row["format_id"]) == created["id"]
        assert row["format_version"] == 2
    finally:
        await admin.close()


async def test_format_survives_module_upgrade(member: dict[str, Any]) -> None:
    """Tenant edits survive ``ensure_default_formats`` (upgrade reseeds only)."""
    from erp_printing.fixtures import ensure_default_formats

    app = _app_for(member)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await ensure_default_formats(admin, tenant_id=member["tenant_id"])
        listed = (await _request(app, "GET", FORMATS, params={"entity": CUSTOMER})).json()
        system = next(row for row in listed if row["is_system"])
        # Tenant disables the module format and saves their own copy.
        await _request(app, "PATCH", f"{FORMATS}/{system['id']}", json={"disabled": True})
        copy = (
            await _request(
                app,
                "POST",
                FORMATS,
                json={"entity": CUSTOMER, "title": "Mine", "template": "<p>mine</p>"},
            )
        ).json()
        # A module upgrade (re-run) never touches tenant rows.
        await ensure_default_formats(admin, tenant_id=member["tenant_id"])
        after = (await _request(app, "GET", f"{FORMATS}/{copy['id']}")).json()
        assert after["template"] == "<p>mine</p>"
        assert after["is_system"] is False
        system_after = (await _request(app, "GET", f"{FORMATS}/{system['id']}")).json()
        assert system_after["disabled"] is True
    finally:
        await admin.close()


async def test_deleting_a_format_audits_its_cascaded_versions(member: dict[str, Any]) -> None:
    """Versions and batches go with their format by FK cascade: all audited (#357)."""
    app = _app_for(member)
    created = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Gone", "template": TEMPLATE_V1}
    )
    format_id = UUID(created.json()["id"])
    await _request(app, "PATCH", f"{FORMATS}/{format_id}", json={"template": TEMPLATE_V2})
    tenant_id = member["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO printing.print_batch"
            " (tenant_id, name, format_id, entity_key, document_ids)"
            " VALUES ($1, 'PB-357', $2, $3, '{}')",
            tenant_id,
            format_id,
            CUSTOMER,
        )
    finally:
        await admin.close()
    async with engine_transaction_for_job(
        tenant_id=tenant_id, user_id=str(member["user_id"])
    ) as tx:
        await delete(tx.connection, PRINT_FORMAT, format_id)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await admin.fetch(
            "SELECT entity, actor FROM audit.change_log WHERE tenant_id = $1 AND action = 'delete'",
            tenant_id,
        )
    finally:
        await admin.close()
    entities = [str(row["entity"]) for row in rows]
    assert entities.count("printing.print_format") == 1
    assert entities.count("printing.print_format_version") == 2
    assert entities.count("printing.print_batch") == 1
    assert {row["actor"] for row in rows} == {member["user_id"]}
