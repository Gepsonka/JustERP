"""The approval limit cannot be avoided (issue #426).

Every way the review found, or that resembles one: discount lines, another
currency, a wrong or missing exchange rate, a limit that changed, and
receiving or invoicing an order that never got its approval.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import engine_transaction_for
from erp_core.deps import RequestContext, TransactionContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.permissions import RIGHTS
from erp_core.sdk import submit_document
from erp_purchasing import approval
from erp_purchasing.api import RegistriesContext, _engine
from erp_purchasing.invoice_sources import InvoiceSourcesService
from fastapi import Depends
from purchasing_helpers import ADMIN_DSN, api_request, app_for
from test_purchasing_flow import (
    MAKE_RECEIPT,
    ORDER,
    RECEIPT,
    _approve,
    _seed_masters,
    _seed_order,
    _transition,
)

pytestmark = pytest.mark.db

MODULE_DIR = Path(__file__).resolve().parents[1]
SETTINGS = "/api/v1/settings/purchasing.PurchasingSettings"
OWN_ORDERS = "Own Orders 426"
MANAGER_ROLES = ("Purchase Manager", "Purchase User", "Stock Manager")


@pytest_asyncio.fixture
async def shop(purchasing_tenants: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The tenant's apps per role, one supplier and item, and an admin connection."""
    users = purchasing_tenants["users"]
    manager = app_for(users["manager"], MANAGER_ROLES)
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = purchasing_tenants["tenant_id"]
    try:
        yield {
            "tenant_id": tenant_id,
            "users": users,
            "admin": admin,
            "manager": manager,
            "director": app_for(users["director"], ("Director",)),
            "owner": app_for(users["admin"], ("Tenant Admin",)),
            "masters": await _seed_masters(manager, tag="LIM"),
        }
    finally:
        invalidate_feature_cache()
        for statement in (
            "DELETE FROM invoicing.invoice_settings WHERE tenant_id = $1",
            "DELETE FROM meta.customization WHERE tenant_id = $1",
            "DELETE FROM purchasing.purchasing_settings WHERE tenant_id = $1",
            "DELETE FROM masterdata.currency_rate WHERE tenant_id = $1",
            "DELETE FROM masterdata.currency WHERE tenant_id = $1",
        ):
            await admin.execute(statement, tenant_id)
        await admin.execute("DELETE FROM meta.permission WHERE role = $1", OWN_ORDERS)
        invalidate_all_cached()
        await admin.close()


def _line(shop: dict[str, Any], qty: str, rate: str, tax: str = "0") -> dict[str, Any]:
    return {"item": shop["masters"]["item"]["id"], "qty": qty, "rate": rate, "tax_rate": tax}


async def _order(shop: dict[str, Any], *lines: dict[str, Any], **values: Any) -> dict[str, Any]:
    return await _seed_order(shop["manager"], shop["masters"], lines=list(lines), **values)


async def _try_order(shop: dict[str, Any], *lines: dict[str, Any], **values: Any) -> Any:
    return await api_request(
        shop["manager"],
        "POST",
        f"/api/v1/resource/{ORDER}",
        json={
            "supplier": shop["masters"]["supplier"]["id"],
            "order_date": "2026-03-01",
            "lines": list(lines),
            **values,
        },
    )


async def _patch(shop: dict[str, Any], order: dict[str, Any], **values: Any) -> Any:
    return await api_request(
        shop["manager"],
        "PATCH",
        f"/api/v1/resource/{ORDER}/{order['id']}",
        json={"version": order["version"], "order_date": "2026-03-01", **values},
    )


async def _who_approves(shop: dict[str, Any], order: dict[str, Any]) -> str:
    """Send the order for approval, and have the manager try before the director."""
    sent = await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )
    assert sent.status_code == 200, sent.text
    version = sent.json()["version"]
    if (await _transition(shop["manager"], ORDER, order["id"], "Approve", version)).is_success:
        return "manager"
    approved = await _transition(
        shop["director"], ORDER, order["id"], "Approve (Director)", version
    )
    assert approved.status_code == 200, approved.text
    return "director"


async def _set_limit(shop: dict[str, Any], limit: str, **more: str) -> None:
    stored = await api_request(shop["owner"], "GET", SETTINGS)
    saved = await api_request(
        shop["owner"],
        "PATCH",
        SETTINGS,
        json={"version": stored.json()["version"], "approval_limit": limit, **more},
    )
    assert saved.status_code == 200, saved.text


async def _quote(shop: dict[str, Any], code: str, rate: str, day: str = "2026-01-01") -> None:
    """Enable Master data with one ``code`` to USD quote."""
    admin, tenant_id = shop["admin"], shop["tenant_id"]
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'masterdata', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )
    ids = {}
    for currency in (code, "USD"):
        found = await admin.fetchval(
            "SELECT id FROM masterdata.currency WHERE tenant_id = $1 AND code = $2",
            tenant_id,
            currency,
        )
        ids[currency] = found or await admin.fetchval(
            "INSERT INTO masterdata.currency"
            " (tenant_id, name, code, currency_name, decimal_places, rounding, active)"
            " VALUES ($1, $2, $2, $2, 2, 'half_up', true) RETURNING id",
            tenant_id,
            currency,
        )
    await admin.execute(
        "INSERT INTO masterdata.currency_rate"
        " (tenant_id, name, from_currency, to_currency, rate_date, rate)"
        " VALUES ($1, $2, $3, $4, $5::text::date, $6::text::numeric)",
        tenant_id,
        f"RATE-{uuid4().hex[:8]}",
        ids[code],
        ids["USD"],
        day,
        rate,
    )


# ---------------------------------------------------------------------------
# The value: positive lines only
# ---------------------------------------------------------------------------
async def test_a_negative_line_does_not_lower_the_approval(shop: dict[str, Any]) -> None:
    """The reported order: 1,000,000 of goods and a line of -950,000."""
    order = await _order(shop, _line(shop, "10", "100000"), _line(shop, "1", "-950000"))
    assert order["grand_total"] == "50000.00"
    assert order["approval_cents"] == 100_000_000
    assert await _who_approves(shop, order) == "director"


