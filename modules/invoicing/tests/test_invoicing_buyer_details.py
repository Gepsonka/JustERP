"""The customer's address and tax number on a sales invoice (issue #527).

They come from CRM when the customer is chosen, read with the rights of the
person who saves. The worst case is one invoice with details of two customers, so
every way to change the customer of a draft is tried here: a form, which sends
every field, an API client or import, which sends the ones it means, and a
conversion.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import clear_module_enabled_cache
from invoicing_helpers import (
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    submit_doc,
)

pytestmark = pytest.mark.db

SALES = "invoicing.SalesInvoice"
PURCHASE = "invoicing.PurchaseInvoice"
CUSTOMER = "crm.Customer"
ADDRESS = "crm.Address"
LINES = [{"item": "Widget", "qty": "1", "rate": "10", "tax_rate": "0"}]
PARTY = (
    "customer",
    "customer_id",
    "tax_number",
    "party_address_line1",
    "party_address_line2",
    "party_postal_code",
    "party_city",
    "party_address_country",
)
#: A form sends these with every save, changed or not.
EMPTY = dict.fromkeys(PARTY)


def _on_invoice(customer: dict[str, Any]) -> dict[str, Any]:
    """What an invoice for ``customer`` (of :func:`_customers`) shows."""
    return EMPTY | {
        "customer": customer["customer_name"],
        "customer_id": customer["id"],
        "tax_number": customer["tax_id"],
        "party_address_line1": f"{customer['customer_name']} street 1",
        "party_postal_code": "1111",
        "party_city": f"{customer['customer_name']} city",
        "party_address_country": "HU",
    }


def _party(invoice: dict[str, Any]) -> dict[str, Any]:
    return {field: invoice[field] for field in PARTY}


async def _customer(app: Any, name: str) -> dict[str, Any]:
    customer = await create_doc(app, CUSTOMER, {"customer_name": name, "tax_id": f"TAX-{name}"})
    for kind, line in (("Shipping", "Warehouse"), ("Billing", f"{name} street 1")):
        await create_doc(
            app,
            ADDRESS,
            {
                "customer": customer["id"],
                "kind": kind,
                "address_line1": line,
                "postal_code": "1111",
                "city": f"{name} city",
                "country_code": "HU",
            },
        )
    return customer


@pytest_asyncio.fixture
async def world(sales_tenant: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Two customers with an address and a tax number each, and an admin's app."""
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    yield {
        "app": app,
        "tenant": sales_tenant,
        "alfa": await _customer(app, "Alfa"),
        "beta": await _customer(app, "Beta"),
    }


async def _invoice(app: Any, record: dict[str, Any], **values: Any) -> dict[str, Any]:
    return await create_doc(
        app,
        SALES,
        {
            "customer": record["customer_name"],
            "customer_id": record["id"],
            "posting_date": "2026-02-10",
            "lines": LINES,
            **values,
        },
    )


async def _patched(app: Any, invoice: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    response = await patch_doc(app, SALES, invoice, values)
    assert response.status_code == 200, response.text
    return response.json()


async def _hints(app: Any, invoice: dict[str, Any]) -> list[str]:
    response = await api_request(
        app, "GET", f"/api/v1/invoicing/sales-invoices/{invoice['id']}/hints"
    )
    assert response.status_code == 200, response.text
    return [hint["code"] for hint in response.json()["hints"]]


async def _forbid(tenant_id: UUID, entity: str, role: str) -> None:
    """Take the read right on ``entity`` from ``role`` in this tenant."""
    rights = [
        "read",
        "write",
        "create",
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "import",
        "report",
        "share",
        "set_user_permissions",
    ]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'permission_rule', $3::jsonb)",
            tenant_id,
            entity,
            json.dumps(
                {
                    "entity": entity,
                    "role": role,
                    "if_owner": False,
                    **dict.fromkeys(rights, False),
                }
            ),
        )
    finally:
        await admin.close()
    invalidate_all_cached()


async def test_a_new_invoice_takes_the_billing_address(world: dict[str, Any]) -> None:
    invoice = await _invoice(world["app"], world["alfa"])

    assert _party(invoice) == _on_invoice(world["alfa"])
    assert "invoicing.hint.no_address" not in await _hints(world["app"], invoice)


