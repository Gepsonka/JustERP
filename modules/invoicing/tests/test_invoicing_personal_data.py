"""What an anonymization does with the details on invoices (issue #527).

A draft loses them with the customer. An issued invoice keeps them until the
retention time is over; the run says so, and the daily job finishes it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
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
SUPPLIER = "purchasing.Supplier"
SETTINGS = "invoicing.InvoiceSettings"
REDACTED = "[redacted]"
THIS_YEAR = datetime.now(UTC).year
#: The copy on an invoice, and what is left of it.
COPY = {
    "tax_number": "TAX-1",
    "party_address_line1": "Garden Street 1",
    "party_address_line2": "Door 2",
    "party_postal_code": "1111",
    "party_city": "Budapest",
}
EMPTY = dict.fromkeys(COPY)


async def _set_modules(tenant_id: UUID, state: str, *modules: str) -> None:
    admin = await connect_admin()
    try:
        for module in modules:
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, $3)"
                " ON CONFLICT (tenant_id, module) DO UPDATE SET state = excluded.state",
                tenant_id,
                module,
                state,
            )
    finally:
        await admin.close()
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


@pytest_asyncio.fixture
async def world(sales_tenant: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """An admin's app and the customer Eva, with compliance and purchasing switched on."""
    await _set_modules(sales_tenant["tenant_id"], "enabled", "compliance", "purchasing")
    app = app_for(sales_tenant["users"]["admin"], ("Tenant Admin",))
    customer = await create_doc(
        app, CUSTOMER, {"customer_name": "Eva Example", "tax_id": "TAX-1", "kind": "Person"}
    )
    try:
        yield {"app": app, "tenant_id": sales_tenant["tenant_id"], "customer": customer}
    finally:
        from erp_compliance.common import close_side_pool

        await close_side_pool()


async def _invoice(app: Any, customer: dict[str, Any], **values: Any) -> dict[str, Any]:
    return await create_doc(
        app,
        SALES,
        {
            "customer": customer["customer_name"],
            "customer_id": customer["id"],
            "posting_date": f"{THIS_YEAR}-01-10",
            "lines": [{"item": "Widget", "qty": "1", "rate": "10", "tax_rate": "0"}],
            **COPY,
            **values,
        },
    )


async def _issued(app: Any, customer: dict[str, Any], **values: Any) -> dict[str, Any]:
    response = await submit_doc(app, SALES, await _invoice(app, customer, **values))
    assert response.status_code == 200, response.text
    return response.json()