async def test_a_real_discount_stays_possible(shop: dict[str, Any]) -> None:
    order = await _order(shop, _line(shop, "10", "1000", "10"), _line(shop, "1", "-500", "10"))
    assert order["grand_total"] == "10450.00"
    assert order["approval_cents"] == 1_100_000
    assert await _who_approves(shop, order) == "manager"


async def test_tax_counts_and_a_later_edit_counts_again(shop: dict[str, Any]) -> None:
    order = await _order(shop, _line(shop, "1", "90000", "27"))
    assert order["approval_cents"] == 11_430_000
    lowered = await _patch(shop, order, lines=[_line(shop, "1", "90000")])
    assert lowered.json()["approval_cents"] == 9_000_000, lowered.text
    raised = await _patch(
        shop, lowered.json(), lines=[_line(shop, "1", "900000"), _line(shop, "1", "-850000")]
    )
    assert raised.json()["approval_cents"] == 90_000_000, raised.text
    assert await _who_approves(shop, raised.json()) == "director"


async def test_a_cleared_cell_changes_the_value(shop: dict[str, Any]) -> None:
    """``null`` in a row clears the cell (#446): the approval counts again, as on any edit."""
    order = await _order(shop, _line(shop, "1", "90000", "27"), _line(shop, "1", "50"))
    assert order["approval_cents"] == 11_435_000

    async def clear(line: int, cell: str) -> Any:
        rows = [{"id": row["id"]} for row in order["lines"]]
        rows[line][cell] = None
        return await _patch(shop, order, lines=rows)

    refused = await clear(0, "qty")
    assert refused.status_code == 400, refused.text
    for line, cell, cents in ((0, "tax_rate", 9_005_000), (1, "rate", 9_000_000)):
        cleared = await clear(line, cell)
        assert cleared.status_code == 200, cleared.text
        order = cleared.json()
        assert order["approval_cents"] == cents
        assert Decimal(order["grand_total"]) * 100 == cents
    sent = await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )
    order = sent.json()
    waiting = await clear(0, "rate")
    assert waiting.status_code == 403, waiting.text
    path = f"/api/v1/resource/{ORDER}/{order['id']}"
    stored = (await api_request(shop["manager"], "GET", path)).json()
    assert stored["approval_cents"] == 9_000_000


@pytest.mark.parametrize("field", ["approval_cents", "approval_limit_cents"])
async def test_nobody_enters_what_the_workflow_compares(shop: dict[str, Any], field: str) -> None:
    """Refused or overwritten, on create and on save."""
    line = _line(shop, "1", "200000")
    created = await _try_order(shop, line, **{field: 1})
    order = created.json() if created.is_success else await _order(shop, line)
    changed = await _patch(shop, order, **{field: 10**12})
    if changed.is_success:
        order = changed.json()
    assert (order["approval_cents"], order["approval_limit_cents"]) == (20_000_000, 10_000_000)


@pytest.mark.parametrize(
    ("total", "cents"),
    [("21474836.48", 2_147_483_648), ("9000000000000", 900_000_000_000_000)],
)
async def test_large_orders_are_saved(shop: dict[str, Any], total: str, cents: int) -> None:
    """Above 21,474,836.47 the value did not fit its column: a 500."""
    order = await _order(shop, _line(shop, "1", total))
    assert order["approval_cents"] == cents
    assert await _who_approves(shop, order) == "director"


async def test_a_value_beyond_every_integer_needs_the_director(shop: dict[str, Any]) -> None:
    order = await _order(shop, _line(shop, "1000000000", "1000000000000"))
    assert order["approval_cents"] == 2**53 - 1
    assert await _who_approves(shop, order) == "director"


# ---------------------------------------------------------------------------
# The limit: set by the company
# ---------------------------------------------------------------------------
async def test_the_company_sets_the_limit(shop: dict[str, Any]) -> None:
    await _set_limit(shop, "500")
    assert await _who_approves(shop, await _order(shop, _line(shop, "1", "500"))) == "manager"
    assert await _who_approves(shop, await _order(shop, _line(shop, "1", "500.01"))) == "director"


async def test_a_new_limit_leaves_approved_and_deleted_orders_alone(
    shop: dict[str, Any],
) -> None:
    approved = await _approve(shop["manager"], await _order(shop, _line(shop, "1", "900")))
    deleted = await _order(shop, _line(shop, "1", "900"))
    await shop["admin"].execute(
        "UPDATE purchasing.purchase_order SET deleted_at = now() WHERE id = $1",
        UUID(deleted["id"]),
    )
    query = (
        "SELECT id, approval_limit_cents, version, modified_at FROM purchasing.purchase_order"
        " WHERE id = ANY($1::uuid[]) ORDER BY id"
    )
    ids = [UUID(approved["id"]), UUID(deleted["id"])]
    before = await shop["admin"].fetch(query, ids)
    await _set_limit(shop, "500")
    assert len(before) == 2
    assert await shop["admin"].fetch(query, ids) == before


async def test_a_lower_limit_applies_to_orders_already_waiting(shop: dict[str, Any]) -> None:
    order = await _order(shop, _line(shop, "1", "900"))
    sent = await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )
    await _set_limit(shop, "500")
    current = (await api_request(shop["director"], "GET", f"/api/v1/resource/{ORDER}")).json()
    [waiting] = current["items"]
    assert waiting["version"] > sent.json()["version"]
    refused = await _transition(shop["manager"], ORDER, order["id"], "Approve", waiting["version"])
    assert refused.status_code == 400, refused.text
    approved = await _transition(
        shop["director"], ORDER, order["id"], "Approve (Director)", waiting["version"]
    )
    assert approved.status_code == 200, approved.text


@pytest.mark.parametrize(
    "stale",
    ["approval_cents = 1", "approval_limit_cents = 10000000000", "approval_cents = NULL"],
)
async def test_an_approval_by_outdated_numbers_is_refused(shop: dict[str, Any], stale: str) -> None:
    """The stored numbers were written past the hooks, or raced with a new limit."""
    order = await _order(shop, _line(shop, "1", "200000"))
    sent = await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )
    await shop["admin"].execute(
        f"UPDATE purchasing.purchase_order SET {stale} WHERE id = $1",  # noqa: S608 fixed list
        UUID(order["id"]),
    )
    for app, action in ((shop["manager"], "Approve"), (shop["director"], "Approve (Director)")):
        refused = await _transition(app, ORDER, order["id"], action, sent.json()["version"])
        assert refused.status_code == 400, refused.text


