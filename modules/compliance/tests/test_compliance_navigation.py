"""The menu is how the web app mounts the compliance pages (issue #468).

The shell unmounts the pages of a module the navigation endpoint does not
list in ``enabled_modules``, so without entries they were "not found".
"""

from __future__ import annotations

from typing import Any

import pytest
from compliance_testkit import FakeS3, app_for, request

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
    assert "compliance" not in menu["enabled_modules"]
