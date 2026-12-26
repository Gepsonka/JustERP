"""What the banks publish, read from recorded answers (no network)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from erp_exchange_rates.providers.base import ProviderError, RateQuery, Request
from erp_exchange_rates.providers.ecb import EuropeanCentralBank
from erp_exchange_rates.providers.mnb import HungarianNationalBank
from rates_helpers import recorded

ECB = EuropeanCentralBank()
MNB = HungarianNationalBank()
DECEMBER = RateQuery("Mid", date(2026, 12, 10), date(2026, 12, 25))


def test_ecb_days_and_quotes_are_read_exactly_as_published() -> None:
    days = ECB.fetch(DECEMBER, lambda _request: recorded("ecb_hist_90d.xml"))

    assert [day.day.day for day in days] == [14, 15, 16, 17, 18, 21, 22, 23, 24]
    newest = days[-1]
    assert newest.pivot == "EUR"
    assert len(newest.quotes) == 29
    assert str(newest.quotes["GBP"]) == "1 EUR = 0.83718 GBP"
    assert newest.quotes["HUF"].value == Decimal("365.58")


def test_ecb_leaves_out_days_outside_the_period() -> None:
    query = RateQuery("Mid", date(2026, 12, 19), date(2026, 12, 22))
    days = ECB.fetch(query, lambda _request: recorded("ecb_hist_90d.xml"))
    assert [day.day for day in days] == [date(2026, 12, 21), date(2026, 12, 22)]


def test_mnb_days_and_units_are_read_exactly_as_published() -> None:
    asked: list[Request] = []

    def send(request: Request) -> bytes:
        asked.append(request)
        return recorded("mnb_table.html")

    days = MNB.fetch(DECEMBER, send)

    assert [day.day for day in days] == [date(2026, 12, d) for d in (17, 18, 21, 22, 23)]
    newest = days[-1]
    assert newest.pivot == "HUF"
    # The values the bank's own web service gave for the same day.
    published = {code: str(newest.quotes[code]) for code in ("CHF", "EUR", "IDR", "JPY", "USD")}
    assert published == {
        "CHF": "1 CHF = 396.41 HUF",
        "EUR": "1 EUR = 366.98 HUF",
        "IDR": "100 IDR = 1.86 HUF",
        "JPY": "100 JPY = 212.28 HUF",
        "USD": "1 USD = 343.45 HUF",
    }
    # Currencies long gone from the table (and the forint itself) are no quotes.
    assert {"DEM", "HUF", "HRK"}.isdisjoint(newest.quotes)
    assert "datefrom=2026-12-10&datetill=2026-12-25" in asked[0].url


def test_mnb_period_without_rates_is_empty_not_an_error() -> None:
    query = RateQuery("Mid", date(2026, 12, 24), date(2026, 12, 26))
    assert MNB.fetch(query, lambda _request: recorded("mnb_table_empty.html")) == []


def test_mnb_days_nobody_asked_for_are_refused() -> None:
    query = RateQuery("Mid", date(2026, 12, 20), date(2026, 12, 25))
    with pytest.raises(ProviderError, match="not asked for") as refused:
        MNB.fetch(query, lambda _request: recorded("mnb_table.html"))
    assert refused.value.problem == "Unexpected answer"


@pytest.mark.parametrize(
    ("found", "put"),
    [
        ("366,98", "366,98x"),
        ("366,98", "-366,98"),
        ("366,98", "0"),
        ("366,98", "NaN"),
        ("2026. december 23., szerda", "2026. decembre 23., szerda"),
        ("2026. december 23., szerda", "2026. december 32., szerda"),
        ('<table class="pricetable"', '<table class="other"'),
        ('<th class="rotate">ATS</th>', ""),
        ('<th class="rotate">ATS</th>', '<th class="rotate">Schilling</th>'),
        ('<th class="rotate">ATS</th>', '<th class="rotate">EUR</th>'),
        ('<th class="rotate">1000</th>', '<th class="rotate">7</th>'),
    ],
)
def test_a_changed_mnb_page_is_refused_not_guessed(found: str, put: str) -> None:
    page = recorded("mnb_table.html").decode()
    assert found in page
    with pytest.raises(ProviderError) as refused:
        MNB.fetch(DECEMBER, lambda _request: page.replace(found, put, 1).encode())
    assert refused.value.problem == "Unexpected answer"


@pytest.mark.parametrize(
    ("found", "put"),
    [
        ('rate="1.0695"', 'rate="1,0695"'),
        ('rate="1.0695"', 'rate="-1"'),
        ('rate="1.0695"', 'rate="1e400"'),
        ('rate="1.0695"', ""),
        ('currency="USD"', 'currency="dollar"'),
        ('time="2026-12-24"', 'time="yesterday"'),
        ("</gesmes:Envelope>", ""),
    ],
)
def test_a_changed_ecb_file_is_refused_not_guessed(found: str, put: str) -> None:
    text = recorded("ecb_hist_90d.xml").decode()
    assert found in text
    with pytest.raises(ProviderError) as refused:
        ECB.fetch(DECEMBER, lambda _request: text.replace(found, put, 1).encode())
    assert refused.value.problem == "Unexpected answer"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_xml_with_a_document_type_is_refused(encoding: str) -> None:
    """No DTD, so no external entities and no expansion bombs, in any encoding."""
    attack = (
        f'<?xml version="1.0" encoding="{encoding}"?>'
        '<!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]>'
        "<x><Cube time='2026-12-24'><Cube currency='USD' rate='1.0'/></Cube>&a;</x>"
    ).encode(encoding)
    with pytest.raises(ProviderError, match="document type"):
        ECB.fetch(DECEMBER, lambda _request: attack)


def test_an_empty_ecb_file_is_an_error() -> None:
    with pytest.raises(ProviderError, match="no rates"):
        ECB.fetch(DECEMBER, lambda _request: b"<x/>")


def test_an_ecb_day_without_rates_is_an_error() -> None:
    text = recorded("ecb_hist_90d.xml").decode()
    newest = '<Cube time="2026-12-24">'
    with pytest.raises(ProviderError, match="no rates on 2026-12-25"):
        ECB.fetch(
            DECEMBER,
            lambda _request: text.replace(
                newest, f'<Cube time="2026-12-25"></Cube>{newest}'
            ).encode(),
        )


def test_a_flaw_in_an_old_ecb_day_does_not_stop_todays_rates() -> None:
    text = recorded("ecb_hist_90d.xml").decode()
    oldest = text.index('<Cube time="2026-12-14">')
    end = text.index("</Cube>", oldest)
    flawed = text[:oldest] + '<Cube time="2026-12-14">' + text[end:]
    query = RateQuery("Mid", date(2026, 12, 15), date(2026, 12, 24))
    assert ECB.fetch(query, lambda _request: flawed.encode())[-1].day == date(2026, 12, 24)
    with pytest.raises(ProviderError, match="no rates on 2026-12-14"):
        ECB.fetch(DECEMBER, lambda _request: flawed.encode())


def test_swapped_mnb_columns_are_noticed_by_their_names() -> None:
    page = recorded("mnb_table.html").decode()
    for found, put in ((">CHF<", ">???<"), (">EUR<", ">CHF<"), (">???<", ">EUR<")):
        page = page.replace(found, put, 1)
    with pytest.raises(ProviderError, match="EUR is called 'svájci frank'"):
        MNB.fetch(DECEMBER, lambda _request: page.encode())