async def test_whoever_approves_cannot_raise_the_limit(shop: dict[str, Any]) -> None:
    for app in (shop["manager"], shop["director"]):
        refused = await api_request(
            app, "PATCH", SETTINGS, json={"version": 1, "approval_limit": "999999999"}
        )
        assert refused.status_code == 403, refused.text
    for field, value in (
        ("approval_limit", "-1"),
        ("approval_limit", "1000000000001"),
        ("approval_limit", "5000.005"),
        ("rate_tolerance_percent", "-1"),
        ("rate_tolerance_percent", "51"),
    ):
        stored = await api_request(shop["owner"], "GET", SETTINGS)
        refused = await api_request(
            shop["owner"],
            "PATCH",
            SETTINGS,
            json={"version": stored.json()["version"], field: value},
        )
        assert refused.status_code == 400, refused.text


# ---------------------------------------------------------------------------
# The currency
# ---------------------------------------------------------------------------
async def test_the_value_is_compared_in_the_base_currency(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "1.2")
    await _quote(shop, "HUF", "0.0025")
    euro = await _order(shop, _line(shop, "1", "90000"), currency_code="eur")
    assert (euro["currency_code"], euro["exchange_rate"]) == ("EUR", "1.200000")
    assert euro["approval_cents"] == 10_800_000
    assert await _who_approves(shop, euro) == "director"
    forint = await _order(shop, _line(shop, "1", "1000000"), currency_code="HUF")
    assert forint["approval_cents"] == 250_000
    assert await _who_approves(shop, forint) == "manager"


async def test_an_emptied_rate_and_currency_are_looked_up_again(shop: dict[str, Any]) -> None:
    """The hooks fill what the person emptied on purpose; a date stays empty (#449)."""
    await _quote(shop, "EUR", "1.2")
    line = _line(shop, "1", "90000")
    order = await _order(
        shop, line, currency_code="EUR", exchange_rate="1.19", required_by_date="2026-03-01"
    )
    changed = await _patch(shop, order, exchange_rate=None, required_by_date=None)
    assert changed.status_code == 200, changed.text
    order = changed.json()
    assert (order["exchange_rate"], order["required_by_date"]) == ("1.200000", None)
    changed = await _patch(shop, order, currency_code=None)
    assert changed.status_code == 200, changed.text
    assert (changed.json()["currency_code"], changed.json()["exchange_rate"]) == ("USD", None)


async def test_an_order_names_the_base_currency_unless_it_says_otherwise(
    shop: dict[str, Any],
) -> None:
    order = await _order(shop, _line(shop, "1", "5"))
    assert (order["currency_code"], order["exchange_rate"]) == ("USD", None)
    entered = await _order(shop, _line(shop, "1", "200000"), exchange_rate="0.0001")
    assert entered["approval_cents"] == 20_000_000
    for code in ("EURO", "12", "e1r"):
        assert (
            await _try_order(shop, _line(shop, "1", "5"), currency_code=code)
        ).status_code == 400


async def test_a_new_order_is_in_the_base_currency_of_the_company(shop: dict[str, Any]) -> None:
    """Not in the currency the metadata names as the default."""
    await _set_base(shop, "HUF")
    order = await _order(shop, _line(shop, "1", "5"))
    assert (order["currency_code"], order["exchange_rate"]) == ("HUF", None)


async def test_a_missing_rate_is_refused(shop: dict[str, Any]) -> None:
    refused = await _try_order(shop, _line(shop, "1", "5"), currency_code="EUR")
    assert refused.status_code == 400, refused.text
    assert "no EUR to USD exchange rate" in refused.json()["detail"]
    order = await _order(shop, _line(shop, "1", "5"))
    switched = await _patch(shop, order, currency_code="EUR")
    assert switched.status_code == 400, switched.text


@pytest.mark.parametrize("rate", ["0", "-1.2", "0.000001", "1.07", "1.33", "1200"])
async def test_an_implausible_rate_is_refused(shop: dict[str, Any], rate: str) -> None:
    await _quote(shop, "EUR", "1.2")
    line = _line(shop, "1", "90000")
    refused = await _try_order(shop, line, currency_code="EUR", exchange_rate=rate)
    assert refused.status_code == 400, refused.text
    order = await _order(shop, line, currency_code="EUR", exchange_rate="1.19")
    # The supplier's rate stays, but it does not lower the value.
    assert (order["exchange_rate"], order["approval_cents"]) == ("1.19", 10_800_000)
    changed = await _patch(shop, order, exchange_rate=rate)
    assert changed.status_code == 400, changed.text


async def test_the_company_sets_the_tolerance(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "1.0")
    line, euro = _line(shop, "1", "100"), {"currency_code": "EUR"}
    await _set_limit(shop, "100000", rate_tolerance_percent="2.5")
    assert (await _try_order(shop, line, **euro, exchange_rate="0.975")).status_code == 201
    refused = await _try_order(shop, line, **euro, exchange_rate="0.974")
    assert refused.status_code == 400, refused.text
    assert "more than 2.5% away" in refused.json()["detail"]
    await _set_limit(shop, "100000", rate_tolerance_percent="0")
    assert (await _try_order(shop, line, **euro, exchange_rate="1.0001")).status_code == 400
    assert (await _try_order(shop, line, **euro)).status_code == 201


async def test_the_order_date_does_not_choose_the_rate(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "0.1", day="2001-01-01")
    await _quote(shop, "EUR", "1.2", day="2026-01-01")
    order = await _order(
        shop, _line(shop, "1", "90000"), currency_code="EUR", order_date="2001-06-01"
    )
    assert order["approval_cents"] == 10_800_000


async def test_a_rate_nobody_can_check_needs_the_director(shop: dict[str, Any]) -> None:
    """Without Master data the buyer's rate stands alone, however small the order."""
    order = await _order(shop, _line(shop, "1", "100"), currency_code="EUR", exchange_rate="0.0001")
    assert order["approval_limit_cents"] == -1
    await _set_limit(shop, "500000")  # a new limit does not make the rate checked
    again = await api_request(shop["manager"], "GET", f"/api/v1/resource/{ORDER}/{order['id']}")
    assert again.json()["approval_limit_cents"] == -1
    assert await _who_approves(shop, again.json()) == "director"


