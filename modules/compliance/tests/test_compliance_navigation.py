"""Who is offered the compliance pages (issue #468).

The shell mounts the modules the navigation endpoint lists in
``enabled_modules``; its menu entries are what leads to the pages.
"""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest
from compliance_testkit import ADMIN_DSN, FakeS3, app_for, request

pytestmark = pytest.mark.db

PAGES = ["/compliance/anonymization", "/compliance/exports", "/compliance/subject"]


async def _menu(member: dict[str, Any], roles: tuple[str, ...]) -> dict[str, Any]:
    response = await request(app_for(member, FakeS3(), roles), "GET", "/api/v1/meta/navigation")
    assert response.status_code == 200, response.text
    return response.json()


async def test_tenant_admin_is_offered_the_compliance_pages(seed: dict[str, Any]) -> None:
    menu = await _menu(seed["tenant_a"], ("Tenant Admin",))
    paths = sorted(e["path"] for e in menu["navigation"] if e["path"].startswith("/compliance"))
    assert paths == PAGES
    assert "compliance" in menu["enabled_modules"]


async def test_other_members_are_not_offered_pages_they_may_not_use(
    seed: dict[str, Any],
) -> None:
    menu = await _menu(seed["visitor_a"], ("Visitor",))
    assert not [e for e in menu["navigation"] if e["path"].startswith("/compliance")]
    assert "compliance" in menu["enabled_modules"]


async def test_a_module_profile_block_removes_the_pages_and_the_module(
    seed: dict[str, Any],
) -> None:
    tenant = seed["tenant_a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        profile_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO core.module_profile (id, tenant_id, name, blocked_modules)"
            " VALUES ($1, $2, 'No compliance', ARRAY['compliance'])",
            profile_id,
            tenant["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id)"
            " VALUES ($1, $2, $3)",
            tenant["tenant_id"],
            tenant["user_id"],
            profile_id,
        )
        menu = await _menu(tenant, ("Tenant Admin",))
    finally:
        await admin.execute(
            "DELETE FROM core.user_module_profile WHERE tenant_id = $1", tenant["tenant_id"]
        )
        await admin.execute(
            "DELETE FROM core.module_profile WHERE tenant_id = $1", tenant["tenant_id"]
        )
        await admin.close()
    assert not [e for e in menu["navigation"] if e["path"].startswith("/compliance")]
    assert "compliance" not in menu["enabled_modules"]
