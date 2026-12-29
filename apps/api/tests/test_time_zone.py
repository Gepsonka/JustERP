"""In whose time zone a request runs (issue #538).

The person's profile decides, else their company, else their browser. Every
request here goes through the real sign-in, so the order is the one people meet.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, tzinfo
from typing import Any
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from account_world import AccountWorld, account_world
from erp_core import time_zones
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.deps import CurrentContext, allow_service_accounts
from erp_core.time_zones import current_zone

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

COMPANIES = "/api/v1/resource/core.Company"
PROFILE = "/api/v1/profile"
KOLKATA = {"Time-Zone": "Asia/Kolkata"}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def shared_world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:

            @made.app.get("/zone")
            @allow_service_accounts
            async def zone(ctx: CurrentContext) -> dict[str, str]:
                """The zone that the code behind a route sees."""
                await asyncio.sleep(0)
                return {"zone": current_zone().key}

            made.sign_in.claims["person"] = {
                "sub": str(made.user_id()),
                "tenant_id": str(made.tenant_id),
                "roles": ["Tenant Admin"],
            }
            yield made


@pytest_asyncio.fixture(loop_scope="module")
async def world(shared_world: AccountWorld) -> AsyncIterator[AccountWorld]:
    """Nobody has a time zone yet, and there is one company."""
    tenant = shared_world.tenant_id
    yield shared_world
    await shared_world.admin.execute(
        "UPDATE core.tenant_member SET time_zone = NULL, default_company_id = NULL"
        " WHERE tenant_id = $1",
        tenant,
    )
    await shared_world.admin.execute(
        "UPDATE core.company SET time_zone = NULL WHERE tenant_id = $1", tenant
    )


async def zone(world: AccountWorld, token: str = "person", **headers: Any) -> str:
    answer = await world.call(token, "GET", "/zone", **headers)
    assert answer.status_code == 200, answer.text
    name: str = answer.json()["zone"]
    return name


async def own(world: AccountWorld, method: str, path: str, **body: Any) -> httpx.Response:
    return await world.call("person", method, path, **({"json": body} if body else {}))


async def company(world: AccountWorld, **values: Any) -> dict[str, Any]:
    """A new company of the tenant."""
    made = await own(
        world, "POST", COMPANIES, company_name=f"Company {uuid.uuid4().hex[:6]}", **values
    )
    assert made.status_code == 201, made.text
    body: dict[str, Any] = made.json()
    return body


async def of_membership(world: AccountWorld) -> str | None:
    """What the web shell is told."""
    answer = await own(world, "GET", "/api/v1/session/tenants")
    (membership,) = [row for row in answer.json() if row["current"]]
    name: str | None = membership["time_zone"]
    return name


async def test_the_profile_the_company_the_browser_then_utc(world: AccountWorld) -> None:
    assert await zone(world) == "UTC"
    assert await zone(world, headers=KOLKATA) == "Asia/Kolkata"
    assert await of_membership(world) is None

    made = await company(world, time_zone="Europe/Budapest")
    default = await own(world, "PATCH", PROFILE, default_company_id=made["id"])
    assert default.status_code == 200, default.text
    assert await zone(world, headers=KOLKATA) == "Europe/Budapest"
    assert await of_membership(world) == "Europe/Budapest"

    set_own = await own(world, "PATCH", PROFILE, time_zone="America/New_York")
    assert set_own.json()["time_zone"] == "America/New_York"
    assert await zone(world, headers=KOLKATA) == "America/New_York"
    assert await of_membership(world) == "America/New_York"

    # Another change leaves it, and clearing it goes back to the company's.
    await own(world, "PATCH", PROFILE, display_name="Somebody")
    assert await zone(world) == "America/New_York"
    cleared = await own(world, "PATCH", PROFILE, time_zone=None)
    assert cleared.json()["time_zone"] is None
    assert await zone(world, headers=KOLKATA) == "Europe/Budapest"


async def test_another_change_of_the_company_leaves_its_zone(world: AccountWorld) -> None:
    made = await company(world, time_zone="Europe/Budapest")
    path = f"{COMPANIES}/{made['id']}"
    moved = await own(world, "PATCH", path, version=made["version"], city="Szeged")
    assert (moved.status_code, moved.json()["time_zone"]) == (200, "Europe/Budapest"), moved.text
    cleared = await own(world, "PATCH", path, version=moved.json()["version"], time_zone="")
    assert (cleared.status_code, cleared.json()["time_zone"]) == (200, None), cleared.text


async def test_the_default_company_comes_before_the_first(world: AccountWorld) -> None:
    await company(world, time_zone="Europe/Budapest")
    second = await company(world, time_zone="Australia/Adelaide")
    without = await company(world)
    await own(world, "PATCH", PROFILE, default_company_id=second["id"])
    assert await zone(world) == "Australia/Adelaide"
    # A company without a zone does not borrow another's.
    await own(world, "PATCH", PROFILE, default_company_id=without["id"])
    assert await zone(world, headers=KOLKATA) == "Asia/Kolkata"


@pytest.mark.parametrize("name", ["Mars/Olympus", "CEST", "../etc/passwd", "+02:00"])
async def test_a_name_that_is_no_zone_is_refused(world: AccountWorld, name: str) -> None:
    refused = await own(world, "PATCH", PROFILE, time_zone=name)
    assert refused.status_code == 400
    assert "time_zone" in refused.text
    made = await own(world, "POST", COMPANIES, company_name="No Zone", time_zone=name)
    assert made.status_code == 400
    assert made.json()["errors"][0]["field"] == "time_zone"
    # A browser with an unknown one is no reason to refuse the request.
    assert await zone(world, headers={"Time-Zone": name}) == "UTC"


@pytest.mark.parametrize("name", ["CET", "EET", "MET", "WET"])
async def test_an_abbreviation_is_refused_with_its_reason(world: AccountWorld, name: str) -> None:
    refused = await own(world, "PATCH", PROFILE, time_zone=name)
    made = await own(world, "POST", COMPANIES, company_name="Abbreviated", time_zone=name)
    for answer in (refused, made):
        assert answer.status_code == 400
        [error] = answer.json()["errors"]
        assert error["field"] == "time_zone"
        assert "summer time" in error["message"]


async def test_an_unknown_zone_in_the_database_counts_as_not_set(world: AccountWorld) -> None:
    """A restored database can have one; the company's comes next, not the browser's."""
    made = await company(world, time_zone="Europe/Budapest")
    await own(world, "PATCH", PROFILE, default_company_id=made["id"])
    await world.admin.execute(
        "UPDATE core.tenant_member SET time_zone = 'Mars/Olympus' WHERE tenant_id = $1",
        world.tenant_id,
    )
    assert await zone(world, headers=KOLKATA) == "Europe/Budapest"
    assert await of_membership(world) == "Europe/Budapest"
    await world.admin.execute(
        "UPDATE core.company SET time_zone = 'Mars/Olympus' WHERE id = $1", UUID(made["id"])
    )
    assert await zone(world, headers=KOLKATA) == "Asia/Kolkata"
    assert await of_membership(world) is None


async def test_the_zone_of_a_deleted_company_is_not_used(world: AccountWorld) -> None:
    made = await company(world, time_zone="Europe/Budapest")
    await own(world, "PATCH", PROFILE, default_company_id=made["id"])
    assert await zone(world) == "Europe/Budapest"
    await world.admin.execute(
        "UPDATE core.company SET deleted_at = now() WHERE id = $1", UUID(made["id"])
    )
    assert await zone(world, headers=KOLKATA) == "Asia/Kolkata"
    assert await of_membership(world) is None


async def test_requests_at_the_same_time_keep_their_own_zone(world: AccountWorld) -> None:
    names = ["Asia/Kolkata", "Europe/Budapest", "America/New_York", "Australia/Adelaide"] * 3
    seen = await asyncio.gather(*(zone(world, headers={"Time-Zone": name}) for name in names))
    assert seen == names
    assert await zone(world) == "UTC"


async def test_a_program_and_the_worker_use_the_company_s(world: AccountWorld) -> None:
    await world.admin.execute(
        "UPDATE core.company SET time_zone = 'Europe/Budapest' WHERE tenant_id = $1",
        world.tenant_id,
    )
    await own(world, "PATCH", PROFILE, time_zone="America/New_York")
    account = await world.account()
    assert await zone(world, account.token) == "Europe/Budapest"

    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=world.tenant_id, pool=pool):
        assert current_zone().key == "Europe/Budapest"
    person = str(world.user_id())
    async with engine_transaction_for_job(tenant_id=world.tenant_id, pool=pool, user_id=person):
        assert current_zone().key == "America/New_York"
    assert current_zone().key == "UTC"


async def _accepted_quotation(world: AccountWorld) -> str:
    masters = world.shop["masters"]
    path = "/api/v1/resource/sales.Quotation"
    made = await own(
        world,
        "POST",
        path,
        customer=masters["customer"]["id"],
        valid_until="2099-12-31",
        currency_code="USD",
        lines=[{"item": masters["item_a"]["id"], "qty": "1", "rate": "5.00"}],
    )
    assert made.status_code == 201, made.text
    quotation = made.json()
    for status in ("Sent", "Accepted"):
        changed = await own(
            world,
            "PATCH",
            f"{path}/{quotation['id']}",
            status=status,
            version=quotation["version"],
        )
        assert changed.status_code == 200, changed.text
        quotation = changed.json()
    identifier: str = quotation["id"]
    return identifier


async def test_an_order_is_made_on_the_day_of_the_person(
    world: AccountWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New Year's Eve, 23:30 UTC: it is next year in Budapest and not in New York."""

    class NewYearsEve(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> NewYearsEve:
            return cls(2031, 12, 31, 23, 30, tzinfo=tz)

    quotations = [await _accepted_quotation(world) for _ in range(2)]
    monkeypatch.setattr(time_zones, "datetime", NewYearsEve)
    days = []
    for quotation, name in zip(quotations, ("America/New_York", "Europe/Budapest"), strict=True):
        order = await world.call(
            "person",
            "POST",
            f"/api/v1/sales/quotations/{quotation}/make-order",
            json={},
            headers={"Time-Zone": name},
        )
        assert order.status_code == 201, order.text
        days.append(order.json()["order_date"])
    assert days == ["2031-12-31", "2032-01-01"]