async def test_an_amendment_takes_the_latest_rate(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "1.0")
    order = await _order(shop, _line(shop, "1", "90000"), currency_code="EUR")
    approved = await _approve(shop["manager"], order)
    cancelled = await _transition(
        shop["manager"], ORDER, order["id"], "Cancel", approved["version"]
    )
    await _quote(shop, "EUR", "1.5", day="2026-02-01")
    amended = await _transition(
        shop["manager"], ORDER, order["id"], "amend", cancelled.json()["version"]
    )
    assert amended.status_code == 200, amended.text
    assert (amended.json()["currency_code"], amended.json()["approval_cents"]) == (
        "EUR",
        13_500_000,
    )


# ---------------------------------------------------------------------------
# The rate, the base currency or the limit changed after the last save
# ---------------------------------------------------------------------------
async def _send(shop: dict[str, Any], order: dict[str, Any]) -> Any:
    return await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )


async def _set_base(shop: dict[str, Any], currency: str) -> None:
    admin, tenant_id = shop["admin"], shop["tenant_id"]
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'invoicing', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )
    invalidate_feature_cache()
    await admin.execute(
        "INSERT INTO invoicing.invoice_settings (tenant_id, name, base_currency)"
        " VALUES ($1, 'Settings', $2)",
        tenant_id,
        currency,
    )


#: Decimal places and what the default limit of 100,000 USD is worth, per currency.
CURRENCIES = {
    "HUF": (2, "0.0025", 40_000_000),
    "EUR": (2, "1.25", 80_000),
    "JPY": (0, "0.0064", 15_625_000),
    "KWD": (3, "3.2", 31_250),
}


@pytest.mark.parametrize("converted", [False, True], ids=["base", "converted"])
@pytest.mark.parametrize("code", CURRENCIES)
async def test_the_limit_holds_to_the_smallest_unit(
    shop: dict[str, Any], code: str, converted: bool
) -> None:
    """At the limit and one unit below, the manager approves; one above, the Director.

    The first line is 8.52 units: 9 rounded, and 5 tax on that. Tax on the
    unrounded line would be 4, and two decimals would be wrong for JPY and KWD.
    """
    places, quote, limit = CURRENCIES[code]
    await _quote(shop, code, quote)
    await shop["admin"].execute(
        "UPDATE masterdata.currency SET decimal_places = $3 WHERE tenant_id = $1 AND code = $2",
        shop["tenant_id"],
        code,
        places,
    )
    if not converted:
        await _set_base(shop, code)
        limit = 100_000
    unit = Decimal(1).scaleb(-places)
    for units, approver in ((-1, "manager"), (0, "manager"), (1, "director")):
        amount = limit + units * unit
        lines = [
            _line(shop, "1", str(Decimal("8.52") * unit), "50"),
            _line(shop, "1", str(amount - 14 * unit)),
        ]
        order = await _order(shop, *lines, currency_code=code)
        assert Decimal(order["grand_total"]) == amount
        assert await _who_approves(shop, order) == approver
        # A discount lowers what the order costs, not who approves it.
        less = _line(shop, "1", str(-100 * unit), "27")
        discounted = await _order(shop, *lines, less, currency_code=code)
        assert Decimal(discounted["grand_total"]) == amount - 127 * unit
        assert discounted["approval_cents"] == order["approval_cents"]
        assert await _who_approves(shop, discounted) == approver


#: What each refusal says, from the module's catalog.
MESSAGES = json.loads((MODULE_DIR / "src/erp_purchasing/i18n/en.json").read_text("utf-8"))


def _refused(response: Any, code: str) -> None:
    """Refused with this message, and without blaming a field the form does not show."""
    assert response.status_code == 400, response.text
    if code.startswith("approval_"):
        assert not response.json().get("errors"), response.text
    start = MESSAGES[f"purchasing.error.{code}"].split("{")[0]
    assert response.json()["detail"].startswith(start), response.text


async def test_a_quote_corrected_while_the_order_waits(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "0.11")
    order = await _order(shop, _line(shop, "1", "900000"), currency_code="EUR")
    assert order["approval_cents"] == 9_900_000
    sent = await _send(shop, order)
    await _quote(shop, "EUR", "1.1", day="2026-02-01")
    approve = await _transition(
        shop["manager"], ORDER, order["id"], "Approve", sent.json()["version"]
    )
    _refused(approve, "approval_outdated")
    assert "Reject an order that already waits" in approve.json()["detail"]


async def test_a_quote_within_the_tolerance_can_still_pass_the_limit(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "1.0")
    order = await _order(shop, _line(shop, "1", "95000"), currency_code="EUR")
    sent = await _send(shop, order)
    await _quote(shop, "EUR", "1.04", day="2026-02-01")
    version = sent.json()["version"]
    await _quote(shop, "EUR", "1.09", day="2026-02-02")
    _refused(
        await _transition(shop["manager"], ORDER, order["id"], "Approve", version),
        "approval_outdated",
    )
    await _quote(shop, "EUR", "1.05", day="2026-02-03")
    approved = await _transition(shop["manager"], ORDER, order["id"], "Approve", version)
    assert approved.status_code == 200, approved.text


async def test_an_old_draft_is_caught_when_it_is_sent(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "0.5")
    order = await _order(shop, _line(shop, "1", "190000"), currency_code="EUR")
    await _quote(shop, "EUR", "1.1", day="2026-02-01")
    _refused(await _send(shop, order), "approval_outdated")
    saved = await _patch(shop, order, exchange_rate="1.1")
    assert saved.json()["approval_cents"] == 20_900_000, saved.text
    assert await _who_approves(shop, saved.json()) == "director"


