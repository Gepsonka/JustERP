"""Lead conversion unit tests on the SDK's in-memory double (issue #347).

No database and no API app: :func:`convert_lead_documents` runs against
``erp_core.testing.InMemoryDocuments``. These cover the conversion rules
(defaults, opt-outs, idempotency, validation, the write-grant gate and
tenant isolation); ``test_crm_convert.py`` keeps the end-to-end ``db``
coverage of grants, record rules and naming series on the real engine.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core import errors, sdk
from erp_core.sdk import EngineHandle
from erp_core.testing import InMemoryDocuments, memory_engine
from erp_crm import conversion
from erp_crm.conversion import (
    CONTACT,
    CUSTOMER,
    LEAD,
    OPPORTUNITY,
    ConvertLeadRequest,
    convert_lead_documents,
)


@pytest.fixture
def docs(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemoryDocuments]:
    """An empty in-memory engine, installed behind ``erp_core.sdk``."""

    async def update(
        connection: Any, table: Any, key: UUID, values: dict[str, Any], *, tenant_id: UUID
    ) -> dict[str, Any]:
        """What the write layer does to the lead's row, on its document."""
        [lead] = [doc for doc in backend.documents(tenant_id, LEAD) if doc["id"] == str(key)]
        stored = backend._table(tenant_id, LEAD)[lead["id"]]
        stored.update(
            {name: None if value is None else str(value) for name, value in values.items()}
        )
        return {"version": stored["version"]}

    async def emit_event(connection: Any, **event: Any) -> None:
        """The database test reads the event (``test_crm_convert.py``)."""

    monkeypatch.setattr(conversion, "update", update)
    monkeypatch.setattr(conversion, "emit_event", emit_event)
    backend = InMemoryDocuments(
        name_prefixes={LEAD: "LEAD", CUSTOMER: "CUST", CONTACT: "CONT", OPPORTUNITY: "OPP"}
    )
    with backend.install():
        yield backend


@pytest.fixture
def engine() -> EngineHandle:
    """The acting user in tenant A."""
    return memory_engine()


async def _lead(engine: EngineHandle, **values: Any) -> dict[str, Any]:
    return await sdk.create_document(
        engine, LEAD, {"lead_name": "Ada Lovelace", "company": "Analytical Engines", **values}
    )


async def test_convert_creates_customer_contact_and_opportunity(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    lead = await _lead(engine, email="ada@engines.example", phone="+1-415-555-0100")

    result = await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest())

    assert result.lead.id == UUID(lead["id"])
    assert result.opportunity.name.startswith("OPP-")
    assert result.customer is not None
    assert result.contact is not None
    [customer] = docs.documents(engine.tenant_id, CUSTOMER)
    assert customer["customer_name"] == "Analytical Engines"
    assert customer["kind"] == "Company"
    assert customer["email"] == "ada@engines.example"
    [contact] = docs.documents(engine.tenant_id, CONTACT)
    assert contact["customer"] == customer["id"]
    assert contact["is_primary"] is True
    [opportunity] = docs.documents(engine.tenant_id, OPPORTUNITY)
    assert opportunity["opportunity_name"] == "Analytical Engines Opportunity"
    assert opportunity["customer"] == customer["id"]
    assert opportunity["currency_code"] == "USD"
    stamped = await sdk.read_document(engine, LEAD, UUID(lead["id"]))
    assert stamped["status"] == "Qualified"
    assert stamped["converted_opportunity"] == opportunity["id"]
    assert stamped["converted_customer"] == customer["id"]
    assert stamped["converted_contact"] == contact["id"]
    assert stamped["version"] == lead["version"] + 1


