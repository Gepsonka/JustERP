"""Attacks on the accounting routes and documents (``isolation_kit``, issue #458)."""

from __future__ import annotations

import itertools
from typing import Any

from isolation_kit import Attack, Call, Company, Prepared, Submittable

API = "/api/v1/accounting"
JOURNAL_ENTRY = "accounting.JournalEntry"

#: code -> (name, root type, account type); what the other modules post to.
CHART = {
    "bank": ("Bank", "Asset", "bank"),
    "receivable": ("Receivable", "Asset", "receivable"),
    "income": ("Income", "Income", "none"),
    "tax": ("Tax Payable", "Liability", "tax"),
    "payable": ("Payable", "Liability", "payable"),
    "expense": ("Expenses", "Expense", "none"),
    "equity": ("Retained Earnings", "Equity", "none"),
    "clearing": ("Payment Clearing", "Asset", "none"),
}


async def chart(c: Company) -> dict[str, str]:
    """The company's accounts, by the codes of :data:`CHART`."""
    ids = {}
    for code, (name, root_type, account_type) in CHART.items():
        account = await c.create(
            "accounting.Account",
            {
                "account_code": c.unique(code),
                "account_name": f"{name} {c.marker}",
                "root_type": root_type,
                "account_type": account_type,
                "is_group": False,
            },
        )
        ids[code] = account["id"]
    return ids


async def _year_numbers(_c: Company) -> itertools.count[int]:
    # Downwards: periods close in date order across years, so a year before
    # every other one can be closed while the later ones stay open.
    return itertools.count(2019, -1)


async def _fiscal_year(c: Company, number: int) -> str:
    year = await c.create(
        "accounting.FiscalYear",
        {
            "year_name": f"{c.marker}-{number}",
            "start_date": f"{number}-01-01",
            "end_date": f"{number}-12-31",
        },
    )
    return str(year["id"])


async def new_year(c: Company) -> tuple[str, int]:
    """A fiscal year of its own: closing it stops no other posting."""
    number = next(await c.once(_year_numbers))
    return await _fiscal_year(c, number), number


async def periods(c: Company, year: str) -> list[str]:
    made = await c.ok("POST", f"{API}/periods/generate", params={"fiscal_year": year})
    assert made, "the year has periods already"
    status = await c.ok("GET", f"{API}/years/{year}/status")
    return [str(period["id"]) for period in status["periods"]]


async def journal_entry(c: Company, posting_date: str = "2026-03-10") -> dict[str, Any]:
    """A balanced draft."""
    accounts = await c.once(chart)
    return await c.create(
        JOURNAL_ENTRY,
        {
            "posting_date": posting_date,
            "lines": [
                {"account": accounts["bank"], "debit": "100", "credit": "0"},
                {"account": accounts["income"], "debit": "0", "credit": "100"},
            ],
        },
    )


async def posted_year(c: Company) -> dict[str, str]:
    """The year the documents are posted in, with its periods and one entry."""
    year = await _fiscal_year(c, 2026)
    months = await periods(c, year)
    await c.act(JOURNAL_ENTRY, await journal_entry(c), "submit")
    return {"year": year, "march": months[2]}


async def _balance(c: Company) -> Prepared:
    await c.once(posted_year)
    accounts = await c.once(chart)
    return Prepared(
        ids={"account": accounts["bank"]},
        call=lambda i: Call(query={"account": i["account"]}),
    )


async def _drilldown(c: Company) -> Prepared:
    await c.once(posted_year)
    accounts = await c.once(chart)
    return Prepared(
        ids={"account": accounts["income"]},
        call=lambda i: Call(query={"account": i["account"]}),
    )


async def _of_the_year(c: Company) -> Prepared:
    year = await c.once(posted_year)
    return Prepared(
        ids={"fiscal_year": year["year"]},
        call=lambda i: Call(query={"fiscal_year": i["fiscal_year"]}),
    )


async def _of_a_period(c: Company) -> Prepared:
    year = await c.once(posted_year)
    return Prepared(
        ids={"fiscal_period": year["march"]},
        call=lambda i: Call(query={"fiscal_period": i["fiscal_period"]}),
    )


async def _generate(c: Company) -> Prepared:
    year, _number = await new_year(c)
    return Prepared(ids={"year": year}, call=lambda i: Call(query={"fiscal_year": i["year"]}))


async def _close_period(c: Company) -> Prepared:
    year, _number = await new_year(c)
    month = (await periods(c, year))[0]
    return Prepared(ids={"period": month}, call=lambda i: Call(path={"period_id": i["period"]}))


async def _reopen_period(c: Company) -> Prepared:
    year, _number = await new_year(c)
    month = (await periods(c, year))[0]
    await c.ok("POST", f"{API}/periods/{month}/close")
    return Prepared(ids={"period": month}, call=lambda i: Call(path={"period_id": i["period"]}))


async def _year_to_close(c: Company) -> str:
    """A year with a posted entry and every period closed."""
    year, number = await new_year(c)
    months = await periods(c, year)
    await c.act(JOURNAL_ENTRY, await journal_entry(c, f"{number}-02-01"), "submit")
    for month in months:
        await c.ok("POST", f"{API}/periods/{month}/close")
    return year


async def _close_year(c: Company) -> Prepared:
    year = await _year_to_close(c)
    retained = (await c.once(chart))["equity"]
    return Prepared(
        ids={"year": year, "retained": retained},
        call=lambda i: Call(
            path={"year_id": i["year"]},
            query={"retained_earnings_account": i["retained"]},
        ),
    )


async def _reopen_year(c: Company) -> Prepared:
    year = await _year_to_close(c)
    retained = (await c.once(chart))["equity"]
    closed = await c.ok(
        "POST", f"{API}/years/{year}/close", params={"retained_earnings_account": retained}
    )
    assert closed["closing_entry"], closed
    return Prepared(ids={"year": year}, call=lambda i: Call(path={"year_id": i["year"]}))


async def _year_status(c: Company) -> Prepared:
    year = await c.once(posted_year)
    return Prepared(ids={"year": year["year"]}, call=lambda i: Call(path={"year_id": i["year"]}))


_STATEMENTS = (
    f"{API}/statements/balance_sheet",
    f"{API}/statements/balance_sheet/export",
    f"{API}/statements/profit_loss",
    f"{API}/statements/profit_loss/export",
    f"{API}/statements/trial_balance",
    f"{API}/statements/trial_balance/export",
)

ROUTES = [
    Attack(f"GET {API}/balance", _balance),
    Attack(f"GET {API}/statements/drilldown", _drilldown),
    *[Attack(f"GET {path}", _of_the_year) for path in _STATEMENTS],
    *[Attack(f"GET {path}", _of_a_period) for path in _STATEMENTS],
    Attack(f"GET {API}/trial_balance", _of_the_year),
    Attack(f"POST {API}/periods/generate", _generate),
    Attack(f"POST {API}/periods/{{period_id}}/close", _close_period),
    Attack(f"POST {API}/periods/{{period_id}}/reopen", _reopen_period),
    Attack(f"POST {API}/years/{{year_id}}/close", _close_year),
    Attack(f"POST {API}/years/{{year_id}}/reopen", _reopen_year),
    Attack(f"GET {API}/years/{{year_id}}/status", _year_status),
]

DOCUMENTS = [Submittable(JOURNAL_ENTRY, journal_entry)]