async def test_a_changed_base_currency_outdates_the_order(shop: dict[str, Any]) -> None:
    await _quote(shop, "EUR", "1.1")
    waiting = await _order(shop, _line(shop, "1", "90000"), currency_code="EUR")
    draft = await _order(shop, _line(shop, "1", "90000"), currency_code="EUR")
    sent = await _send(shop, waiting)
    await _set_base(shop, "HUF")
    _refused(
        await _transition(shop["manager"], ORDER, waiting["id"], "Approve", sent.json()["version"]),
        "approval_outdated",
    )
    _refused(await _send(shop, draft), "approval_outdated")


async def test_a_rate_against_another_base_currency_does_not_count(shop: dict[str, Any]) -> None:
    """Also when the order is worth less now: its rate means nothing any more."""
    await _quote(shop, "EUR", "1.1")
    order = await _order(shop, _line(shop, "1", "1000"), currency_code="EUR")
    await _set_base(shop, "EUR")
    _refused(await _send(shop, order), "approval_outdated")


async def test_an_order_submitted_past_its_workflow_is_checked_too(shop: dict[str, Any]) -> None:
    """The check under the row lock, which no step before it can replace."""
    manager = shop["manager"]

    @manager.post("/past-the-workflow/{order_id}")
    async def _submit(
        order_id: UUID,
        version: int,
        ctx: Annotated[RequestContext, Depends(get_request_context)],
        tx: TransactionContext,
        registries: RegistriesContext,
    ) -> dict[str, Any]:
        engine = _engine(ctx, tx, registries)
        return await submit_document(
            engine, ORDER, order_id, {"version": version}, skip_workflow="test of the check"
        )

    await _quote(shop, "EUR", "0.5")
    current, outdated = [
        await _order(shop, _line(shop, "1", rate), currency_code="EUR")
        for rate in ("100", "190000")
    ]
    await _quote(shop, "EUR", "0.54", day="2026-02-01")
    accepted, refused = [
        await api_request(
            manager,
            "POST",
            f"/past-the-workflow/{order['id']}",
            params={"version": order["version"]},
        )
        for order in (current, outdated)
    ]
    assert accepted.is_success, accepted.text
    _refused(refused, "approval_outdated")


@pytest.mark.parametrize("currency", ["USD", "EUR"])
async def test_an_amendment_keeps_no_rate_nobody_checked(
    shop: dict[str, Any], currency: str
) -> None:
    """The original's rate was stated against the base currency of that time."""
    rate = {} if currency == "USD" else {"exchange_rate": "1.1"}
    order = await _order(shop, _line(shop, "1", "100"), currency_code=currency, **rate)
    assert await _who_approves(shop, order) == ("manager" if currency == "USD" else "director")
    path = f"/api/v1/resource/{ORDER}/{order['id']}"
    approved = (await api_request(shop["manager"], "GET", path)).json()
    cancelled = await _transition(
        shop["manager"], ORDER, order["id"], "Cancel", approved["version"]
    )
    await _set_base(shop, "HUF")
    amended = await _transition(
        shop["manager"], ORDER, order["id"], "amend", cancelled.json()["version"]
    )
    assert amended.status_code == 200, amended.text
    draft = amended.json()
    assert (draft["currency_code"], draft["exchange_rate"], draft["approval_cents"]) == (
        currency,
        None,
        None,
    )
    _refused(await _send(shop, draft), "missing_exchange_rate")
    _refused(await _patch(shop, draft), "missing_exchange_rate")
    entered = await _patch(shop, draft, exchange_rate="400")
    assert entered.json()["approval_cents"] == 4_000_000, entered.text
    assert await _who_approves(shop, entered.json()) == "director"


async def test_an_order_from_before_the_limit_says_what_to_do(shop: dict[str, Any]) -> None:
    waiting = await _order(shop, _line(shop, "1", "900"))
    draft = await _order(shop, _line(shop, "1", "900"))
    version = (await _send(shop, waiting)).json()["version"]
    await shop["admin"].execute(
        "UPDATE purchasing.purchase_order SET approval_limit_cents = NULL WHERE tenant_id = $1",
        shop["tenant_id"],
    )
    for app, action in ((shop["manager"], "Approve"), (shop["director"], "Approve (Director)")):
        refused = await _transition(app, ORDER, waiting["id"], action, version)
        _refused(refused, "approval_limit_missing")
        assert "saves the Purchasing Settings" in refused.json()["detail"]
    _refused(await _send(shop, draft), "approval_limit_missing")
    # Both ways out work: saving the settings, even unchanged, and saving the order.
    saved = await _patch(shop, draft)
    assert await _who_approves(shop, saved.json()) == "manager"
    await _set_limit(shop, "100000")
    path = f"/api/v1/resource/{ORDER}/{waiting['id']}"
    current = (await api_request(shop["manager"], "GET", path)).json()
    approved = await _transition(
        shop["manager"], ORDER, waiting["id"], "Approve", current["version"]
    )
    assert approved.status_code == 200, approved.text


# ---------------------------------------------------------------------------
# After the approval: only approved orders are received and invoiced
# ---------------------------------------------------------------------------
async def _receipt(shop: dict[str, Any], order: dict[str, Any], **line: str) -> dict[str, Any]:
    """A receipt drafted by hand for one unit of the order's first line."""
    made = await api_request(
        shop["manager"],
        "POST",
        f"/api/v1/resource/{RECEIPT}",
        json={
            "supplier": shop["masters"]["supplier"]["id"],
            "purchase_order": order["id"],
            "posting_date": "2026-03-05",
            "warehouse": shop["masters"]["warehouse"]["id"],
            "lines": [
                {
                    "item": shop["masters"]["item"]["id"],
                    "qty": "1",
                    "purchase_order_line": order["lines"][0]["id"],
                    **line,
                }
            ],
        },
    )
    assert made.status_code == 201, made.text
    draft: dict[str, Any] = made.json()
    return draft


async def test_a_receipt_keeps_the_price_of_the_order(shop: dict[str, Any]) -> None:
    """An invoice bills the receipt's price, so it may not differ from the approved one."""
    order = await _approve(shop["manager"], await _order(shop, _line(shop, "10", "1.5")))
    for price in ("100000", "1", "0"):
        receipt = await _receipt(shop, order, rate=price)
        refused = await _transition(shop["manager"], RECEIPT, receipt["id"], "submit", 1)
        _refused(refused, "receipt_price")
        assert "line 1" in refused.json()["detail"]
        assert "the price on the order, 1.5" in refused.json()["detail"]
    for same in ({}, {"rate": "1.50"}):
        receipt = await _receipt(shop, order, **same)
        accepted = await _transition(shop["manager"], RECEIPT, receipt["id"], "submit", 1)
        assert accepted.status_code == 200, accepted.text


