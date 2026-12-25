"""What people do: settings, "fetch now", rates of their own, permissions."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from erp_exchange_rates.jobs import FETCH_DUE_JOB, FETCH_NOW_JOB
from rates_helpers import FETCH, ORIGIN, RATE, SETTINGS, Office, open_office

pytestmark = pytest.mark.db

MNB = "www.mnb.hu"
TUESDAY, WEDNESDAY = "2026-12-22T12:20", "2026-12-23T12:20"


async def _fetched(office: Office) -> dict[str, object]:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(TUESDAY)
    return company


# -- rates of their own ----------------------------------------------------------
async def test_a_rate_entered_before_the_fetch_stays(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    entered = await office.enter_rate("EUR", "HUF", "2026-12-22", "370")
    assert entered["source"] == "Manual"

    await office.schedule(TUESDAY)

    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)] == (Decimal(370), "Manual")
    assert (await office.runs())[-1]["rates_kept"] == 1


async def test_a_changed_automatic_rate_is_the_persons_from_then_on(office: Office) -> None:
    await _fetched(office)
    document = await office.rate_document("EUR", "HUF", "2026-12-22")
    assert document["source"] == "MNB (Mid)"

    response = await office.patch(RATE, document, rate="371", source=document["source"])

    assert response.json()["source"] == "Manual"
    origin = await office.origin("EUR", "HUF", "2026-12-22")
    assert origin is not None
    assert origin["replaced_by_person"]
    # Not even a correction by the bank touches it.
    office.bank.correct(MNB, "365,55", "365,95")
    await office.schedule(WEDNESDAY)
    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)] == (Decimal(371), "Manual")


async def test_a_rate_set_back_to_the_banks_value_is_still_the_persons(office: Office) -> None:
    await _fetched(office)
    for rate in ("371", "365.55"):
        document = await office.rate_document("EUR", "HUF", "2026-12-22")
        assert (await office.patch(RATE, document, rate=rate)).status_code == 200
    office.bank.correct(MNB, "365,55", "365,95")
    await office.schedule(WEDNESDAY)
    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)][0] == Decimal("365.55")


async def test_a_deleted_rate_comes_back_from_the_bank(office: Office) -> None:
    await _fetched(office)
    document = await office.rate_document("EUR", "HUF", "2026-12-22")
    changed = (await office.patch(RATE, document, rate="371")).json()
    response = await office.request(
        "DELETE",
        f"resource/{RATE}/{document['id']}",
        json={"version": changed["version"]},
    )
    assert response.status_code == 204, response.text

    await office.schedule(WEDNESDAY)

    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)] == (
        Decimal("365.55"),
        "MNB (Mid)",
    )
    origin = await office.origin("EUR", "HUF", "2026-12-22")
    assert origin is not None
    assert not origin["replaced_by_person"]


async def test_a_rate_entered_the_other_way_round_wins_at_once(office: Office) -> None:
    await _fetched(office)

    await office.enter_rate("HUF", "EUR", "2026-12-22", "0.0025")

    assert await office.lookup("EUR", "HUF", "2026-12-22") == Decimal(400)
    assert await office.lookup("HUF", "EUR", "2026-12-22") == Decimal("0.0025")
    origin = await office.origin("EUR", "HUF", "2026-12-22")
    assert origin is not None
    assert origin["method"] == "Own rate inverted"
    # The next fetch leaves it, and so does a correction.
    office.bank.correct(MNB, "365,55", "365,95")
    await office.schedule(WEDNESDAY)
    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)] == (Decimal(400), "Manual")
    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 23)][0] == Decimal("366.98")


async def test_the_other_way_round_also_wins_on_a_day_without_rates(office: Office) -> None:
    await _fetched(office)
    entered = await office.enter_rate("HUF", "EUR", "2026-12-20", "0.0025")  # a Sunday
    assert await office.lookup("EUR", "HUF", "2026-12-20") == Decimal(400)

    # Taken away again, Friday's rate is back after the next fetch.
    await office.admin.execute(
        "UPDATE masterdata.currency_rate SET deleted_at = now() WHERE id = $1",
        uuid.UUID(entered["id"]),
    )
    await office.schedule(WEDNESDAY)
    assert await office.lookup("EUR", "HUF", "2026-12-20") == Decimal("365.98")


async def test_a_source_a_person_names_is_kept(office: Office) -> None:
    await _fetched(office)
    entered = await office.enter_rate("XAF", "HUF", "2026-12-22", "0.6", source="Contract 12")
    assert entered["source"] == "Contract 12"


async def test_rates_are_untouched_by_the_module_where_it_is_off() -> None:
    async with open_office(modules=("masterdata",)) as office:
        entered = await office.enter_rate("HUF", "EUR", "2026-12-22", "0.0025")
        assert entered["source"] is None
        assert await office.rates("EUR", "HUF") == {}


# -- settings --------------------------------------------------------------------
async def test_turning_it_on_asks_the_worker_right_away(office: Office) -> None:
    company = await office.company(currency="HUF")
    assert await office.queued_jobs() == []
    settings = await office.turn_on(company)
    assert settings["status"] == "Waiting"
    assert [job["handler"] for job in await office.queued_jobs()] == [FETCH_DUE_JOB]


async def test_a_rate_type_the_bank_does_not_publish_is_refused(office: Office) -> None:
    company = await office.company(currency="HUF")
    response = await office.patch(SETTINGS, await office.settings(company), rate_type="Buy")
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "rate_type"
    assert (await office.settings(company))["rate_type"] == "Mid"


async def test_a_company_without_a_currency_cannot_be_turned_on(office: Office) -> None:
    company = await office.company()
    settings = await office.settings(company)
    response = await office.patch(SETTINGS, settings, enabled=True)
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "base_currency"
    # An inactive currency is no better, an active one is.
    for code, status in (("GBP", 400), ("USD", 200)):
        response = await office.patch(
            SETTINGS, settings, enabled=True, base_currency=str(office.currencies[code])
        )
        assert response.status_code == status, response.text


async def test_companies_sharing_a_currency_must_agree(office: Office) -> None:
    first = await office.company("First", currency="HUF")
    second = await office.company("Second", currency="HUF")
    await office.turn_on(first)

    settings = await office.settings(second)
    response = await office.patch(SETTINGS, settings, enabled=True, provider="ECB")
    assert response.status_code == 400
    assert "First" in response.text
    await office.turn_on(second)


# -- fetch now -------------------------------------------------------------------
async def test_fetch_now(office: Office) -> None:
    company = await _fetched(office)
    before = len(await office.queued_jobs())

    run = await office.create(FETCH, company=company["id"])

    assert (run["status"], run["started_by"]) == ("Queued", "Person")
    job = (await office.queued_jobs())[before]
    assert (job["handler"], job["payload"]) == (
        FETCH_NOW_JOB,
        {"kwargs": {"run_name": run["name"]}},
    )
    # One at a time.
    response = await office.request("POST", f"resource/{FETCH}", json={"company": company["id"]})
    assert response.status_code == 400
    assert run["name"] in response.text


async def test_a_failed_extra_fetch_does_not_make_current_rates_old(office: Office) -> None:
    company = await _fetched(office)
    office.bank.down = True
    run = await office.fetch_now(company, TUESDAY)
    assert (run["status"], run["problem"]) == ("Failed", "Bank unreachable")
    assert (await office.settings(company))["status"] == "Up to date"


async def test_fetch_now_is_refused_while_turned_off(office: Office) -> None:
    company = await office.company(currency="HUF")
    response = await office.request("POST", f"resource/{FETCH}", json={"company": company["id"]})
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "company"


async def test_the_log_cannot_be_forged(office: Office) -> None:
    company = await _fetched(office)
    response = await office.request(
        "POST", f"resource/{FETCH}", json={"company": company["id"], "status": "Succeeded"}
    )
    assert response.status_code == 400
    path = f"resource/{FETCH}/{(await office.runs())[0]['id']}"
    other = await office.company("Other")
    for method, body, status in (
        ("PATCH", {"version": 2, "company": other["id"]}, 400),
        ("PATCH", {"version": 2, "status": "Failed"}, 400),
        ("DELETE", {"version": 2}, 403),
    ):
        response = await office.request(method, path, json=body)
        assert response.status_code == status, response.text
    assert [run["status"] for run in await office.runs()] == ["Succeeded"]


# -- permissions -----------------------------------------------------------------
@pytest.mark.parametrize(
    ("role", "settings", "fetch", "origins"),
    [
        ("Tenant Admin", 200, 201, 200),
        ("Accounts Manager", 200, 403, 200),
        ("Accounts User", 403, 403, 403),
        ("All", 403, 403, 200),
    ],
)
async def test_who_may_do_what(
    office: Office, role: str, settings: int, fetch: int, origins: int
) -> None:
    company = await _fetched(office)
    roles = (role,)
    response = await office.request("GET", f"resource/{SETTINGS}", roles=roles)
    assert response.status_code == settings
    response = await office.request("GET", f"resource/{ORIGIN}", roles=roles)
    assert response.status_code == origins
    response = await office.request(
        "POST", f"resource/{FETCH}", roles=roles, json={"company": company["id"]}
    )
    assert response.status_code == fetch, response.text


async def test_nobody_edits_an_origin(office: Office) -> None:
    await _fetched(office)
    origin = await office.origin("EUR", "HUF", "2026-12-22")
    assert origin is not None
    response = await office.request(
        "PATCH", f"resource/{ORIGIN}/{origin['id']}", json={"version": 1, "rate": "1"}
    )
    assert response.status_code == 403


async def test_tenants_do_not_see_each_other(office: Office) -> None:
    await _fetched(office)
    async with open_office() as other:
        await other.company(currency="HUF")
        response = await other.request("GET", f"resource/{ORIGIN}")
        assert response.json()["items"] == []
        assert await other.schedule(TUESDAY) == 0