async def test_without_a_billing_address_the_oldest_one_counts(world: dict[str, Any]) -> None:
    app = world["app"]
    customer = await create_doc(app, CUSTOMER, {"customer_name": "Gamma"})
    for city in ("First", "Second"):
        await create_doc(
            app,
            ADDRESS,
            {"customer": customer["id"], "kind": "Other", "address_line1": "x", "city": city},
        )

    assert (await _invoice(app, customer))["party_city"] == "First"


async def test_a_part_of_the_address_gets_a_hint(world: dict[str, Any]) -> None:
    """Saved before the rest had arrived: nothing is mixed in later, so the hint says so."""
    app, partial = world["app"], "invoicing.hint.partial_address"

    invoice = await _invoice(app, world["alfa"], party_city="Typed")
    assert partial in await _hints(app, invoice)
    whole = {"party_address_line1": "Typed 5", "party_postal_code": "2222"}
    assert partial not in await _hints(app, await _patched(app, invoice, whole))
    # The whole address of the record, and none at all, which has a hint of its own.
    assert partial not in await _hints(app, await _invoice(app, world["alfa"]))
    other = await _invoice(app, world["alfa"], customer="Somebody else", party_city="Typed")
    assert partial not in await _hints(app, other)


async def test_what_is_typed_in_is_not_mixed_with_the_record(world: dict[str, Any]) -> None:
    invoice = await _invoice(world["app"], world["alfa"], party_address_line1="Typed 5")

    assert _party(invoice) == EMPTY | {
        "customer": "Alfa",
        "customer_id": world["alfa"]["id"],
        "party_address_line1": "Typed 5",
    }


@pytest.mark.parametrize("empty", [None, ""])
async def test_what_somebody_emptied_on_a_new_draft_stays_empty(
    world: dict[str, Any], empty: str | None
) -> None:
    app = world["app"]
    bare = await create_doc(app, CUSTOMER, {"customer_name": "Bare", "tax_id": "TAX-Bare"})

    without_number = await _invoice(app, bare, tax_number=empty)
    without_city = await _invoice(app, world["alfa"], party_city=empty)

    assert not without_number["tax_number"]
    assert without_city["party_city"] in (None, "")
    kept = _on_invoice(world["alfa"]) | {"party_city": without_city["party_city"]}
    assert _party(without_city) == kept


async def test_a_record_of_another_name_gives_nothing(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"], customer="Somebody else")

    assert _party(invoice) == EMPTY | {
        "customer": "Somebody else",
        "customer_id": world["alfa"]["id"],
    }
    assert {"invoicing.hint.other_name", "invoicing.hint.no_address"} <= set(
        await _hints(app, invoice)
    )


async def test_an_id_change_alone_replaces_the_whole_customer(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])

    changed = await _patched(app, invoice, {"customer_id": world["beta"]["id"].upper()})

    assert _party(changed) == _on_invoice(world["beta"])


async def test_a_form_that_sends_the_old_details_along_gets_the_new_ones(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])

    changed = await _patched(app, invoice, _party(invoice) | {"customer_id": world["beta"]["id"]})

    assert _party(changed) == _on_invoice(world["beta"])


async def test_a_new_customer_with_a_typed_part_keeps_nothing_of_the_old(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])

    changed = await _patched(
        app, invoice, {"customer_id": world["beta"]["id"], "party_city": "Typed"}
    )

    assert _party(changed) == EMPTY | {
        "customer": "Beta",
        "customer_id": world["beta"]["id"],
        "party_city": "Typed",
    }


@pytest.mark.parametrize("empty", [None, ""])
async def test_what_somebody_emptied_for_a_new_customer_stays_empty(
    world: dict[str, Any], empty: str | None
) -> None:
    """A form that does not have the new details yet leaves the fields out."""
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])
    beta = {"customer": "Beta", "customer_id": world["beta"]["id"]}

    early = await _patched(app, invoice, beta)
    assert _party(early) == _on_invoice(world["beta"])

    # Also where the draft had no number before, so that the empty one is no change.
    bare = await _patched(app, early, {"tax_number": None})
    alfa = {"customer": "Alfa", "customer_id": world["alfa"]["id"], "tax_number": empty}
    changed = await _patched(app, bare, alfa)
    assert _party(changed) == _on_invoice(world["alfa"]) | {"tax_number": changed["tax_number"]}
    assert not changed["tax_number"]

    emptied = dict.fromkeys(EMPTY.keys() - beta.keys(), empty)
    without = await _patched(app, changed, emptied | beta)
    assert {name: value or None for name, value in _party(without).items()} == EMPTY | beta


