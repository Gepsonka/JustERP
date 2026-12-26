"""The schedule against a real database: what is asked, stored and reported."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import asyncpg
import pytest
from rates_helpers import SETTINGS, Office, admin_dsn, utc

pytestmark = pytest.mark.db

ECB, MNB = "www.ecb.europa.eu", "www.mnb.hu"
#: Wednesday 23 December 2026, after both banks published.
WEDNESDAY = "2026-12-23T16:20"


async def test_nothing_is_fetched_until_someone_turns_it_on(office: Office) -> None:
    company = await office.company(currency="HUF")

    settings = await office.settings(company)
    assert (settings["enabled"], settings["status"]) == (False, "Off")
    # The default suits the currency.
    assert (settings["provider"], settings["rate_type"]) == ("MNB", "Mid")
    assert await office.schedule(WEDNESDAY) == 0
    assert office.bank.requests == []


async def test_rates_of_every_active_currency_are_stored(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)

    assert await office.schedule(WEDNESDAY) == 1

    euro = await office.rates("EUR", "HUF")
    assert list(euro) == [date(2026, 12, day) for day in (17, 18, 21, 22, 23)]
    assert euro[date(2026, 12, 23)] == (Decimal("366.98"), "MNB (Mid)")
    assert (await office.rates("JPY", "HUF"))[date(2026, 12, 23)][0] == Decimal("2.1228")
    assert await office.rates("GBP", "HUF") == {}  # inactive
    settings = await office.settings(company)
    assert settings["status"] == "Up to date"
    assert settings["latest_rate_date"] == "2026-12-23"
    (run,) = await office.runs()
    assert (run["status"], run["rates_added"], run["rates_kept"]) == ("Succeeded", 20, 0)
    assert run["unquoted_currencies"] == "XAF"


async def test_repeated_runs_ask_and_store_nothing_twice(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)

    assert await office.schedule("2026-12-23T17:20") == 0
    assert len(office.bank.requests) == 1
    run = await office.fetch_now(company, WEDNESDAY)
    assert (run["status"], run["rates_added"], run["rates_unchanged"]) == ("Succeeded", 0, 20)
    assert (
        await office.admin.fetchval(
            "SELECT count(*) FROM masterdata.currency_rate WHERE tenant_id = $1", office.tenant_id
        )
        == 20
    )


async def test_weekends_and_holidays_are_quiet(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)

    # Christmas Eve to Sunday: nothing is expected, so nobody asks or warns.
    for day in ("24", "25", "26", "27"):
        assert await office.schedule(f"2026-12-{day}T18:20") == 0
    assert (await office.settings(company))["status"] == "Up to date"
    # Documents of those days use Wednesday's rate.
    assert await office.lookup("EUR", "HUF", "2026-12-26") == Decimal("366.98")


async def test_two_schedules_at_once_store_one_set(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)

    await asyncio.gather(office.schedule(WEDNESDAY), office.schedule(WEDNESDAY))

    assert len(await office.rates("EUR", "HUF")) == 5
    # The second one waited and found everything stored already.
    (run,) = await office.runs()
    assert (run["status"], run["attempts"]) == ("Succeeded", 2)
    assert (run["rates_unchanged"], run["rates_kept"]) == (20, 0)


async def test_other_base_currencies_get_inverted_and_cross_rates(office: Office) -> None:
    company = await office.company(currency="USD")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)

    day = date(2026, 12, 23)
    euro, forint = await office.rates("EUR", "USD"), await office.rates("HUF", "USD")
    origin = await office.origin("HUF", "USD", "2026-12-23")
    assert origin is not None
    assert origin["method"] == "Cross rate"
    assert origin["published"].count("1 EUR = ") == 2
    assert euro[day][1] == forint[day][1] == "ECB (Mid)"
    # Both come from the same two published numbers.
    published = Decimal(origin["published"].split(" = ")[1].split()[0])
    assert abs(forint[day][0] * published - euro[day][0]) < Decimal("1e-9")


async def test_a_corrected_rate_is_taken_over_and_its_history_kept(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule("2026-12-22T12:20")
    office.bank.correct(MNB, "365,55", "365,95")  # Tuesday's euro

    await office.schedule(WEDNESDAY)

    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 22)][0] == Decimal("365.95")
    assert (await office.runs())[-1]["rates_corrected"] == 1
    diff = await office.admin.fetchval(
        "SELECT diff->'rate' FROM audit.change_log WHERE tenant_id = $1 AND action = 'update'"
        " AND entity = 'masterdata.currency_rate'",
        office.tenant_id,
    )
    assert '"old": 365.55' in diff
    assert '"new": 365.95' in diff


async def test_a_bank_that_is_down_is_reported_and_retried(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule("2026-12-22T12:20")
    office.bank.down = True

    await office.schedule("2026-12-23T10:20")

    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Failed", "Bank unreachable")
    assert (settings["latest_rate_date"], settings["expected_rate_date"]) == (
        "2026-12-22",
        "2026-12-23",
    )
    # The last known rate stays in use.
    assert await office.lookup("EUR", "HUF", "2026-12-23") == Decimal("365.55")
    # Not again within the hour, then again, in the same log entry.
    assert await office.schedule("2026-12-23T10:40") == 0
    assert await office.schedule("2026-12-23T11:20") == 1
    run = (await office.runs())[-1]
    assert (run["status"], run["attempts"]) == ("Failed", 2)
    assert "TimeoutError" in run["details"]

    office.bank.down = False
    await office.schedule("2026-12-23T12:20")

    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Up to date", None)
    runs = await office.runs()
    assert [run["status"] for run in runs] == ["Succeeded", "Succeeded"]
    assert runs[-1]["next_attempt_at"] is None


async def test_late_rates_are_waited_for_then_marked_outdated(office: Office) -> None:
    """24 December is a normal day for the ECB; pretend its rates never come."""
    company = await office.company(currency="EUR")
    await office.turn_on(company)
    text = office.bank.answers[ECB].decode()
    start = text.index('<Cube time="2026-12-24">')
    end = text.index('<Cube time="2026-12-23">')
    late = text[:start] + text[end:]
    office.bank.answers[ECB], published = late.encode(), office.bank.answers[ECB]

    await office.schedule("2026-12-24T15:20")
    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Waiting", "Not published yet")
    assert settings["latest_rate_date"] == "2026-12-23"

    for hour in (16, 17):
        await office.schedule(f"2026-12-24T{hour}:20")
    assert (await office.settings(company))["status"] == "Outdated"

    office.bank.answers[ECB] = published
    await office.schedule("2026-12-24T18:20")
    assert (await office.settings(company))["status"] == "Up to date"
    assert date(2026, 12, 24) in await office.rates("USD", "EUR")


async def test_the_schedule_slows_down_after_six_tries(office: Office) -> None:
    await office.turn_on(await office.company(currency="HUF"))
    office.bank.down = True
    tries = [hour for hour in range(10, 22) if await office.schedule(f"2026-12-23T{hour}:20")]
    assert tries == [10, 11, 12, 13, 14, 15, 21]


async def test_an_unexpected_answer_stores_nothing(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    office.bank.answers[MNB] = b"<html>We have a new website!</html>"

    await office.schedule(WEDNESDAY)

    assert await office.rates("EUR", "HUF") == {}
    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Failed", "Unexpected answer")


async def test_a_base_currency_the_bank_does_not_publish(office: Office) -> None:
    company = await office.company(currency="XAF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)
    assert (await office.settings(company))["problem"] == "Currency not offered"


async def test_companies_with_other_currencies_keep_their_own_bank(office: Office) -> None:
    hungary = await office.company("Kft", currency="HUF")
    germany = await office.company("GmbH", currency="EUR")
    await office.turn_on(hungary)
    await office.turn_on(germany)

    await office.schedule(WEDNESDAY)

    day = date(2026, 12, 23)
    assert (await office.rates("EUR", "HUF"))[day] == (Decimal("366.98"), "MNB (Mid)")
    assert (await office.rates("HUF", "EUR"))[day][1] == "ECB (Mid)"
    # Each looks up its own direction.
    assert await office.lookup("EUR", "HUF", "2026-12-23") == Decimal("366.98")


async def test_a_changed_company_currency_does_not_switch_anothers_bank(office: Office) -> None:
    """The company that supplies a currency keeps it, however old the settings are."""
    euro = await office.company("Old", currency="EUR")
    forint = await office.company("Hungarian", currency="HUF")
    await office.turn_on(euro)
    await office.turn_on(forint)
    await office.schedule("2026-12-22T16:20")
    before = await office.rates("EUR", "HUF")

    company = (await office.request("GET", f"resource/core.Company/{euro['id']}")).json()
    assert (await office.patch("core.Company", company, currency="HUF")).status_code == 200

    # The newcomer sees the conflict at once, not after the next fetch.
    settings = await office.settings(euro)
    assert (settings["status"], settings["problem"]) == ("Failed", "Conflicting settings")
    for now in ("2026-12-22T17:20", "2026-12-23T17:20"):
        await office.schedule(now)
        settings = await office.settings(euro)
        assert (settings["status"], settings["problem"]) == ("Failed", "Conflicting settings")
        assert (await office.settings(forint))["status"] == "Up to date"
    after = await office.rates("EUR", "HUF")
    assert {day: after[day] for day in before} == before
    assert {source for _, source in after.values()} == {"MNB (Mid)"}

    # Solved, it goes on within the hour although the last try just failed.
    response = await office.patch(SETTINGS, await office.settings(forint), enabled=False)
    assert response.status_code == 200
    await office.schedule("2026-12-23T17:30")
    assert (await office.settings(euro))["status"] == "Up to date"


async def test_a_company_that_loses_its_currency_shows_it_at_once(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)
    company = (await office.request("GET", f"resource/core.Company/{company['id']}")).json()
    assert (await office.patch("core.Company", company, currency="GBP")).status_code == 200
    assert (await office.settings(company))["problem"] == "No company currency"


async def test_settings_changed_while_the_bank_answers(office: Office) -> None:
    """The answer to an outdated question is dropped."""
    company = await office.company(currency="HUF")
    await office.turn_on(company)

    def turn_off() -> None:
        async def run() -> None:
            connection = await asyncpg.connect(admin_dsn())
            try:
                await connection.execute(
                    "UPDATE exchange_rates.rate_settings SET enabled = false WHERE tenant_id = $1",
                    office.tenant_id,
                )
            finally:
                await connection.close()

        asyncio.run(run())

    # Needs no lock of ours: the bank is asked outside any transaction.
    office.bank.meanwhile = turn_off
    await office.schedule(WEDNESDAY)

    assert await office.rates("EUR", "HUF") == {}
    assert await office.runs() == []


async def test_the_bank_is_asked_outside_any_transaction(office: Office) -> None:
    await office.turn_on(await office.company(currency="HUF"))
    open_transactions: list[int] = []
    pids = [await office.pool.fetchval("SELECT pg_backend_pid()")]

    def look() -> None:
        async def run() -> None:
            connection = await asyncpg.connect(admin_dsn())
            try:
                open_transactions.append(
                    await connection.fetchval(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE state LIKE 'idle in transaction%' AND pid = ANY($1::int[])",
                        pids,
                    )
                )
            finally:
                await connection.close()

        asyncio.run(run())

    office.bank.meanwhile = look
    await office.schedule(WEDNESDAY)
    assert open_transactions == [0]


async def test_a_tenant_without_the_module_is_left_alone(office: Office) -> None:
    await office.turn_on(await office.company(currency="HUF"))
    await office.set_module("disabled")
    assert await office.schedule(WEDNESDAY) == 0
    assert office.bank.requests == []


async def test_administrators_are_told_once(office: Office) -> None:
    await office.admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'notifications', 'enabled')",
        office.tenant_id,
    )
    await office.turn_on(await office.company("Kft", currency="HUF"))
    await office.schedule("2026-12-22T12:20")
    office.bank.down = True
    query = (
        "SELECT user_id, subject, body_text, link_entity FROM notifications.notification"
        " WHERE tenant_id = $1"
    )

    for hour in (10, 11):
        await office.schedule(f"2026-12-23T{hour}:20")
    assert await office.admin.fetch(query, office.tenant_id) == []
    for hour in (12, 13, 14):
        await office.schedule(f"2026-12-23T{hour}:20")

    (told,) = await office.admin.fetch(query, office.tenant_id)
    assert told["user_id"] == office.user_id
    assert told["subject"] == "Exchange rates are missing"
    assert told["link_entity"] == "exchange_rates.RateFetch"
    assert told["body_text"] == (
        "Kft: no MNB rates for 2026-12-23 (The bank cannot be reached)."
        " The last known rates, from 2026-12-22, are used until new ones arrive."
    )


async def test_a_company_from_before_the_module_gets_settings(office: Office) -> None:
    await office.company("First")  # builds the registries
    company_id = await office.admin.fetchval(
        "INSERT INTO core.company (tenant_id, name, company_name, currency)"
        " VALUES ($1, 'COMP-OLD', 'Old', 'HUF') RETURNING id",
        office.tenant_id,
    )
    await office.schedule(WEDNESDAY)
    settings = await office.settings({"id": str(company_id)})
    assert (settings["enabled"], settings["provider"]) == (False, "MNB")


async def test_a_new_choice_starts_over(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)

    response = await office.patch(SETTINGS, await office.settings(company), provider="ECB")
    assert (response.json()["status"], response.json()["latest_rate_date"]) == ("Waiting", None)
    assert await office.schedule(WEDNESDAY) == 1
    assert (await office.rates("EUR", "HUF"))[date(2026, 12, 23)][1] == "ECB (Mid)"
    assert utc(WEDNESDAY).date() == date(2026, 12, 23)


async def test_changing_the_bank_after_an_outage_fetches_at_once(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    office.bank.down = True
    for hour in range(12, 18):
        await office.schedule(f"2026-12-22T{hour}:20")
    assert await office.schedule("2026-12-22T17:25") == 0
    office.bank.down = False

    response = await office.patch(SETTINGS, await office.settings(company), provider="ECB")

    assert response.status_code == 200
    assert await office.schedule("2026-12-22T17:30") == 1
    assert (await office.settings(company))["status"] == "Up to date"


async def test_a_usual_currency_that_is_missing_is_a_warning(office: Office) -> None:
    company = await office.company(currency="EUR")
    await office.turn_on(company)
    text = office.bank.answers[ECB].decode()
    newest = text.index('<Cube time="2026-12-24">')
    dollar = text.index('<Cube currency="USD"', newest)
    end = text.index("/>", dollar) + 2
    office.bank.answers[ECB], whole = (text[:dollar] + text[end:]).encode(), text.encode()

    await office.schedule("2026-12-24T15:20")

    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Incomplete", "Some rates missing")
    # Next to it, but no reason to warn: what this bank never publishes.
    assert (settings["affected_currencies"], settings["unquoted_currencies"]) == ("USD", "XAF")
    assert max(await office.rates("CHF", "EUR")) == date(2026, 12, 24)
    assert max(await office.rates("USD", "EUR")) == date(2026, 12, 23)

    # It is asked for again until it is there.
    assert await office.schedule("2026-12-24T15:40") == 0
    office.bank.answers[ECB] = whole
    assert await office.schedule("2026-12-24T16:20") == 1
    settings = await office.settings(company)
    assert (settings["status"], settings["affected_currencies"]) == ("Up to date", None)


async def test_a_newly_activated_currency_gets_its_rate_the_same_day(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)
    before = len(await office.queued_jobs())
    pound = (
        await office.request("GET", f"resource/masterdata.Currency/{office.currencies['GBP']}")
    ).json()

    assert (await office.patch("masterdata.Currency", pound, active=True)).status_code == 200

    assert [job["handler"] for job in (await office.queued_jobs())[before:]] == [
        "exchange_rates.fetch_due"
    ]
    assert await office.schedule("2026-12-23T17:20") == 1
    assert await office.lookup("GBP", "HUF", "2026-12-23") == Decimal("438.55")
    assert await office.schedule("2026-12-23T18:20") == 0


async def test_an_implausible_change_waits_for_an_administrator(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule("2026-12-22T12:20")
    office.bank.correct(MNB, "366,98", "466,98")  # Wednesday's euro

    await office.schedule("2026-12-23T12:20")

    settings = await office.settings(company)
    assert (settings["status"], settings["problem"]) == ("Incomplete", "Implausible change")
    assert settings["affected_currencies"] == "EUR"
    run = (await office.runs())[-1]
    assert run["details"] == "EUR on 2026-12-23: 466.98, last rate 365.55"
    assert await office.lookup("EUR", "HUF", "2026-12-23") == Decimal("365.55")
    assert await office.lookup("USD", "HUF", "2026-12-23") == Decimal("343.45")

    refetched = await office.fetch_now(company, "2026-12-23T13:00")
    assert refetched["status"] == "Incomplete"
    accepted = await office.fetch_now(company, "2026-12-23T13:00", accept_changes=True)

    assert accepted["status"] == "Succeeded"
    assert (await office.settings(company))["status"] == "Up to date"
    assert await office.lookup("EUR", "HUF", "2026-12-23") == Decimal("466.98")
    # Accepted once is accepted.
    assert (await office.fetch_now(company, "2026-12-23T14:00"))["status"] == "Succeeded"


async def test_a_long_gap_is_filled(office: Office) -> None:
    """The last stored day is five weeks back; the fetch reaches back to it."""
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule(WEDNESDAY)
    assert "datefrom=2026-12-10" in office.bank.requests[-1].url  # the normal two weeks

    await office.schedule("2027-01-29T12:20")
    assert "datefrom=2026-12-23&datetill=2027-01-29" in office.bank.requests[-1].url
    await office.schedule("2027-06-30T12:20")
    assert "datefrom=2027-04-02" in office.bank.requests[-1].url  # 89 days at most


async def test_a_fetch_writes_many_rates_with_few_statements(office: Office) -> None:
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    statements: list[str] = []

    async def listen(connection: asyncpg.Connection) -> None:
        connection.add_query_logger(lambda record: statements.append(record.query))

    pool = await asyncpg.create_pool(
        admin_dsn(), min_size=1, max_size=2, statement_cache_size=0, init=listen
    )
    office.pool, previous = pool, office.pool
    try:
        await office.schedule(WEDNESDAY)
    finally:
        office.pool = previous
        await pool.close()
    assert (await office.runs())[0]["rates_added"] == 20
    assert sum("masterdata.currency_rate" in text for text in statements) <= 5
    assert sum("exchange_rates.fetched_rate" in text for text in statements) <= 6


@pytest.mark.parametrize("held_for", [0.7, 1.8])
async def test_a_person_never_loses_against_a_fetch(office: Office, held_for: float) -> None:
    """A person holds a rate the fetch wants to correct, and then needs another one.

    Whoever waits longer than a second is a deadlock victim; the fetch gives
    way before that and starts over.
    """
    company = await office.company(currency="HUF")
    await office.turn_on(company)
    await office.schedule("2026-12-22T12:20")
    office.bank.correct(MNB, "365,55", "365,95")
    office.bank.correct(MNB, "341,13", "341,53")
    change = (
        "UPDATE masterdata.currency_rate SET rate = 400, version = version + 1,"
        " modified_by = $4 WHERE tenant_id = $1 AND from_currency = $2 AND to_currency = $3"
        " AND rate_date = '2026-12-22'"
    )

    async def person() -> None:
        async with office.admin.transaction():
            for currency in ("EUR", "USD"):
                await office.admin.execute(
                    change,
                    office.tenant_id,
                    office.currencies[currency],
                    office.currencies["HUF"],
                    office.user_id,
                )
                await asyncio.sleep(held_for)

    await asyncio.gather(person(), office.schedule(WEDNESDAY))

    day = date(2026, 12, 22)
    assert (await office.rates("EUR", "HUF"))[day][0] == 400
    assert (await office.rates("USD", "HUF"))[day][0] == 400
    assert (await office.runs())[-1]["status"] == "Succeeded"


async def test_two_people_changing_settings_do_not_deadlock(office: Office) -> None:
    companies = [await office.company(name, currency="HUF") for name in ("A", "B", "C", "D")]
    for _ in range(3):
        responses = await asyncio.gather(
            *(
                office.request(
                    "PATCH",
                    f"resource/{SETTINGS}/{settings['id']}",
                    json={"version": settings["version"], "enabled": not settings["enabled"]},
                )
                for settings in [await office.settings(company) for company in companies]
            )
        )
        assert [response.status_code for response in responses] == [200] * 4