async def test_person_lead_without_company_names_documents_after_the_lead(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    lead = await _lead(engine, company="  ")

    await convert_lead_documents(
        engine,
        UUID(lead["id"]),
        ConvertLeadRequest(expected_value=Decimal("1200.50"), currency_code="EUR"),
    )

    [customer] = docs.documents(engine.tenant_id, CUSTOMER)
    assert customer["customer_name"] == "Ada Lovelace"
    assert customer["kind"] == "Person"
    [opportunity] = docs.documents(engine.tenant_id, OPPORTUNITY)
    assert opportunity["opportunity_name"] == "Ada Lovelace Opportunity"
    assert opportunity["expected_value"] == "1200.50"
    assert opportunity["currency_code"] == "EUR"


async def test_second_conversion_is_a_conflict_pointing_at_the_records(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    lead = await _lead(engine)
    first = await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest())

    with pytest.raises(errors.ConflictError) as raised:
        await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest())

    assert raised.value.details["opportunity"] == {"id": str(first.opportunity.id)}
    assert first.customer is not None
    assert raised.value.details["customer"] == {"id": str(first.customer.id)}
    assert len(docs.documents(engine.tenant_id, OPPORTUNITY)) == 1


async def test_a_lead_changed_during_the_conversion_is_a_conflict(
    docs: InMemoryDocuments, engine: EngineHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = await _lead(engine)
    create = conversion.create_document

    async def create_while_somebody_edits(
        engine: EngineHandle, entity: str, values: dict[str, Any]
    ) -> dict[str, Any]:
        if entity == OPPORTUNITY:
            await sdk.patch_document(
                engine,
                LEAD,
                UUID(lead["id"]),
                {"version": lead["version"], "company": "Another company"},
            )
        return await create(engine, entity, values)

    monkeypatch.setattr(conversion, "create_document", create_while_somebody_edits)

    with pytest.raises(errors.ConflictError) as raised:
        await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest())

    assert raised.value.code == "stale_version"
    stored = await sdk.read_document(engine, LEAD, UUID(lead["id"]))
    assert stored.get("status") != "Qualified"
    assert stored.get("converted_opportunity") is None


async def test_existing_customer_is_linked_instead_of_created(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    existing = await sdk.create_document(engine, CUSTOMER, {"customer_name": "Babbage Ltd"})
    lead = await _lead(engine)

    result = await convert_lead_documents(
        engine,
        UUID(lead["id"]),
        ConvertLeadRequest(create_customer=False, customer_id=UUID(existing["id"])),
    )

    assert result.customer is not None
    assert result.customer.id == UUID(existing["id"])
    assert len(docs.documents(engine.tenant_id, CUSTOMER)) == 1
    [opportunity] = docs.documents(engine.tenant_id, OPPORTUNITY)
    assert opportunity["customer"] == existing["id"]


@pytest.mark.parametrize(
    ("options", "field"),
    [
        ({"customer_id": uuid4()}, "customer_id"),
        ({"create_customer": False}, "create_customer"),
        ({"create_customer": False, "create_contact": False}, "create_customer"),
    ],
)
async def test_contradictory_options_are_validation_errors(
    docs: InMemoryDocuments, engine: EngineHandle, options: dict[str, Any], field: str
) -> None:
    lead = await _lead(engine)

    with pytest.raises(errors.ValidationError) as raised:
        await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest(**options))

    assert raised.value.field_errors[0]["field"] == field
    assert docs.documents(engine.tenant_id, OPPORTUNITY) == []


async def test_no_write_grant_on_the_lead_is_forbidden(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    lead = await _lead(engine)
    docs.deny(LEAD, "write")

    with pytest.raises(errors.PermissionDenied):
        await convert_lead_documents(engine, UUID(lead["id"]), ConvertLeadRequest())

    assert docs.documents(engine.tenant_id, CUSTOMER) == []


async def test_another_tenants_lead_and_customer_are_not_found(
    docs: InMemoryDocuments, engine: EngineHandle
) -> None:
    lead = await _lead(engine)
    customer = await sdk.create_document(engine, CUSTOMER, {"customer_name": "Babbage Ltd"})
    stranger = memory_engine()

    with pytest.raises(errors.NotFound):
        await convert_lead_documents(stranger, UUID(lead["id"]), ConvertLeadRequest())

    own_lead = await _lead(stranger)
    with pytest.raises(errors.NotFound):
        await convert_lead_documents(
            stranger,
            UUID(own_lead["id"]),
            ConvertLeadRequest(create_customer=False, customer_id=UUID(customer["id"])),
        )
    assert docs.documents(stranger.tenant_id, OPPORTUNITY) == []
    assert docs.documents(engine.tenant_id, OPPORTUNITY) == []
