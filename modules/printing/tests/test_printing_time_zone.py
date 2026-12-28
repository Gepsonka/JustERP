"""Prints show the clock of whoever prints, though the worker makes them (issue #538)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from erp_printing.files import batch_pdf_key, pdf_key
from erp_printing.sandbox import build_environment, render_html
from printing_helpers import API, CUSTOMER, Shop, work

BUDAPEST = "Europe/Budapest"
KOLKATA = "Asia/Kolkata"
#: The first and the second half past two of the night in which Budapest sets the clocks back.
FIRST, SECOND = "2026-10-25T00:30:00+00:00", "2026-10-25T01:30:00+00:00"


@pytest.mark.parametrize(
    ("template", "zone", "locale", "shown"),
    [
        ("{{ at|format_datetime }}", BUDAPEST, None, "2026-10-25 02:30"),
        ("{{ at|format_datetime }}", KOLKATA, None, "2026-10-25 06:00"),
        ("{{ at|format_datetime }}", None, None, "2026-10-25 00:30"),
        ("{{ at|format_datetime }}", BUDAPEST, "hu", "2026. okt. 25., 2:30 (UTC+2)"),
        ("{{ at|format_datetime('%H:%M %z') }}", BUDAPEST, "hu", "02:30 +0200"),
        ("{{ at|format_time }}", KOLKATA, "hu", "6:00"),
        ("{{ at|format_time }}", KOLKATA, None, "06:00"),
        ("{{ at|format_date }}", "America/New_York", None, "2026-10-24"),
        ("{{ at|format_date }}", "America/New_York", "hu", "2026. okt. 24."),
        # A day and a time of day are nobody's point in time.
        ("{{ day|format_date }}", "America/New_York", "hu", "2026. okt. 25."),
        ("{{ day|format_date }}", "America/New_York", None, "2026-10-25"),
        ("{{ slot|format_time }}", KOLKATA, "hu", "14:07"),
        ("{{ now()|format_datetime('%z') }}", KOLKATA, "hu", "+0530"),
        ("{{ now().strftime('%z') }}", None, None, "+0000"),
    ],
)
def test_a_template_shows_the_clock_it_is_given(
    template: str, zone: str | None, locale: str | None, shown: str
) -> None:
    context = {"at": FIRST, "day": "2026-10-25", "slot": "14:07:00", "locale": locale}
    if zone is not None:
        context["time_zone"] = zone
    assert render_html(template, context) == shown


@pytest.mark.parametrize(
    ("template", "shown"),
    [
        # How the shipped footer was written before: a tenant may have it in a format.
        ("{{ at|format_datetime }} UTC", "2026-10-25 00:30 UTC"),
        ("{{ at|format_datetime }} (UTC), {{ time_zone }}", "2026-10-25 00:30 (UTC), UTC"),
        ("{{ at|format_datetime('%H:%M UTC') }}", "00:30 UTC"),
        ("<b>{{ at|format_time }}</b>&nbsp;UTC", "<b>00:30</b>&nbsp;UTC"),
        ("{{ now().strftime('%z') }} UTC", "+0000 UTC"),
        ("{{ at|format_datetime }} UTC+1", "2026-10-25 02:30 UTC+1"),
        ("{{ at|format_datetime }} OUTCOME", "2026-10-25 02:30 OUTCOME"),
    ],
)
def test_a_template_that_says_utc_prints_utc(template: str, shown: str) -> None:
    assert render_html(template, {"at": FIRST, "time_zone": BUDAPEST}) == shown


def test_a_value_that_is_no_text_is_shown_the_same_way() -> None:
    env = build_environment("en", BUDAPEST)
    moment = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    assert "2:30" in env.filters["format_datetime"](moment)
    assert "(UTC+1)" in env.filters["format_datetime"](moment)
    assert env.filters["format_time"](datetime(2026, 7, 1, 8, 5).time()) == "8:05\u202fAM"  # noqa: DTZ001


async def _customer_made_at(shop: Shop, moment: str) -> str:
    customer = await shop.customer(phone="555")
    await shop.db.execute(
        "UPDATE crm.customer SET created_at = $1 WHERE id = $2",
        datetime.fromisoformat(moment),
        customer["id"],
    )
    identifier: str = customer["id"]
    return identifier


async def _printed_batch(shop: Shop, answer: dict[str, Any]) -> str:
    assert await work(shop.tenant_id, answer["batch_id"], batch=True) == 1
    key = batch_pdf_key(shop.tenant_id, UUID(answer["batch_id"]))
    return (await shop.printed(key)).decode(errors="replace")


@pytest.mark.db
async def test_the_worker_prints_the_times_of_who_asked(shop: Shop) -> None:
    customer = await _customer_made_at(shop, SECOND)
    form = await shop.format(
        template="<p>made {{ doc.created_at|format_datetime('%H:%M %z') }}</p>"
        "<p>printed {{ now().strftime('%z') }}</p>"
    )

    async def ask(path: str, status: int, **body: Any) -> dict[str, Any]:
        answer: dict[str, Any] = await shop.call(
            shop.admin,
            "POST",
            f"{API}/{path}",
            status=status,
            json={"entity": CUSTOMER, **body},
            headers={"Time-Zone": KOLKATA},
        )
        return answer

    preview = await ask(f"formats/{form['id']}/preview", 200, document_id=customer)
    job = await ask(f"formats/{form['id']}/render", 202, document_id=customer)
    batch = await ask("batches/render", 202, document_ids=[customer], format_id=form["id"])
    assert await work(shop.tenant_id, job["job_id"]) == 1
    single = await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"])))
    for text in (
        preview["html"],
        single.decode(errors="replace"),
        await _printed_batch(shop, batch),
    ):
        assert "made 07:00 +0530" in text
        assert "printed +0530" in text


@pytest.mark.db
async def test_a_list_prints_its_times_too(shop: Shop) -> None:
    await _customer_made_at(shop, SECOND)
    answer = await shop.call(
        shop.admin,
        "POST",
        f"{API}/lists/render",
        status=202,
        json={"entity": CUSTOMER, "columns": ["name", "created_at"]},
        headers={"Time-Zone": BUDAPEST},
    )
    text = await _printed_batch(shop, answer)
    assert r"2026-10-25 02:30 \(UTC+1\)" in text  # as a PDF writes brackets