async def test_a_customer_without_an_address_clears_the_old_one(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])
    bare = await create_doc(app, CUSTOMER, {"customer_name": "Bare"})

    changed = await _patched(app, invoice, {"customer_id": bare["id"]})

    assert _party(changed) == EMPTY | {"customer": "Bare", "customer_id": bare["id"]}


async def test_a_new_name_alone_drops_the_record_and_its_details(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])

    changed = await _patched(app, invoice, {"customer": "Typed Ltd"})

    assert _party(changed) == EMPTY | {"customer": "Typed Ltd"}


@pytest.mark.parametrize("same_id", [None, "", "alfa"])
@pytest.mark.parametrize("bulk", [False, True])
async def test_a_new_name_with_an_empty_or_the_old_id_drops_the_details(
    world: dict[str, Any], same_id: str | None, bulk: bool
) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])
    customer_id = world["alfa"]["id"] if same_id == "alfa" else same_id
    values = {"customer_id": customer_id, "customer": "Beta"}

    if bulk:
        row = {"id": invoice["id"], "version": invoice["version"], **values}
        response = await api_request(
            app,
            "POST",
            f"/api/v1/resource/{SALES}/bulk",
            json={"mode": "update", "items": [row]},
        )
        assert response.status_code == 200, response.text
    else:
        await _patched(app, invoice, values)

    [changed] = await _stored(app)
    assert _party(changed) == EMPTY | {"customer": "Beta", "customer_id": customer_id or None}