async def _get(app: Any, entity: str, record_id: str) -> dict[str, Any]:
    response = await api_request(app, "GET", f"/api/v1/resource/{entity}/{record_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _copy(invoice: dict[str, Any]) -> dict[str, Any]:
    return {field: invoice[field] for field in COPY}


async def _preview(app: Any, entity: str, record_id: str, **scope: Any) -> dict[str, Any]:
    asked = {"kind": "subject", "entity": entity, "document_id": record_id, **scope}
    response = await api_request(
        app, "POST", "/api/v1/compliance/anonymizations/preview", json=asked
    )
    assert response.status_code == 201, response.text
    return response.json() | {"asked": asked}


async def _execute(app: Any, run: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(
        app,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        json={"run_id": run["id"], "confirmation": run["confirmation"], "scope": run["asked"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _anonymize(app: Any, entity: str, record_id: str) -> dict[str, Any]:
    return await _execute(app, await _preview(app, entity, record_id))


async def _daily_job(tenant_id: UUID) -> dict[str, Any]:
    from erp_compliance.jobs import erase_kept_records

    admin = await connect_admin()
    try:
        return await erase_kept_records(SimpleNamespace(connection=admin, tenant_id=tenant_id))
    finally:
        await admin.close()


async def _history(record_id: str) -> str:
    admin = await connect_admin()
    try:
        rows = await admin.fetch(
            "SELECT diff::text AS diff FROM audit.change_log WHERE document_id = $1",
            UUID(record_id),
        )
    finally:
        await admin.close()
    return "\n".join(row["diff"] for row in rows)


async def _raw_invoice(record_id: str) -> dict[str, Any]:
    admin = await connect_admin()
    try:
        row = await admin.fetchrow(
            "SELECT * FROM invoicing.sales_invoice WHERE id = $1", UUID(record_id)
        )
    finally:
        await admin.close()
    assert row is not None
    return dict(row)


async def _keep_for(app: Any, years: int) -> None:
    path = f"/api/v1/settings/{SETTINGS}"
    current = await api_request(app, "GET", path)
    assert current.status_code == 200, current.text
    response = await _patch_settings(app, current.json(), years)
    assert response.status_code == 200, response.text


async def _patch_settings(app: Any, current: dict[str, Any], years: int) -> Any:
    return await api_request(
        app,
        "PATCH",
        f"/api/v1/settings/{SETTINGS}",
        json={"version": current["version"], "retention_years": years},
    )


async def test_a_draft_loses_the_copy_with_the_customer(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    draft = await _invoice(app, customer)

    run = await _anonymize(app, CUSTOMER, customer["id"])

    after = await _get(app, SALES, draft["id"])
    assert after["customer"] == REDACTED
    assert _copy(after) == EMPTY
    assert run["result"]["entities"][SALES]["rows"] == 1
    assert run["result"]["kept_rows"] == 0
    history = await _history(draft["id"])
    assert not [value for value in ("Eva Example", *COPY.values()) if f'"{value}"' in history]


async def _deleted(app: Any, invoice: dict[str, Any]) -> None:
    response = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{SALES}/{invoice['id']}",
        json={"version": invoice["version"]},
    )
    assert response.status_code in (200, 204), response.text


async def test_the_history_of_a_deleted_draft_loses_the_copy_too(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    draft = await _invoice(app, customer)
    await _deleted(app, draft)
    other = await create_doc(app, CUSTOMER, {"customer_name": "Otto Other"})
    others = await _invoice(app, other)
    await _deleted(app, others)
    assert "Eva Example" in await _history(draft["id"])

    await _anonymize(app, CUSTOMER, customer["id"])

    history = await _history(draft["id"])
    assert not [value for value in ("Eva Example", *COPY.values()) if f'"{value}"' in history]
    assert "Otto Other" in await _history(others["id"])


async def test_a_cancelled_invoice_that_was_deleted_is_still_kept(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    cancelled = await cancel_doc(app, SALES, await _issued(app, customer))
    await _deleted(app, cancelled.json())

    run = await _anonymize(app, CUSTOMER, customer["id"])

    kept = run["result"]["entities"][SALES]["kept"]
    assert [item["id"] for item in kept] == [cancelled.json()["id"]]
    after = await _raw_invoice(cancelled.json()["id"])
    assert after["deleted_at"] is not None
    assert _copy(after) == COPY


async def test_issued_invoices_stay_and_the_run_names_them(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    draft = await _invoice(app, customer)
    issued = await _issued(app, customer)
    cancelled = await _issued(app, customer, posting_date=f"{THIS_YEAR - 1}-03-01")
    response = await cancel_doc(app, SALES, cancelled)
    assert response.status_code == 200, response.text

    preview = await _preview(app, CUSTOMER, customer["id"])

    counted = preview["preview"]["entities"][SALES]
    assert counted["rows"] == 1
    assert counted["kept_rows"] == 2
    assert counted["kept"] == [
        {
            "id": invoice["id"],
            "name": invoice["name"],
            "until": f"{year + 10}-12-31",
            "reason": "invoicing.retention.reason",
        }
        for invoice, year in ((issued, THIS_YEAR), (cancelled, THIS_YEAR - 1))
    ]
    # The customer, and the draft with its line and its tax: the number to confirm has
    # no kept invoices, and no rows of theirs.
    rows = {entity: counts["rows"] for entity, counts in preview["preview"]["entities"].items()}
    assert sorted(rows.values()) == [1, 1, 1, 1], rows
    assert preview["confirmation"] == "ANONYMIZE 4 ROWS"

    run = await _execute(app, preview)

    assert run["result"]["entities"][SALES]["kept"] == counted["kept"]
    assert run["result"]["kept_rows"] == 2
    for invoice in (issued, cancelled):
        after = await _get(app, SALES, invoice["id"])
        assert after["customer"] == "Eva Example"
        assert _copy(after) == COPY
    assert _copy(await _get(app, SALES, draft["id"])) == EMPTY


async def test_nothing_else_leads_from_a_kept_invoice_to_the_name(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    issued = await _issued(app, customer)

    await _anonymize(app, CUSTOMER, customer["id"])

    after = await _get(app, SALES, issued["id"])
    record = await _get(app, CUSTOMER, after["customer_id"])
    assert (record["customer_name"], record["tax_id"]) == (REDACTED, None)
    found = await api_request(
        app, "GET", f"/api/v1/resource/{CUSTOMER}/search", params={"q": "Eva Example"}
    )
    assert found.json()["items"] == []
    assert "Eva Example" not in await _history(customer["id"])


async def test_the_history_keeps_what_the_invoice_shows_and_nothing_else(
    world: dict[str, Any],
) -> None:
    app, customer = world["app"], world["customer"]
    draft = await _invoice(app, customer, party_address_line1="Old Street 9")
    corrected = await patch_doc(app, SALES, draft, {"party_address_line1": "Garden Street 1"})
    assert corrected.status_code == 200, corrected.text
    submitted = await submit_doc(app, SALES, corrected.json())
    assert submitted.status_code == 200, submitted.text
    assert "Old Street 9" in await _history(draft["id"])

    await _anonymize(app, CUSTOMER, customer["id"])

    history = await _history(draft["id"])
    assert "Old Street 9" not in history
    assert "Garden Street 1" in history
    assert "Eva Example" in history


async def test_the_company_sets_the_years(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    await _keep_for(app, 1)
    over = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-12-31")
    kept = await _issued(app, customer, posting_date=f"{THIS_YEAR - 1}-01-01")

    run = await _anonymize(app, CUSTOMER, customer["id"])

    # Kept through the last day of the year, not one day longer.
    named = run["result"]["entities"][SALES]["kept"]
    assert [(item["name"], item["until"]) for item in named] == [
        (kept["name"], f"{THIS_YEAR}-12-31")
    ]
    assert _copy(await _get(app, SALES, over["id"])) == EMPTY
    assert _copy(await _get(app, SALES, kept["id"])) == COPY


@pytest.mark.parametrize("years", [0, 101])
async def test_unusable_years_are_refused(world: dict[str, Any], years: int) -> None:
    current = await api_request(world["app"], "GET", f"/api/v1/settings/{SETTINGS}")
    assert current.json()["retention_years"] == 10

    response = await _patch_settings(world["app"], current.json(), years)

    assert response.status_code == 400, response.text


async def test_the_daily_job_erases_them_when_the_time_is_over(world: dict[str, Any]) -> None:
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    old = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-05-05")
    new = await _issued(app, customer)
    other = await create_doc(app, CUSTOMER, {"customer_name": "Otto Other"})
    others = await _issued(app, other, posting_date=f"{THIS_YEAR - 2}-05-05")
    run = await _anonymize(app, CUSTOMER, customer["id"])
    assert run["result"]["kept_rows"] == 2
    assert await _daily_job(tenant_id) == {"records_erased": 0, "runs_failed": 0}
    assert _copy(await _get(app, SALES, old["id"])) == COPY

    await _keep_for(app, 1)
    assert await _daily_job(tenant_id) == {"records_erased": 1, "runs_failed": 0}

    erased = await _get(app, SALES, old["id"])
    assert (erased["docstatus"], erased["customer"], _copy(erased)) == (1, REDACTED, EMPTY)
    assert "Eva Example" not in await _history(old["id"])
    assert _copy(await _get(app, SALES, new["id"])) == COPY
    assert (await _get(app, SALES, others["id"]))["customer"] == "Otto Other"
    # The run has the new state, and the log has who asked for it.
    after = (await api_request(app, "GET", f"/api/v1/compliance/anonymizations/{run['id']}")).json()
    assert after["result"]["kept_rows"] == 1
    assert after["result"]["erased_later"] == {SALES: [old["id"]]}
    assert [item["name"] for item in after["result"]["entities"][SALES]["kept"]] == [new["name"]]
    # Nothing is due twice.
    version = erased["version"]
    assert await _daily_job(tenant_id) == {"records_erased": 0, "runs_failed": 0}
    assert (await _get(app, SALES, old["id"]))["version"] == version


async def _repeatable(app: Any, path: str, body: dict[str, Any]) -> tuple[Any, ...]:
    """Send a request whose answer the API keeps; what it takes to send it again."""
    request = (
        (app, "POST", f"/api/v1/resource/{SALES}{path}"),
        {
            "json": body,
            "headers": {"Idempotency-Key": uuid4().hex},
        },
    )
    return *request, await _send(request)


async def _send(request: Any) -> Any:
    args, kwargs = request
    return await api_request(*args, **kwargs)


async def _stored_answers(tenant_id: UUID, value: str) -> int:
    admin = await connect_admin()
    try:
        return await admin.fetchval(
            "SELECT count(*) FROM core.idempotency_key"
            " WHERE tenant_id = $1 AND strpos(response_body::text, $2) > 0",
            tenant_id,
            value,
        )
    finally:
        await admin.close()


async def _issued_with_answers(world: dict[str, Any], posting_date: str) -> tuple[Any, list[Any]]:
    """An issued invoice whose creation and submission can both be repeated."""
    app, customer = world["app"], world["customer"]
    values = {
        "customer": customer["customer_name"],
        "customer_id": customer["id"],
        "posting_date": posting_date,
        "lines": [{"item": "Widget", "qty": "1", "rate": "10", "tax_rate": "0"}],
        **COPY,
    }
    *create, made = await _repeatable(app, "", values)
    assert made.status_code == 201, made.text
    draft = made.json()
    *submit, issued = await _repeatable(
        app, f"/{draft['id']}/actions/submit", {"version": draft["version"]}
    )
    assert issued.status_code == 200, issued.text
    return issued.json(), [create, submit]


async def test_the_stored_answers_of_a_kept_invoice_are_emptied(world: dict[str, Any]) -> None:
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    issued, requests = await _issued_with_answers(world, f"{THIS_YEAR}-01-10")
    assert await _stored_answers(tenant_id, "Garden Street 1") == 2

    run = await _anonymize(app, CUSTOMER, customer["id"])

    assert run["result"]["kept_rows"] == 1
    assert await _stored_answers(tenant_id, "Garden Street 1") == 0
    assert await _stored_answers(tenant_id, "Eva Example") == 0
    for request in requests:
        again = await _send(request)
        assert again.status_code == 410, again.text
        assert "Eva Example" not in again.text
    # The invoice itself is as it was issued, and was not made twice.
    assert _copy(await _get(app, SALES, issued["id"])) == COPY
    listed = await api_request(app, "GET", f"/api/v1/resource/{SALES}")
    assert len(listed.json()["items"]) == 1


async def test_the_daily_job_empties_the_answers_given_since(world: dict[str, Any]) -> None:
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    issued = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-05-05")
    await _anonymize(app, CUSTOMER, customer["id"])
    # The kept invoice still shows its copy, so a new answer has it again.
    *_, cancelled = await _repeatable(
        app, f"/{issued['id']}/actions/cancel", {"version": issued["version"]}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert await _stored_answers(tenant_id, "Garden Street 1") == 1

    await _keep_for(app, 1)
    assert await _daily_job(tenant_id) == {"records_erased": 1, "runs_failed": 0}

    assert await _stored_answers(tenant_id, "Garden Street 1") == 0


async def _places_of(tenant_id: UUID, *values: str) -> set[str]:
    """Every table with a row of the tenant that has one of the values.

    Without the ledger and its history: no run reaches the name there, as the guide says.
    """
    admin = await connect_admin()
    try:
        tables = await admin.fetch(
            "SELECT c.oid::regclass::text AS name FROM pg_class AS c JOIN pg_attribute AS a"
            " ON a.attrelid = c.oid AND a.attname = 'tenant_id'"
            " WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition"
            " AND c.oid <> 'accounting.gl_entry'::regclass"
        )
        return {
            table["name"]
            for table in tables
            if await admin.fetchval(
                f"SELECT EXISTS (SELECT 1 FROM {table['name']} AS t"  # noqa: S608 catalog names
                " CROSS JOIN unnest($2::text[]) AS wanted"
                " WHERE t.tenant_id = $1 AND strpos(t::text, wanted) > 0"
                " AND strpos(t::text, 'accounting.gl_entry') = 0)",
                tenant_id,
                list(values),
            )
        }
    finally:
        await admin.close()


async def _copies_of_events(tenant_id: UUID) -> None:
    """A delivery of every event, and the error of a handler that quotes it."""
    admin = await connect_admin()
    try:
        await admin.execute(
            "WITH hook AS (INSERT INTO webhooks.webhook_subscription"
            " (tenant_id, name, title, target_url) VALUES ($1, $2, 'All', 'https://x.test')"
            " RETURNING id) INSERT INTO webhooks.delivery_log (tenant_id, subscription_id,"
            " event_id, delivery_id, event_type, payload, records, created_at, updated_at)"
            " SELECT $1, hook.id, e.id, gen_random_uuid(), e.event_type, e.payload, e.records,"
            " now(), now() FROM events.outbox AS e, hook WHERE e.tenant_id = $1",
            tenant_id,
            uuid4().hex,
        )
        await admin.execute(
            "INSERT INTO events.dead_letters"
            " (tenant_id, queue, handler, message, attempts, last_error, records)"
            " SELECT $1, 'events', 't', '{}', 1, payload::text, ARRAY['*']"
            " FROM events.outbox WHERE tenant_id = $1",
            tenant_id,
        )
    finally:
        await admin.close()


async def _save_filter(app: Any) -> None:
    response = await api_request(
        app,
        "PUT",
        f"/api/v1/meta/{SALES}/views/list/preferences",
        json={
            "saved_filters": [
                {"name": "E", "filter": {"field": "customer", "op": "=", "value": "Eva Example"}},
                {"name": "Otto", "filter": {"field": "customer", "op": "=", "value": "Otto"}},
            ]
        },
    )
    assert response.status_code == 200, response.text


async def _remove_copies(tenant_id: UUID) -> None:
    admin = await connect_admin()
    try:
        for table in (
            "webhooks.delivery_log",
            "webhooks.webhook_subscription",
            "events.dead_letters",
            "core.user_view_settings",
        ):
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608
    finally:
        await admin.close()


async def test_every_copy_of_a_kept_invoice_goes_at_once_or_with_it(world: dict[str, Any]) -> None:
    """The whole way: issued, anonymized, worked on again, and the years over."""
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    values = ("Eva Example", "Garden Street 1", "TAX-1")
    copies = {
        "core.idempotency_key",
        "core.user_view_settings",
        "events.dead_letters",
        "events.outbox",
        "webhooks.delivery_log",
    }
    itself = {"invoicing.sales_invoice", "audit.change_log"}
    try:
        issued, _ = await _issued_with_answers(world, f"{THIS_YEAR - 2}-05-05")
        await _copies_of_events(tenant_id)
        await _save_filter(app)
        assert await _places_of(tenant_id, *values) == copies | itself | {"crm.customer"}

        run = await _anonymize(app, CUSTOMER, customer["id"])
        assert await _places_of(tenant_id, *values) == itself
        assert run["result"]["saved_filters_deleted"] == 1

        # The kept invoice still shows its copy, so work on it makes new ones.
        await _remove_copies(tenant_id)
        assert (await cancel_doc(app, SALES, issued)).status_code == 200
        cancelled = await _get(app, SALES, issued["id"])
        *_, amended = await _repeatable(
            app, f"/{issued['id']}/actions/amend", {"version": cancelled["version"]}
        )
        assert amended.status_code in (200, 201), amended.text
        assert (await submit_doc(app, SALES, amended.json())).status_code == 200
        await _copies_of_events(tenant_id)
        await _save_filter(app)
        assert await _places_of(tenant_id, *values) == copies | itself

        await _keep_for(app, 1)
        assert await _daily_job(tenant_id) == {"records_erased": 2, "runs_failed": 0}
        assert await _places_of(tenant_id, *values) == set()
        after = await api_request(app, "GET", f"/api/v1/compliance/anonymizations/{run['id']}")
        assert after.json()["result"]["saved_filters_deleted"] == 2
    finally:
        await _remove_copies(tenant_id)


async def test_an_invoice_amended_after_the_run_is_erased_too(world: dict[str, Any]) -> None:
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    issued = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-05-05")
    await _anonymize(app, CUSTOMER, customer["id"])
    assert (await cancel_doc(app, SALES, issued)).status_code == 200
    cancelled = await _get(app, SALES, issued["id"])
    amended = await api_request(
        app,
        "POST",
        f"/api/v1/resource/{SALES}/{issued['id']}/actions/amend",
        json={"version": cancelled["version"]},
    )
    assert amended.status_code in (200, 201), amended.text
    assert _copy(amended.json()) == COPY
    submitted = await submit_doc(app, SALES, amended.json())
    assert submitted.status_code == 200, submitted.text

    await _keep_for(app, 1)
    assert await _daily_job(tenant_id) == {"records_erased": 2, "runs_failed": 0}

    assert _copy(await _get(app, SALES, submitted.json()["id"])) == EMPTY


async def test_a_deleted_draft_of_a_kept_invoice_leaves_nothing(world: dict[str, Any]) -> None:
    """The draft had the name again, and its history, event and answer still have it."""
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    values = ("Eva Example", "Garden Street 1", "TAX-1")
    issued = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-05-05")
    await _anonymize(app, CUSTOMER, customer["id"])
    assert (await cancel_doc(app, SALES, issued)).status_code == 200
    cancelled = await _get(app, SALES, issued["id"])
    *_, amended = await _repeatable(
        app, f"/{issued['id']}/actions/amend", {"version": cancelled["version"]}
    )
    draft = amended.json()
    assert _copy(draft) == COPY
    # A draft that somebody works on is left alone.
    assert await _daily_job(tenant_id) == {"records_erased": 0, "runs_failed": 0}
    assert _copy(await _get(app, SALES, draft["id"])) == COPY
    deleted = await api_request(app, "DELETE", f"/api/v1/resource/{SALES}/{draft['id']}")
    assert deleted.status_code in (200, 204), deleted.text
    assert "Eva Example" in await _history(draft["id"])

    # What is left of the draft goes at once, and only once. The invoice stays.
    assert await _daily_job(tenant_id) == {"records_erased": 1, "runs_failed": 0}
    assert not [value for value in values if value in await _history(draft["id"])]
    assert await _places_of(tenant_id, *values) == {"invoicing.sales_invoice", "audit.change_log"}
    assert await _daily_job(tenant_id) == {"records_erased": 0, "runs_failed": 0}
    assert _copy(await _get(app, SALES, issued["id"])) == COPY

    await _keep_for(app, 1)
    assert await _daily_job(tenant_id) == {"records_erased": 1, "runs_failed": 0}
    assert await _places_of(tenant_id, *values) == set()


async def test_with_invoicing_switched_off_the_job_waits(world: dict[str, Any]) -> None:
    app, customer, tenant_id = world["app"], world["customer"], world["tenant_id"]
    issued = await _issued(app, customer, posting_date=f"{THIS_YEAR - 2}-05-05")
    await _keep_for(app, 10)
    await _anonymize(app, CUSTOMER, customer["id"])
    await _keep_for(app, 1)
    await _set_modules(tenant_id, "disabled", "invoicing")

    assert await _daily_job(tenant_id) == {"records_erased": 0, "runs_failed": 0}
    preview = await _preview(app, CUSTOMER, customer["id"])
    assert preview["modules_off"] == ["invoicing"]
    assert SALES not in preview["preview"]["entities"]
    assert (await _raw_invoice(issued["id"]))["customer"] == "Eva Example"

    await _set_modules(tenant_id, "enabled", "invoicing")
    assert await _daily_job(tenant_id) == {"records_erased": 1, "runs_failed": 0}


async def test_a_supplier_works_the_same_way(world: dict[str, Any]) -> None:
    app = world["app"]
    supplier = await create_doc(app, SUPPLIER, {"supplier_name": "Sam Supplier", "tax_id": "TAX-1"})
    invoices = [
        await create_doc(
            app,
            PURCHASE,
            {
                "supplier": "Sam Supplier",
                "supplier_id": supplier["id"],
                "posting_date": f"{THIS_YEAR}-01-10",
                "lines": [{"item": "Paper", "qty": "1", "rate": "10", "tax_rate": "0"}],
                **COPY,
            },
        )
        for _ in range(2)
    ]
    response = await submit_doc(app, PURCHASE, invoices[0])
    assert response.status_code == 200, response.text

    run = await _anonymize(app, SUPPLIER, supplier["id"])

    assert (await _get(app, SUPPLIER, supplier["id"]))["tax_id"] is None
    kept = run["result"]["entities"][PURCHASE]["kept"]
    assert [item["name"] for item in kept] == [invoices[0]["name"]]
    issued = await _get(app, PURCHASE, invoices[0]["id"])
    assert (issued["supplier"], _copy(issued)) == ("Sam Supplier", COPY)
    draft = await _get(app, PURCHASE, invoices[1]["id"])
    assert (draft["supplier"], _copy(draft)) == (REDACTED, EMPTY)


async def test_an_invoice_chosen_itself_is_kept_as_well(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    issued = await _issued(app, customer)

    preview = await _preview(app, SALES, issued["id"], kind="document")
    assert preview["confirmation"] == "ANONYMIZE 0 ROWS"
    await _execute(app, preview)

    assert _copy(await _get(app, SALES, issued["id"])) == COPY


async def test_an_invoice_issued_after_the_preview_stops_the_run(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    draft = await _invoice(app, customer)
    preview = await _preview(app, CUSTOMER, customer["id"])
    assert (await submit_doc(app, SALES, draft)).status_code == 200

    response = await api_request(
        app,
        "POST",
        "/api/v1/compliance/anonymizations/execute",
        json={
            "run_id": preview["id"],
            "confirmation": preview["confirmation"],
            "scope": preview["asked"],
        },
    )

    assert response.status_code == 409, response.text
    assert _copy(await _get(app, SALES, draft["id"])) == COPY


async def test_the_data_export_has_the_copies(world: dict[str, Any]) -> None:
    app, customer = world["app"], world["customer"]
    invoices = [await _invoice(app, customer), await _issued(app, customer)]

    created = await api_request(
        app,
        "POST",
        "/api/v1/compliance/exports",
        json={"kind": "subject", "entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert created.status_code == 201, created.text
    job = f"/api/v1/compliance/exports/{created.json()['id']}"
    ran = await api_request(app, "POST", f"{job}/run")
    assert ran.status_code == 200, ran.text
    exported = (await api_request(app, "GET", f"{job}/download")).json()

    found = exported["linked"][f"{SALES}#customer_id"]
    assert {item["id"] for item in found} == {invoice["id"] for invoice in invoices}
    assert all(_copy(item) == COPY and item["customer"] == "Eva Example" for item in found)
