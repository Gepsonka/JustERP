"""The schedule against a real database: what is asked, stored and reported."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import asyncpg
import pytest
from erp_core.modules.features import invalidate_feature_cache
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
    assert run["missing_currencies"] == "XAF"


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


async def test_a_conflict_that_appears_later_is_reported(office: Office) -> None:
    first = await office.company("First", currency="HUF")
    second = await office.company("Second", currency="EUR")
    await office.turn_on(first)
    await office.turn_on(second, provider="ECB")
    await office.admin.execute(
        "UPDATE core.company SET currency = 'HUF' WHERE id = $1::uuid", second["id"]
    )

    await office.schedule(WEDNESDAY)

    assert (await office.settings(first))["status"] == "Up to date"
    assert (await office.settings(second))["problem"] == "Conflicting settings"
    assert {source for _, source in (await office.rates("EUR", "HUF")).values()} == {"MNB (Mid)"}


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
    await office.admin.execute(
        "UPDATE meta.tenant_module SET state = 'disabled'"
        " WHERE tenant_id = $1 AND module = 'exchange_rates'",
        office.tenant_id,
    )
    invalidate_feature_cache()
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