async def test_the_record_added_to_the_same_name_keeps_what_was_typed(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    typed = {"party_city": "Typed", "tax_number": "TYPED"}
    sale = await create_doc(
        app, SALES, {"customer": "Alfa", "posting_date": "2026-02-10", "lines": LINES, **typed}
    )
    bare = await create_doc(
        app, SALES, {"customer": "Alfa", "posting_date": "2026-02-10", "lines": LINES}
    )
    purchase = await create_doc(
        app, PURCHASE, {"supplier": "Sup", "posting_date": "2026-02-10", "lines": LINES, **typed}
    )
    supplier_id = "00000000-0000-4000-8000-000000000527"

    linked = await _patched(app, sale, {"customer_id": world["alfa"]["id"], "customer": "Alfa"})
    filled = await _patched(app, bare, {"customer_id": world["alfa"]["id"]})
    bought = await patch_doc(
        app, PURCHASE, purchase, {"supplier_id": supplier_id, "supplier": "Sup"}
    )

    assert _party(linked) == EMPTY | typed | {
        "customer": "Alfa",
        "customer_id": world["alfa"]["id"],
    }
    assert _party(filled) == _on_invoice(world["alfa"])
    assert bought.status_code == 200, bought.text
    assert {field: bought.json()[field] for field in typed} == typed


async def test_the_record_of_another_name_replaces_what_was_typed(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await create_doc(
        app,
        SALES,
        {"customer": "Alfa", "posting_date": "2026-02-10", "lines": LINES, "party_city": "Typed"},
    )

    changed = await _patched(app, invoice, {"customer_id": world["beta"]["id"]})

    assert _party(changed) == _on_invoice(world["beta"])


async def test_what_is_too_long_in_the_record_is_left_out_and_named(world: dict[str, Any]) -> None:
    app = world["app"]
    customer = await create_doc(app, CUSTOMER, {"customer_name": "Long"})
    await create_doc(
        app,
        ADDRESS,
        {
            "customer": customer["id"],
            "address_line1": "a" * 201,
            "address_line2": "b" * 201,
            "city": "c" * 101,
            "postal_code": "1" * 21,
            "country_code": "HU",
        },
    )

    invoice = await _invoice(app, customer)
    details = await _billing_details(app, customer["id"])

    assert _party(invoice) == EMPTY | {
        "customer": "Long",
        "customer_id": customer["id"],
        "party_address_country": "HU",
    }
    assert {field: details.json()[field] for field in PARTY[3:]} == {
        field: invoice[field] for field in PARTY[3:]
    }
    named = {f"invoicing.hint.too_long.{field}" for field in PARTY[3:7]}
    assert named == {code for code in await _hints(app, invoice) if "too_long" in code}
    shorter = await _patched(app, invoice, {"party_city": "Short"})
    assert "invoicing.hint.too_long.party_city" not in await _hints(app, shorter)


async def test_a_unit_that_is_too_long(world: dict[str, Any]) -> None:
    app = world["app"]
    order = await _order(app, world["alfa"], uom="u" * 51)

    made = await api_request(
        app, "POST", f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice", json={}
    )
    assert made.status_code == 201, made.text
    [invoice] = await _stored(app)
    typed = await patch_doc(
        app, SALES, invoice, {"lines": [{**LINES[0], "uom": "pcs"}, {**LINES[0], "uom": "u" * 51}]}
    )

    assert invoice["lines"][0]["uom"] is None
    assert "invoicing.hint.too_long.uom" in await _hints(app, invoice)
    assert typed.status_code == 400
    assert typed.json()["errors"][0]["field"] == "lines[1].uom"
    assert typed.json()["errors"][0]["code"] == "too_long"


async def test_a_line_with_an_item_that_is_no_record_has_no_unit_hint(
    world: dict[str, Any],
) -> None:
    lines = [{**LINES[0], "item_id": "BOLT-1"}]

    invoice = await _invoice(world["app"], world["alfa"], lines=lines)

    assert "invoicing.hint.too_long.uom" not in await _hints(world["app"], invoice)


async def test_addresses_that_hide_their_customer_are_left_out(world: dict[str, Any]) -> None:
    app = world["app"]
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'property_override', $3::jsonb)",
            world["tenant"]["tenant_id"],
            ADDRESS,
            json.dumps({"field": "customer", "property": "permlevel", "value": 5}),
        )
    finally:
        await admin.close()
    invalidate_all_cached()

    invoice = await _invoice(app, world["alfa"])

    assert _party(invoice) == EMPTY | {
        "customer": "Alfa",
        "customer_id": world["alfa"]["id"],
        "tax_number": "TAX-Alfa",
    }
    assert "invoicing.hint.no_address" in await _hints(app, invoice)


async def test_a_corrected_name_in_a_form_keeps_what_is_on_screen(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])

    changed = await _patched(app, invoice, _party(invoice) | {"customer": "Alfa Ltd"})

    assert _party(changed) == _on_invoice(world["alfa"]) | {"customer": "Alfa Ltd"}
    assert "invoicing.hint.other_name" in await _hints(app, changed)


async def test_other_changes_leave_the_details_alone(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"], party_city="Typed", party_address_line1="Here")

    changed = await _patched(app, invoice, {"remarks": "x", "customer_id": world["alfa"]["id"]})

    assert _party(changed) == _party(invoice)


async def test_an_unknown_record_needs_its_name(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])
    unknown = "00000000-0000-4000-8000-000000000527"

    refused = await patch_doc(app, SALES, invoice, {"customer_id": unknown})
    named = await _patched(app, invoice, {"customer_id": unknown, "customer": "New"})

    assert refused.status_code == 400
    assert refused.json()["errors"][0]["code"] == "invoicing.error.party_name_needed"
    assert _party(named) == EMPTY | {"customer": "New", "customer_id": unknown}


async def test_the_tax_number_is_not_copied_where_it_decides_the_tax(
    world: dict[str, Any],
) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"], party_country="DE")

    assert invoice["tax_number"] is None
    assert invoice["party_country"] == "DE"
    assert invoice["party_city"] == "Alfa city"
    assert {"invoicing.hint.tax_number", "invoicing.hint.other_country"} <= set(
        await _hints(app, invoice)
    )