async def test_a_company_stage_after_the_approval_counts_as_approved(
    shop: dict[str, Any],
) -> None:
    admin, tenant_id = shop["admin"], shop["tenant_id"]
    workflow = json.loads(
        await admin.fetchval("SELECT definition FROM meta.workflow WHERE entity_key = $1", ORDER)
    )
    workflow["states"].append({"name": "Sent", "docstatus": 1})
    workflow["transitions"] += [
        {"name": "Send", "from": "Approved", "to": "Sent", "roles": ["Purchase Manager"]},
        {"name": "Recall", "from": "Sent", "to": "Approved", "roles": ["Purchase Manager"]},
    ]
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'workflow', $3::jsonb)",
        tenant_id,
        ORDER,
        json.dumps(workflow),
    )
    order = await _approve(shop["manager"], await _order(shop, _line(shop, "2", "5")))
    sent = await _transition(shop["manager"], ORDER, order["id"], "Send", order["version"])
    assert sent.json()["workflow_state"] == "Sent", sent.text
    receipt = await _receipt(shop, order)
    submitted = await _transition(shop["manager"], RECEIPT, receipt["id"], "submit", 1)
    assert submitted.status_code == 200, submitted.text
    made = await api_request(
        shop["manager"],
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": shop["masters"]["warehouse"]["id"]},
    )
    assert made.is_success, made.text
    async with engine_transaction_for(
        user_id=str(shop["users"]["admin"]["user_id"]),
        tenant_id=str(tenant_id),
        principal_type="user",
    ) as tx:
        headers = await InvoiceSourcesService().headers(
            tx.connection, tenant_id=tenant_id, level="order", ids=[order["id"]]
        )
    assert headers[UUID(order["id"])].docstatus == 1


@pytest.mark.parametrize("problem", [None, "broken"])
async def test_a_submitted_state_reached_without_approval_does_not_count(
    monkeypatch: pytest.MonkeyPatch, problem: str | None
) -> None:
    """The ceiling refuses such a workflow; this holds even if one got through."""
    steps = [("Draft", "Approved"), ("Approved", "Sent"), ("Draft", "Rushed"), ("Rushed", "Late")]
    workflow = {
        "initial_state": "Draft",
        "states": [
            {"name": name, "docstatus": int(name != "Draft")}
            for name in ("Draft", "Approved", "Sent", "Rushed", "Late")
        ],
        "transitions": [{"from": start, "to": end} for start, end in steps],
    }

    async def compiled(*_: Any, **__: Any) -> tuple[Any, str]:
        return SimpleNamespace(workflow=workflow, workflow_problem=problem), "etag"

    monkeypatch.setattr(approval, "get_compiled_entity", compiled)
    states = await approval.approved_states(object(), tenant_id=uuid4())
    assert states == ({"Approved", "Sent"} if problem is None else {"Approved"})


async def _never_approved(shop: dict[str, Any], state: str | None) -> dict[str, Any]:
    order = await _order(shop, _line(shop, "10", "100000"))
    await shop["admin"].execute(
        "UPDATE purchasing.purchase_order SET docstatus = 1, workflow_state = $2 WHERE id = $1",
        UUID(order["id"]),
        state,
    )
    return order


@pytest.mark.parametrize("state", ["Draft", "Pending Approval", "Rejected", None])
async def test_an_unapproved_order_cannot_be_received(
    shop: dict[str, Any], state: str | None
) -> None:
    order = await _never_approved(shop, state)
    warehouse = shop["masters"]["warehouse"]["id"]
    made = await api_request(
        shop["manager"], "POST", MAKE_RECEIPT.format(id=order["id"]), json={"warehouse": warehouse}
    )
    assert made.status_code == 400, made.text
    by_hand = {
        "supplier": shop["masters"]["supplier"]["id"],
        "purchase_order": order["id"],
        "posting_date": "2026-03-05",
        "warehouse": warehouse,
        "lines": [
            {
                "item": shop["masters"]["item"]["id"],
                "qty": "10",
                "purchase_order_line": order["lines"][0]["id"],
            }
        ],
    }
    for app in (shop["manager"], shop["owner"]):
        receipt = await api_request(app, "POST", f"/api/v1/resource/{RECEIPT}", json=by_hand)
        if receipt.status_code != 201:
            continue
        submitted = await _transition(app, RECEIPT, receipt.json()["id"], "submit", 1)
        assert submitted.status_code == 400, submitted.text
        assert "not approved" in submitted.text
    received = await shop["admin"].fetchval(
        "SELECT count(*) FROM inventory.stock_entry WHERE tenant_id = $1", shop["tenant_id"]
    )
    assert received == 0


async def test_a_receipt_waits_for_an_order_being_cancelled(shop: dict[str, Any]) -> None:
    """The order is locked before it is judged, so a cancel in progress counts."""
    order = await _approve(shop["manager"], await _order(shop, _line(shop, "1", "5")))
    made = await api_request(
        shop["manager"],
        "POST",
        MAKE_RECEIPT.format(id=order["id"]),
        json={"warehouse": shop["masters"]["warehouse"]["id"]},
    )
    receipt = made.json()["receipt"]["id"]
    async with shop["admin"].transaction():
        await shop["admin"].execute(
            "UPDATE purchasing.purchase_order SET docstatus = 2, workflow_state = 'Cancelled'"
            " WHERE id = $1",
            UUID(order["id"]),
        )
        submit = asyncio.create_task(_transition(shop["manager"], RECEIPT, receipt, "submit", 1))
        await _until_blocked(shop["admin"])
        assert not submit.done()
    submitted = await asyncio.wait_for(submit, timeout=30)
    assert submitted.status_code == 400, submitted.text
    assert "not approved" in submitted.text


async def _until_blocked(admin: asyncpg.Connection) -> None:
    """Wait until another session waits for a lock this one holds."""
    for _ in range(200):
        if await admin.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
            " WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        ):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("nothing waits for the order")


