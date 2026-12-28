"""CRM lead conversion tests (issue #47).

End-to-end coverage of ``POST /api/v1/m/crm/leads/{id}/convert``: the
happy path, idempotency (409 pointing at the created records),
cross-tenant isolation (404), the owner-aware permission matrix, link
reuse through ``customer_id``, and validation of every option.
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from crm_helpers import ADMIN_DSN, api_request, app_for
from erp_core.sdk import forget_copies
from erp_core.testing import check_repeated_post

pytestmark = pytest.mark.db

CONVERT = "/api/v1/m/crm/leads/{id}/convert"


async def _create(app: Any, entity: str, values: dict[str, Any]) -> dict[str, Any]:
    response = await api_request(app, "POST", f"/api/v1/resource/{entity}", json=values)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _seed_lead(app: Any, **overrides: Any) -> dict[str, Any]:
    values = {"lead_name": "Ada Lovelace", "company": "Analytical Engines"}
    values.update(overrides)
    return await _create(app, "crm.Lead", values)


async def _convert(app: Any, lead_id: str, body: dict[str, Any] | None = None) -> Any:
    return await api_request(app, "POST", CONVERT.format(id=lead_id), json=(body or {}))


async def test_convert_creates_opportunity_customer_and_contact(
    crm_tenants: dict[str, Any],
) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app, email="ada@engines.example", phone="+1-415-555-0100")

    response = await _convert(app, lead["id"])

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["lead"]["id"] == lead["id"]
    assert body["opportunity"]["name"].startswith("OPP-")
    assert body["customer"]["name"].startswith("CUST-")
    assert body["contact"]["name"].startswith("CONT-")

    reread = await api_request(app, "GET", f"/api/v1/resource/crm.Lead/{lead['id']}")
    assert reread.status_code == 200, reread.text
    updated = reread.json()
    assert updated["status"] == "Qualified"
    assert updated["converted_opportunity"] == body["opportunity"]["id"]
    assert updated["converted_customer"] == body["customer"]["id"]
    assert updated["converted_contact"] == body["contact"]["id"]

    for field in ("converted_opportunity", "converted_customer", "converted_contact"):
        emptied = await api_request(
            app,
            "PATCH",
            f"/api/v1/resource/crm.Lead/{lead['id']}",
            json={"version": updated["version"], field: None},
        )
        assert emptied.status_code == 400, emptied.text
        assert [error["field"] for error in emptied.json()["errors"]] == [field]

    customer = await api_request(
        app, "GET", f"/api/v1/resource/crm.Customer/{body['customer']['id']}"
    )
    assert customer.status_code == 200, customer.text
    assert customer.json()["customer_name"] == "Analytical Engines"
    assert customer.json()["kind"] == "Company"
    assert customer.json()["status"] == "Active"


async def test_convert_is_idempotent_with_record_pointers(
    crm_tenants: dict[str, Any],
) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)
    first = await _convert(app, lead["id"])
    assert first.status_code == 201, first.text
    created = first.json()

    second = await _convert(app, lead["id"])

    assert second.status_code == 409
    body = second.json()
    assert body["type"] == "conflict"
    assert body["details"]["opportunity"]["id"] == created["opportunity"]["id"]
    assert body["details"]["customer"]["id"] == created["customer"]["id"]
    assert body["details"]["contact"]["id"] == created["contact"]["id"]


async def test_convert_of_another_tenants_lead_is_404(
    crm_tenants: dict[str, Any],
) -> None:
    mine = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    theirs = app_for(crm_tenants["other"], ("Tenant Admin",))
    lead = await _seed_lead(theirs)

    response = await _convert(mine, lead["id"])

    assert response.status_code == 404


async def test_convert_into_existing_customer(crm_tenants: dict[str, Any]) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _create(app, "crm.Customer", {"customer_name": "Existing Co"})
    lead = await _seed_lead(app)

    response = await _convert(
        app, lead["id"], {"create_customer": False, "customer_id": customer["id"]}
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["customer"]["id"] == customer["id"]
    assert body["contact"] is not None
    opportunity = await api_request(
        app, "GET", f"/api/v1/resource/crm.Opportunity/{body['opportunity']['id']}"
    )
    assert opportunity.json()["customer"] == customer["id"]
    contact = await api_request(app, "GET", f"/api/v1/resource/crm.Contact/{body['contact']['id']}")
    assert contact.json()["customer"] == customer["id"]


async def test_convert_without_customer_is_rejected(crm_tenants: dict[str, Any]) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)

    response = await _convert(app, lead["id"], {"create_customer": False})

    assert response.status_code == 400


async def test_convert_honours_option_overrides(crm_tenants: dict[str, Any]) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)

    response = await _convert(
        app,
        lead["id"],
        {
            "opportunity_name": "Big deal",
            "expected_value": "12000.50",
            "currency_code": "EUR",
            "expected_close_date": "2026-12-31",
            "probability": "42.5",
            "customer_name": "Renamed Co",
            "contact_name": "Grace Hopper",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    opportunity = await api_request(
        app, "GET", f"/api/v1/resource/crm.Opportunity/{body['opportunity']['id']}"
    )
    assert opportunity.json()["opportunity_name"] == "Big deal"
    assert str(opportunity.json()["expected_value"]) == "12000.50"
    assert opportunity.json()["currency_code"] == "EUR"
    assert opportunity.json()["expected_close_date"].startswith("2026-12-31")
    assert str(opportunity.json()["probability"]) == "42.5"
    customer = await api_request(
        app, "GET", f"/api/v1/resource/crm.Customer/{body['customer']['id']}"
    )
    assert customer.json()["customer_name"] == "Renamed Co"
    contact = await api_request(app, "GET", f"/api/v1/resource/crm.Contact/{body['contact']['id']}")
    assert contact.json()["contact_name"] == "Grace Hopper"


async def test_convert_rejects_bad_probability(crm_tenants: dict[str, Any]) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)

    response = await _convert(app, lead["id"], {"probability": "150"})

    assert response.status_code == 400


async def test_seller_converts_own_lead_but_not_others(
    crm_tenants: dict[str, Any],
) -> None:
    admin = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    seller = app_for(crm_tenants["users"]["seller"], ("Sales User",))
    own = await _seed_lead(seller, lead_name="Own lead")
    others = await _seed_lead(admin, lead_name="Admin lead")

    own_response = await _convert(seller, own["id"])
    assert own_response.status_code == 201, own_response.text

    others_response = await _convert(seller, others["id"])
    assert others_response.status_code == 403


async def test_convert_requires_a_grant(crm_tenants: dict[str, Any]) -> None:
    admin = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    visitor = app_for(crm_tenants["users"]["visitor"], ("Visitor",))
    lead = await _seed_lead(admin)

    response = await _convert(visitor, lead["id"])

    assert response.status_code == 403


async def test_conversion_is_audited(crm_tenants: dict[str, Any]) -> None:
    import asyncpg
    from crm_helpers import ADMIN_DSN

    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)
    response = await _convert(app, lead["id"])
    assert response.status_code == 201, response.text
    created = response.json()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await admin.fetch(
            "SELECT entity, document_id FROM audit.change_log WHERE tenant_id = $1",
            crm_tenants["tenant_id"],
        )
        # The audit trigger records `schema.table` (not the metadata key).
        seen = {(row["entity"], str(row["document_id"])) for row in rows}
        assert ("crm.lead", lead["id"]) in seen
        assert ("crm.opportunity", created["opportunity"]["id"]) in seen
        assert ("crm.customer", created["customer"]["id"]) in seen
        assert ("crm.contact", created["contact"]["id"]) in seen
    finally:
        await admin.close()


async def test_the_event_names_what_was_created_and_the_final_version(
    crm_tenants: dict[str, Any],
) -> None:
    import json

    import asyncpg
    from crm_helpers import ADMIN_DSN

    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)
    created = (await _convert(app, lead["id"])).json()
    reread = await api_request(app, "GET", f"/api/v1/resource/crm.Lead/{lead['id']}")

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await admin.fetch(
            "SELECT payload FROM events.outbox WHERE tenant_id = $1 AND document_id = $2"
            " AND event_type = 'crm.Lead.updated'",
            crm_tenants["tenant_id"],
            uuid.UUID(lead["id"]),
        )
    finally:
        await admin.close()
    payloads = sorted((json.loads(row["payload"]) for row in rows), key=lambda p: p["version"])
    last = payloads[-1]
    assert last["version"] == reread.json()["version"]
    assert last["values"] == {
        "status": "Qualified",
        "converted_customer": created["customer"]["id"],
        "converted_contact": created["contact"]["id"],
        "converted_opportunity": created["opportunity"]["id"],
    }
    assert last["docstatus"] == 0
    assert last["actor"] == str(crm_tenants["users"]["admin"]["user_id"])


async def test_a_conversion_whose_answer_got_lost_can_be_sent_again(
    crm_tenants: dict[str, Any],
) -> None:
    app = app_for(crm_tenants["users"]["admin"], ("Tenant Admin",))
    lead = await _seed_lead(app)
    await check_repeated_post(
        app,
        CONVERT.format(id=lead["id"]),
        {},
        dsn=ADMIN_DSN,
        member=crm_tenants["users"]["admin"],
        entities=("crm.Lead", "crm.Opportunity", "crm.Customer", "crm.Contact"),
    )
    assert (await _convert(app, lead["id"])).status_code == 409


async def test_a_conversion_whose_answer_is_gone_leads_to_the_opportunity(
    crm_tenants: dict[str, Any],
) -> None:
    """The web app opens the first record: what was made, not the lead one came from."""
    admin = crm_tenants["users"]["admin"]
    app = app_for(admin, ("Tenant Admin",))
    lead = await _seed_lead(app)
    path, headers = CONVERT.format(id=lead["id"]), {"Idempotency-Key": uuid.uuid4().hex}
    made = await api_request(app, "POST", path, json={}, headers=headers)
    assert made.status_code == 201, made.text
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        records = {"crm.Lead": [UUID(lead["id"])]}
        await forget_copies(connection, tenant_id=admin["tenant_id"], records=records)
    finally:
        await connection.close()
    again = await api_request(app, "POST", path, json={}, headers=headers)
    assert again.status_code == 410, again.text
    opportunity = {"entity": "crm.Opportunity", "id": made.json()["opportunity"]["id"]}
    assert again.json()["details"]["records"][0] == opportunity