async def test_the_address_country_is_a_hint_and_no_tax_country(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(
        app, world["alfa"], party_address_line1="Weg 1", party_address_country="DE"
    )

    assert invoice["party_country"] is None
    assert "invoicing.hint.no_party_country" in await _hints(app, invoice)


async def test_who_may_not_read_the_customer_gets_nothing(world: dict[str, Any]) -> None:
    clerk = app_for(world["tenant"]["users"]["clerk"], ("Invoicing User",))
    invoice = await _invoice(clerk, world["alfa"])

    assert _party(invoice) == EMPTY | {"customer": "Alfa", "customer_id": world["alfa"]["id"]}
    assert "invoicing.hint.no_address" in await _hints(clerk, invoice)
    details = await _billing_details(clerk, world["alfa"]["id"])
    unknown = await _billing_details(clerk, "00000000-0000-4000-8000-000000000527")
    assert details.status_code == unknown.status_code == 404
    assert details.json()["type"] == unknown.json()["type"]
    assert "Alfa" not in details.text


async def _billing_details(app: Any, customer_id: str) -> Any:
    return await api_request(
        app, "GET", f"/api/v1/invoicing/customers/{customer_id}/billing-details"
    )


async def test_who_may_not_read_addresses_gets_the_customer_only(world: dict[str, Any]) -> None:
    roles = ("Invoicing User", "Sales User")
    seller = app_for(world["tenant"]["users"]["clerk"], roles)
    before = await _billing_details(seller, world["alfa"]["id"])
    await _forbid(world["tenant"]["tenant_id"], ADDRESS, "Sales User")

    invoice = await _invoice(seller, world["alfa"])
    after = await _billing_details(seller, world["alfa"]["id"])

    assert before.json()["party_city"] == "Alfa city"
    assert after.json()["customer"] == "Alfa"
    assert after.json()["party_city"] is None
    assert _party(invoice) == EMPTY | {
        "customer": "Alfa",
        "customer_id": world["alfa"]["id"],
        "tax_number": "TAX-Alfa",
    }
    assert "invoicing.hint.no_address" in await _hints(seller, invoice)


async def test_without_crm_the_fields_are_typed_in(world: dict[str, Any]) -> None:
    app = world["app"]
    await _switch_off(world["tenant"]["tenant_id"], ("sales", "crm"))

    invoice = await _invoice(app, world["alfa"], party_city="Typed")

    assert invoice["party_city"] == "Typed"
    assert (await _billing_details(app, world["alfa"]["id"])).status_code == 404
    submitted = await submit_doc(app, SALES, invoice)
    assert submitted.status_code == 200, submitted.text


async def _switch_off(tenant_id: UUID, modules: Sequence[str]) -> None:
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE meta.tenant_module SET state = 'disabled'"
            " WHERE tenant_id = $1 AND module = ANY($2::text[])",
            tenant_id,
            list(modules),
        )
    finally:
        await admin.close()
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


async def test_a_bulk_create_reads_each_customer_and_waits_for_none(
    world: dict[str, Any],
) -> None:
    """The first invoice's number is a lock already when the second reads CRM.

    So the reading may not lock: with somebody else holding the customers and
    their addresses, a request that waited here could end in a deadlock (#502).
    """
    invoices = [
        {
            "customer": world[name]["customer_name"],
            "customer_id": world[name]["id"],
            "posting_date": "2026-02-10",
            "lines": LINES,
        }
        for name in ("alfa", "beta")
    ]
    admin = await connect_admin()
    try:
        async with admin.transaction():
            for table in ("crm.customer", "crm.address"):
                await admin.execute(
                    f"SELECT id FROM {table} WHERE tenant_id = $1 FOR UPDATE",  # noqa: S608
                    world["tenant"]["tenant_id"],
                )
            created = await asyncio.wait_for(
                api_request(
                    world["app"],
                    "POST",
                    f"/api/v1/resource/{SALES}/bulk",
                    json={"mode": "create", "items": invoices},
                ),
                timeout=20,
            )
    finally:
        await admin.close()
    assert created.status_code in (200, 201), created.text
    documents = await _stored(world["app"])
    assert [_party(invoice) for invoice in documents] == [
        _on_invoice(world["alfa"]),
        _on_invoice(world["beta"]),
    ]


async def _stored(app: Any) -> list[dict[str, Any]]:
    """Every sales invoice of the tenant, by name."""
    listed = await api_request(app, "GET", f"/api/v1/resource/{SALES}")
    ids = [item["id"] for item in sorted(listed.json()["items"], key=lambda item: item["name"])]
    return [
        (await api_request(app, "GET", f"/api/v1/resource/{SALES}/{id_}")).json() for id_ in ids
    ]