async def test_an_unapproved_order_reads_as_not_submitted_to_invoicing(
    shop: dict[str, Any],
) -> None:
    skipped = await _never_approved(shop, "Draft")
    approved = await _approve(shop["manager"], await _order(shop, _line(shop, "1", "5")))
    member = shop["users"]["admin"]
    async with engine_transaction_for(
        user_id=str(member["user_id"]), tenant_id=str(shop["tenant_id"]), principal_type="user"
    ) as tx:
        headers = await InvoiceSourcesService().headers(
            tx.connection,
            tenant_id=shop["tenant_id"],
            level="order",
            ids=[skipped["id"], approved["id"]],
        )
    assert headers[UUID(skipped["id"])].docstatus == 0
    assert headers[UUID(approved["id"])].docstatus == 1


# ---------------------------------------------------------------------------
# Split purchases, and the way back from Rejected
# ---------------------------------------------------------------------------
async def _related(app: Any, order: dict[str, Any]) -> Any:
    return await api_request(app, "GET", f"/api/v1/purchasing/orders/{order['id']}/related")


async def test_the_approver_sees_what_else_goes_to_the_supplier(shop: dict[str, Any]) -> None:
    """Waiting and approved orders count; drafts, rejected and cancelled ones do not go out."""
    manager = shop["manager"]
    judged, waiting, approved, rejected, cancelled, _draft, old = [
        await _order(shop, _line(shop, "1", rate))
        for rate in ("1", "90000.5", "20", "300", "4000", "50000", "600000")
    ]
    other = await api_request(
        manager,
        "POST",
        "/api/v1/resource/purchasing.Supplier",
        json={"supplier_name": "Another Supply"},
    )
    elsewhere = await _order(shop, _line(shop, "1", "7"), supplier=other.json()["id"])
    for order in (judged, waiting, elsewhere):
        await _send(shop, order)
    for order in (approved, cancelled, old):
        assert await _who_approves(shop, order) == ("director" if order is old else "manager")
    sent = await _send(shop, rejected)
    await _transition(
        manager, ORDER, rejected["id"], "Reject", sent.json()["version"], comment="no"
    )
    path = f"/api/v1/resource/{ORDER}/{cancelled['id']}"
    version = (await api_request(manager, "GET", path)).json()["version"]
    assert (await _transition(manager, ORDER, cancelled["id"], "Cancel", version)).is_success
    await shop["admin"].execute(
        "UPDATE purchasing.purchase_order SET created_at = now() - interval '31 days'"
        " WHERE id = $1",
        UUID(old["id"]),
    )
    for app in (manager, shop["director"]):
        related = await _related(app, judged)
        assert related.status_code == 200, related.text
        assert related.json() == {
            "count": 2,
            "more": False,
            "total": "90020.5",
            "currency": "USD",
            "days": 30,
        }
    await _set_base(shop, "HUF")
    assert (await _related(manager, judged)).json()["currency"] == "HUF"


async def test_the_related_orders_say_when_there_are_more(
    shop: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("erp_purchasing.api.RELATED_LIMIT", 1)
    judged, first, second = [await _order(shop, _line(shop, "1", "7")) for _ in range(3)]
    await _send(shop, first)
    assert (await _related(shop["manager"], judged)).json()["more"] is False
    await _send(shop, second)
    related = (await _related(shop["manager"], judged)).json()
    assert (related["count"], related["more"]) == (1, True)


async def _hide(shop: dict[str, Any], field: str) -> None:
    """Raise ``field`` of the order above what the shop's roles may read."""
    await shop["admin"].execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3)",
        shop["tenant_id"],
        ORDER,
        json.dumps({"field": field, "property": "permlevel", "value": 1}),
    )
    invalidate_all_cached()


async def test_a_hidden_supplier_is_said_to_be_hidden(shop: dict[str, Any]) -> None:
    judged, waiting = [await _order(shop, _line(shop, "1", "7")) for _ in range(2)]
    await _send(shop, waiting)
    await _hide(shop, "supplier")
    related = await _related(shop["director"], judged)
    assert related.status_code == 200, related.text
    assert (related.json()["count"], related.json()["total"]) == (None, None)


async def test_a_hidden_value_leaves_the_count(shop: dict[str, Any]) -> None:
    judged, waiting = [await _order(shop, _line(shop, "1", "7")) for _ in range(2)]
    await _send(shop, waiting)
    await _hide(shop, "approval_cents")
    related = await _related(shop["director"], judged)
    assert related.status_code == 200, related.text
    assert (related.json()["count"], related.json()["total"]) == (1, None)


async def test_an_order_without_a_value_is_not_worth_nothing(shop: dict[str, Any]) -> None:
    judged, waiting, unvalued = [await _order(shop, _line(shop, "1", "70")) for _ in range(3)]
    for order in (waiting, unvalued):
        await _send(shop, order)
    await shop["admin"].execute(
        "UPDATE purchasing.purchase_order SET approval_cents = NULL WHERE id = $1",
        UUID(unvalued["id"]),
    )
    related = (await _related(shop["director"], judged)).json()
    assert (related["count"], related["total"]) == (2, None)


# ---------------------------------------------------------------------------
# An approver who does not see every order (issue #415)
# ---------------------------------------------------------------------------
async def _customize(shop: dict[str, Any], kind: str, payload: dict[str, Any]) -> None:
    await shop["admin"].execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, $3, $4::jsonb)",
        shop["tenant_id"],
        ORDER,
        kind,
        json.dumps(payload),
    )
    invalidate_all_cached()


async def _narrow_director(shop: dict[str, Any], access: str) -> None:
    """Let the Director's role reach some orders only, or none.

    A company's own rules only tighten the module's grants, so an owner-only
    grant comes from a role of its own (:data:`OWN_ORDERS`).
    """
    if access == "rule":
        only = {"field": "order_date", "op": "=", "value": "2026-03-01"}
        rule = {"entity": ORDER, "roles": ["Director"], "apply_to": ["read"], "filter": only}
        await _customize(shop, "record_rule", rule)
        return
    if access == "own":
        shop["director"] = app_for(shop["users"]["director"], ("Director", OWN_ORDERS))
        await shop["admin"].execute(
            "INSERT INTO meta.permission"
            " (module, entity_key, role, permlevel, if_owner, can_read, can_write)"
            " VALUES ('purchasing', $1, $2, 0, true, true, true)",
            ORDER,
            OWN_ORDERS,
        )
    nothing = {"entity": ORDER, "role": "Director", "permlevel": 0} | dict.fromkeys(RIGHTS, False)
    await _customize(shop, "permission_rule", nothing)