async def test_an_amendment_keeps_the_details_of_the_original(world: dict[str, Any]) -> None:
    app = world["app"]
    bare = await create_doc(app, CUSTOMER, {"customer_name": "Bare"})
    invoice = await _invoice(app, bare)
    submitted = await submit_doc(app, SALES, invoice)
    await create_doc(app, ADDRESS, {"customer": bare["id"], "address_line1": "x", "city": "New"})
    cancelled = await cancel_doc(app, SALES, submitted.json())

    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{invoice['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )

    assert amended.status_code == 200, amended.text
    assert _party(amended.json()) == _party(invoice)


async def test_a_too_long_address_names_the_field(world: dict[str, Any]) -> None:
    response = await api_request(
        world["app"],
        "POST",
        f"/api/v1/resource/{SALES}",
        json={
            "customer": "ACME",
            "posting_date": "2026-02-10",
            "party_postal_code": "1" * 21,
            "lines": LINES,
        },
    )

    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "too_long"
    assert response.json()["errors"][0]["field"] == "party_postal_code"


async def test_a_new_supplier_drops_the_typed_address(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await create_doc(
        app,
        PURCHASE,
        {
            "supplier": "Old",
            "posting_date": "2026-02-10",
            "party_city": "Old city",
            "tax_number": "OLD",
            "lines": LINES,
        },
    )

    changed = await patch_doc(app, PURCHASE, invoice, {"supplier": "New"})

    assert changed.status_code == 200, changed.text
    assert changed.json()["party_city"] is None
    assert changed.json()["tax_number"] is None


async def test_a_submitted_invoice_has_no_hints(world: dict[str, Any]) -> None:
    app = world["app"]
    invoice = await _invoice(app, world["alfa"])
    drafts = await _hints(app, invoice)
    submitted = await submit_doc(app, SALES, invoice)

    assert "company.hint.no_company" in drafts
    assert await _hints(app, submitted.json()) == []


async def _order(app: Any, customer: dict[str, Any], *, uom: str = "pcs") -> dict[str, Any]:
    item = await create_doc(
        app, "inventory.Item", {"item_code": "B-1", "item_name": "Bolt", "uom": uom}
    )
    order = await create_doc(
        app,
        "sales.SalesOrder",
        {
            "customer": customer["id"],
            "order_date": "2026-02-01",
            "lines": [{"item": item["id"], "qty": "2", "rate": "50"}],
        },
    )
    submitted = await submit_doc(app, "sales.SalesOrder", order)
    assert submitted.status_code == 200, submitted.text
    return order


async def test_a_conversion_fills_the_customer_by_the_same_rules(world: dict[str, Any]) -> None:
    app = world["app"]
    order = await _order(app, world["alfa"])

    made = await api_request(
        app, "POST", f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice", json={}
    )
    invoice = await api_request(
        app, "GET", f"/api/v1/resource/{SALES}/{made.json()['invoice']['id']}"
    )

    assert _party(invoice.json()) == _on_invoice(world["alfa"])
    assert invoice.json()["delivery_date"] is None
    assert invoice.json()["lines"][0]["uom"] == "pcs"


async def test_a_conversion_without_the_right_to_addresses_leaves_them_empty(
    world: dict[str, Any],
) -> None:
    order = await _order(world["app"], world["alfa"])
    await _forbid(world["tenant"]["tenant_id"], ADDRESS, "Sales Manager")
    seller = app_for(world["tenant"]["users"]["manager"], ("Invoicing Manager", "Sales Manager"))

    made = await api_request(
        seller, "POST", f"/api/v1/invoicing/sales-orders/{order['id']}/make-invoice", json={}
    )
    assert made.status_code == 201, made.text
    invoice = await api_request(
        seller, "GET", f"/api/v1/resource/{SALES}/{made.json()['invoice']['id']}"
    )

    assert invoice.json()["customer"] == "Alfa"
    assert invoice.json()["party_city"] is None
    assert "invoicing.hint.no_address" in await _hints(seller, invoice.json())