async def _share(shop: dict[str, Any], order: dict[str, Any], *, write: bool = False) -> None:
    await shop["admin"].execute(
        "INSERT INTO core.doc_share"
        " (tenant_id, entity_key, document_id, shared_with_user_id, can_write)"
        " VALUES ($1, $2, $3, $4, $5)",
        shop["tenant_id"],
        ORDER,
        UUID(order["id"]),
        shop["users"]["director"]["user_id"],
        write,
    )


#: What narrows the approver: a record rule, an owner-only grant, or no grant at all.
ACCESS = ["rule", "own", "share"]


@pytest.mark.parametrize("access", ACCESS)
async def test_related_orders_count_only_what_the_reader_may_see(
    shop: dict[str, Any], access: str
) -> None:
    judged, visible = [await _order(shop, _line(shop, "1", rate)) for rate in ("1", "20")]
    hidden = await _order(shop, _line(shop, "1", "300"), order_date="2026-03-02")
    for order in (judged, visible, hidden):
        await _send(shop, order)
    await _narrow_director(shop, access)
    if access != "rule":
        await _share(shop, judged)
    if access == "share":
        await _share(shop, visible)
    if access == "own":
        await shop["admin"].execute(
            "UPDATE purchasing.purchase_order SET owner_id = $2 WHERE id = $1",
            UUID(visible["id"]),
            shop["users"]["director"]["user_id"],
        )
    related = await _related(shop["director"], judged)
    assert related.status_code == 200, related.text
    assert (related.json()["count"], related.json()["total"]) == (1, "20")
    await _expect_unknown(shop, hidden, lambda order: _related(shop["director"], order))


async def _expect_unknown(
    shop: dict[str, Any], hidden: dict[str, Any], ask: Callable[[dict[str, Any]], Awaitable[Any]]
) -> None:
    """A hidden order answers exactly like an id that does not exist."""
    unknown = {**hidden, "id": str(uuid4())}
    answers = []
    for order in (hidden, unknown):
        answer = await ask(order)
        assert answer.status_code in (403, 404), answer.text
        body = answer.json()
        for name in ("instance", "request_id", "trace_id"):
            body.pop(name, None)
        answers.append((answer.status_code, json.dumps(body).replace(order["id"], "<id>")))
    assert answers[0] == answers[1]


@pytest.mark.parametrize("broken", [False, True], ids=["outdated", "broken-workflow"])
@pytest.mark.parametrize("access", ACCESS)
async def test_a_refused_step_explains_only_orders_the_caller_may_change(
    shop: dict[str, Any], access: str, broken: bool
) -> None:
    """Why an order cannot be approved is for its approver, not for everybody."""
    judged, read_only = [await _order(shop, _line(shop, "1", "900000")) for _ in range(2)]
    hidden = await _order(shop, _line(shop, "1", "900000"), order_date="2026-03-02")
    judged, read_only, hidden = [
        (await _send(shop, order)).json() for order in (judged, read_only, hidden)
    ]
    await _narrow_director(shop, access)
    if access != "rule":
        await _share(shop, judged, write=True)
        await _share(shop, read_only)
    if broken:
        await _customize(shop, "workflow", {"entity": ORDER, "states": [], "transitions": []})
    else:
        await shop["admin"].execute(
            "UPDATE purchasing.purchase_order SET approval_limit_cents = NULL WHERE tenant_id = $1",
            shop["tenant_id"],
        )

    async def approve(order: dict[str, Any]) -> Any:
        return await _transition(
            shop["director"], ORDER, order["id"], "Approve (Director)", order["version"]
        )

    explained = await approve(judged)
    assert explained.status_code == 400, explained.text
    reason = "workflow" if broken else "Purchasing Settings"
    assert reason in explained.json()["detail"]
    if access != "rule":
        refused = await approve(read_only)
        assert refused.status_code == 403, refused.text
        assert reason not in refused.text
    await _expect_unknown(shop, hidden, approve)


@pytest.mark.parametrize("access", ACCESS)
async def test_an_approver_with_a_share_approves_that_order(
    shop: dict[str, Any], access: str
) -> None:
    order = await _order(shop, _line(shop, "1", "900000"))
    sent = (await _send(shop, order)).json()
    await _narrow_director(shop, access)
    await _share(shop, order, write=True)
    approved = await _transition(
        shop["director"], ORDER, order["id"], "Approve (Director)", sent["version"]
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["workflow_state"] == "Approved"


async def test_the_buyer_revises_a_rejected_order(shop: dict[str, Any]) -> None:
    order = await _order(shop, _line(shop, "1", "900000"))
    sent = await _transition(
        shop["manager"], ORDER, order["id"], "Submit for Approval", order["version"]
    )
    rejected = await _transition(
        shop["director"], ORDER, order["id"], "Reject", sent.json()["version"], comment="Too much"
    )
    # Nothing leads from Rejected to an approval but the draft.
    for app, action in ((shop["manager"], "Approve"), (shop["director"], "Approve (Director)")):
        early = await _transition(app, ORDER, order["id"], action, rejected.json()["version"])
        assert early.status_code == 400, early.text
    approver = app_for(shop["users"]["director"], ("Director", "Purchase Manager"))
    refused = await _transition(approver, ORDER, order["id"], "Revise", rejected.json()["version"])
    assert refused.status_code == 403, refused.text
    revised = await _transition(
        shop["manager"], ORDER, order["id"], "Revise", rejected.json()["version"]
    )
    assert (revised.json()["docstatus"], revised.json()["workflow_state"]) == (0, "Draft")
    cheaper = await _patch(shop, revised.json(), lines=[_line(shop, "1", "900")])
    assert cheaper.status_code == 200, cheaper.text
    assert await _who_approves(shop, cheaper.json()) == "manager"
