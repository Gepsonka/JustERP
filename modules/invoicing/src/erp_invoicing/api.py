"""Invoicing module API routes: order/delivery conversions (issue #60).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/invoicing`` plus the stable ``api_prefix``
(``/api/v1/invoicing``) with the router-level auth, tenant, rate-limit
and enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.11, §10.6).

Endpoints:

- ``POST /sales-orders/{id}/make-invoice``: draft a Sales Invoice for
  the unbilled quantities of a submitted Sales Order (partial billing
  allowed; a fully billed order is a 409).
- ``POST /delivery-notes/{id}/make-invoice``: bill a submitted Delivery
  Note, capped by both the delivery line and its order line.
- ``POST /purchase-orders/{id}/make-invoice`` and
  ``POST /purchase-receipts/{id}/make-invoice``: the purchasing mirrors.
- ``GET /base-currency``: the base currency in force and what decides it,
  for the settings page while the field is blank (issue #443).
- ``GET /sales-invoices/{id}/hints`` and
  ``GET /customers/{id}/billing-details``: what a draft lacks, and what
  choosing a customer fills in (issue #527).

The four conversion routes share one handler driven by :class:`SourceSpec`
(``sources.py``). Sales and Purchasing stay optional (§9.12): each
route refuses with a clear 400 when its source module is not enabled,
and every invoice is created through the single write path
(``create_document``) so grants, validation, audit and the outbox
behave exactly like the generic API. The route requires the source
``read`` grant and judges the caller's ``write`` grant against the
loaded source, like the CRM/sales conversions; the invoice ``create``
grant applies in the write path. The quantities only count as billed
once the invoice line exists (a draft allocates, a cancelled invoice
frees). The route locks the source lines before it reads the remainder, so
simultaneous requests see each other's drafts (issue #456), and the submit
hook re-checks it under the same lock, so nothing is ever invoiced twice.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from datetime import date
from decimal import Decimal
from itertools import batched
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.competing_drafts import competing_drafts
from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    create_document,
    ensure_document_right,
    get_engine_registries,
    list_documents,
    read_document,
)
from erp_core.sdk.http import repeat_safe
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from erp_invoicing.buyer import UNIT_LIMIT, customer_record, invoice_address
from erp_invoicing.currency import DEFAULT_CURRENCY, resolve_base_currency
from erp_invoicing.hints import draft_hints
from erp_invoicing.kinds import INVOICE_SETTINGS, PURCHASE_INVOICE, SALES_INVOICE
from erp_invoicing.ledger_currency import ledger_has_entries
from erp_invoicing.sources import (
    PURCHASE_ORDER,
    PURCHASE_RECEIPT,
    SALES_DELIVERY_NOTE,
    SALES_ORDER,
    OverBilledError,
    SourceSpec,
    item_infos,
    lock_source,
    open_lines,
    party_name,
    select_open_lines,
    source_for,
    source_service,
)

__all__ = ["router"]

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

#: Module router with paths relative to the mount point (``ARCHITECTURE.md`` §10.6).
router = APIRouter()

#: Rows a list answers at most.
_PAGE: Final = 200


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle.for_request(ctx, tx, registries)


async def _require_feature(engine: EngineHandle, *, spec: SourceSpec) -> None:
    """Refuse a conversion when its source module is not enabled (§9.12)."""
    if not await engine.features.available(spec.feature):
        raise errors.ValidationError(
            f"{spec.module_label} is not enabled for this tenant",
            field_errors=[
                {
                    "field": "docstatus",
                    "message": f"enable the {spec.module_label} module to invoice with it",
                }
            ],
        )


class InvoiceLineSelection(BaseModel):
    """One source line and the quantity to invoice."""

    model_config = ConfigDict(extra="forbid")

    line: UUID = Field(description="Source line id (order, delivery or receipt line)")
    qty: Decimal = Field(gt=0, description="Quantity to invoice (over-billing is refused)")


class MakeInvoiceRequest(BaseModel):
    """Options shared by the four conversion routes.

    Omit ``lines`` to invoice everything still open; pass explicit lines
    for a partial invoice. ``exchange_rate`` overrides the Currency Rate
    quote for a foreign-currency invoice (validated to six decimals).
    """

    model_config = ConfigDict(extra="forbid")

    posting_date: date | None = Field(
        default=None, description="Invoice date (default: source date)"
    )
    due_date: date | None = Field(default=None, description="Payment due date")
    exchange_rate: Decimal | None = Field(
        default=None, gt=0, description="Invoice-to-base exchange rate (optional override)"
    )
    lines: list[InvoiceLineSelection] | None = Field(
        default=None, description="Partial invoice lines (default: all open quantities)"
    )


class MadeRef(BaseModel):
    """Pointer to one document read or created by the action."""

    id: UUID = Field(description="Document id")
    name: str = Field(description="Document name (naming-series value)")
    version: int = Field(description="Document version for the next write")


class MadeInvoiceResponse(BaseModel):
    """The drafted invoice plus the source document it bills."""

    invoice: MadeRef = Field(description="The created draft invoice")
    source: MadeRef = Field(description="The source document being invoiced")


def _source_date(document: Mapping[str, Any], field: str) -> date:
    """A source document's date column (already a date or its ISO text)."""
    value = document.get(field)
    return value if isinstance(value, date) else date.fromisoformat(str(value))


async def _readable(engine: EngineHandle, entity_key: str, ids: Collection[str]) -> set[str]:
    """Which of the documents or lines ``ids`` the caller may read."""
    found: set[str] = set()
    for some in batched(sorted(ids), _PAGE):
        try:
            page = await list_documents(
                engine,
                entity_key,
                filters=json.dumps({"field": "id", "op": "in", "value": some}),
                fields="id",
                order_by="id",
                limit=_PAGE,
            )
        except errors.PermissionDenied:
            return set()
        found.update(str(item["id"]) for item in page["items"])
    return found


def _line_payload(
    spec: SourceSpec, row: Mapping[str, Any], items: Mapping[str, Any], order_lines: set[str]
) -> dict[str, Any]:
    """Turn one open source line into an invoice line payload.

    An order conversion links the order line itself; a delivery/receipt
    conversion links the document line, and the order line it fulfils if that
    is one of ``order_lines``.
    """
    item_id = str(row["item"])
    info = items.get(item_id)
    payload: dict[str, Any] = {
        "item": info.item_name if info is not None else item_id,
        "item_id": item_id,
        "qty": str(row["qty"]),
        "rate": str(row.get("rate") or 0),
    }
    # A unit too long for an invoice stays off it; a hint says so.
    if info is not None and info.uom and len(info.uom) <= UNIT_LIMIT:
        payload["uom"] = info.uom
    # Shown on the invoice line, so the customer sees what the order promised.
    if row["discount_percent"]:
        payload["discount_percent"] = str(row["discount_percent"])
    # A source order's default 0% is not a deliberate line override: omit it
    # so the tax provider (or the simple fallback) applies its own rules.
    tax_rate = row.get("tax_rate")
    if tax_rate not in (None, "") and Decimal(str(tax_rate)) != 0:
        payload["tax_rate"] = str(tax_rate)
    document = spec.document
    if document is not None:
        payload[document.line_field] = str(row["id"])
        if str(row.get("linked_order")) in order_lines:
            payload[spec.order_line_field] = str(row["linked_order"])
    else:
        payload[spec.order_line_field] = str(row["id"])
    return payload


async def _order_currency(
    connection: Any, *, tenant_id: UUID, spec: SourceSpec, order_id: UUID, services: Any
) -> str | None:
    """The source order's currency (receipts do not carry one themselves)."""
    headers = await source_service(spec, services).headers(
        connection, tenant_id=tenant_id, level="order", ids=[order_id]
    )
    header = headers.get(order_id)
    value = header.currency_code if header is not None else None
    return str(value) if value is not None else None


async def _read_source(engine: EngineHandle, spec: SourceSpec, source_id: UUID) -> dict[str, Any]:
    """The source document, submitted and one the caller may write; refused otherwise."""
    source = await read_document(engine, spec.source_key, source_id)
    await ensure_document_right(engine, spec.source_key, "write", source)
    if int(source.get("docstatus", 0)) != 1:
        raise errors.ValidationError(
            f"{spec.source_key} {source['name']} is not submitted",
            field_errors=[{"field": "docstatus", "message": "submit the source before invoicing"}],
        )
    return source


async def _make_invoice(
    *,
    tx: TransactionContext,
    engine: EngineHandle,
    source_name: str,
    source_id: UUID,
    body: MakeInvoiceRequest,
) -> MadeInvoiceResponse:
    """Create one invoice draft for the selected lines of one source document."""
    spec = source_for(source_name)
    await _require_feature(engine, spec=spec)
    # Only a source this caller can invoice is locked, and what held a moment
    # ago may no longer hold once the lock is there (issue #456).
    await _read_source(engine, spec, source_id)
    await lock_source(
        tx.connection,
        tenant_id=engine.tenant_id,
        spec=spec,
        source_id=source_id,
        services=engine.services,
    )
    source = await _read_source(engine, spec, source_id)
    still_open = await open_lines(
        tx.connection,
        tenant_id=engine.tenant_id,
        spec=spec,
        source_id=source_id,
        services=engine.services,
    )
    if not still_open.lines:
        conflict = errors.ConflictError(
            f"{spec.source_key} {source['name']} has nothing left to invoice",
            code="invoicing.error.nothing_to_invoice",
            params={
                "document": source["name"],
                **await competing_drafts(
                    engine, spec.invoice_kind.entity, set().union(*still_open.drafts.values())
                ),
            },
        )
        conflict.details["source"] = {"id": str(source_id)}
        raise conflict
    try:
        chosen = select_open_lines(
            spec,
            still_open,
            None
            if body.lines is None
            else [{"line": str(line.line), "qty": line.qty} for line in body.lines],
        )
    except OverBilledError as exc:
        drafts = still_open.drafts.get(exc.line, set()) if exc.line is not None else set()
        exc.params.update(await competing_drafts(engine, spec.invoice_kind.entity, drafts))
        raise
    document = spec.document
    if document is not None:
        order_id = UUID(str(source[document.order_column]))
        currency = source.get("currency_code") or await _order_currency(
            tx.connection,
            tenant_id=engine.tenant_id,
            spec=spec,
            order_id=order_id,
            services=engine.services,
        )
    else:
        order_id = UUID(str(source["id"]))
        currency = source.get("currency_code")
    party_id = source.get(spec.party_field)
    name = await party_name(
        tx.connection,
        tenant_id=engine.tenant_id,
        spec=spec,
        party_id=party_id,
        services=engine.services,
    )
    items = await item_infos(
        tx.connection,
        tenant_id=engine.tenant_id,
        item_ids=[row["item"] for row in chosen],
        services=engine.services,
    )
    values: dict[str, Any] = {
        spec.party_field: name or (str(party_id) if party_id is not None else ""),
        "posting_date": body.posting_date or _source_date(source, spec.date_field),
        "currency_code": currency or DEFAULT_CURRENCY,
        "source_reference": source["name"],
    }
    order_lines: set[str] = set()
    if document is None:
        values[spec.order_header_field] = str(order_id)
    else:
        values[document.header_field] = str(source_id)
        values["delivery_date"] = _source_date(source, spec.date_field)
        # Whoever may not read the order gets an invoice that does not name it.
        # The delivery or receipt line alone counts against the order as well.
        if await _readable(engine, spec.order_key, {str(order_id)}):
            values[spec.order_header_field] = str(order_id)
            order_lines = await _readable(
                engine,
                spec.order_line_key,
                {str(row["linked_order"]) for row in chosen if row.get("linked_order")},
            )
    values["lines"] = [_line_payload(spec, row, items, order_lines) for row in chosen]
    if party_id is not None:
        values[spec.party_id_field] = str(party_id)
    if body.due_date is not None:
        values["due_date"] = body.due_date
    if body.exchange_rate is not None:
        values["exchange_rate"] = body.exchange_rate
    invoice = await create_document(engine, spec.invoice_kind.entity, values)
    return MadeInvoiceResponse(
        invoice=MadeRef(id=invoice["id"], name=invoice["name"], version=invoice["version"]),
        source=MadeRef(id=source_id, name=str(source["name"]), version=source["version"]),
    )


class BaseCurrencyResponse(BaseModel):
    """The base currency in force, and what decides it."""

    model_config = ConfigDict(extra="forbid")

    currency: str
    source: Literal["settings", "company", "country_pack", "default"] = Field(
        description="Invoice Settings, the company's Currency, the pack of its country, or the"
        " USD default, which nobody chose"
    )
    company: str | None = Field(description="The company that decides, when one does")
    ledger_has_entries: bool = Field(
        description="With entries a chosen currency is final; after the default, one choice is"
        " left, and the existing amounts then count as being in it"
    )


@router.get(
    "/base-currency",
    response_model=BaseCurrencyResponse,
    summary="The base currency in force and what decides it",
    operation_id="invoicing_base_currency",
    responses={403: {"description": "No read grant on Invoice Settings"}},
)
async def get_base_currency(
    ctx: Annotated[RequestContext, Depends(require_permission(INVOICE_SETTINGS, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> BaseCurrencyResponse:
    """The currency the next posting uses, also while Invoice Settings names none."""
    engine = _engine(ctx, tx, registries)
    found = await resolve_base_currency(
        tx.connection,
        tenant_id=engine.tenant_id,
        services=engine.services,
        features=engine.features,
    )
    return BaseCurrencyResponse(
        currency=found.code,
        source=found.source,
        company=found.company,
        ledger_has_entries=await ledger_has_entries(tx.connection, tenant_id=engine.tenant_id),
    )


class HintOut(BaseModel):
    """One hint about a draft: a catalog key and what its text names."""

    model_config = ConfigDict(extra="forbid")

    code: str
    params: dict[str, str] = Field(default_factory=dict)


class DraftHintsResponse(BaseModel):
    """What a draft invoice lacks; nothing of it stops the submit."""

    model_config = ConfigDict(extra="forbid")

    hints: list[HintOut]


@router.get(
    "/sales-invoices/{invoice_id}/hints",
    response_model=DraftHintsResponse,
    summary="What a draft sales invoice still lacks",
    operation_id="invoicing_sales_invoice_hints",
    responses={
        403: {"description": "No read grant on sales invoices"},
        404: {"description": "Unknown invoice in this tenant"},
    },
)
async def get_sales_invoice_hints(
    invoice_id: UUID,
    ctx: Annotated[RequestContext, Depends(require_permission(SALES_INVOICE, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> DraftHintsResponse:
    """Hints on a draft (missing address, tax number); none once it is submitted."""
    engine = _engine(ctx, tx, registries)
    invoice = await read_document(engine, SALES_INVOICE, invoice_id)
    if int(invoice["docstatus"]) != 0:
        return DraftHintsResponse(hints=[])
    return DraftHintsResponse(
        hints=[
            HintOut(code=hint.code, params=dict(hint.params))
            for hint in await draft_hints(engine, invoice)
        ]
    )


class BillingDetailsResponse(BaseModel):
    """What a new sales invoice takes over from a customer record."""

    model_config = ConfigDict(extra="forbid")

    customer: str | None
    tax_number: str | None
    party_address_line1: str | None
    party_address_line2: str | None
    party_postal_code: str | None
    party_city: str | None
    party_address_country: str | None


@router.get(
    "/customers/{customer_id}/billing-details",
    response_model=BillingDetailsResponse,
    summary="The details an invoice takes over from a customer",
    operation_id="invoicing_customer_billing_details",
    responses={
        403: {"description": "No read grant on sales invoices"},
        404: {"description": "Unknown customer, one you may not read, or CRM is not enabled"},
    },
)
async def get_billing_details(
    customer_id: UUID,
    ctx: Annotated[RequestContext, Depends(require_permission(SALES_INVOICE, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> BillingDetailsResponse:
    """For the form: what choosing this customer fills in, before anything is saved."""
    engine = _engine(ctx, tx, registries)
    record = await customer_record(engine, engine.features, engine.services, customer_id)
    if record is None:
        raise errors.NotFound(f"Unknown customer {customer_id}")
    return BillingDetailsResponse(
        customer=record.name, tax_number=record.tax_id, **invoice_address(record)[0]
    )


@router.post(
    "/sales-orders/{order_id}/make-invoice",
    response_model=MadeInvoiceResponse,
    status_code=201,
    summary="Draft a sales invoice for a submitted sales order",
    operation_id="invoicing_sales_order_make_invoice",
    responses={
        400: {"description": "Order not submitted, over-billing, bad options or Sales disabled"},
        403: {"description": "No read grant on orders, or no write grant on this order"},
        404: {"description": "Unknown order in this tenant"},
        409: {"description": "Order already fully invoiced"},
    },
)
@repeat_safe({"invoice": SALES_INVOICE, "source": SALES_ORDER})
async def make_invoice_from_sales_order(
    order_id: UUID,
    body: MakeInvoiceRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(SALES_ORDER, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> MadeInvoiceResponse:
    """Draft one sales invoice for the unbilled quantities of a sales order."""
    return await _make_invoice(
        tx=tx,
        engine=_engine(ctx, tx, registries),
        source_name="sales-order",
        source_id=order_id,
        body=body,
    )


@router.post(
    "/delivery-notes/{note_id}/make-invoice",
    response_model=MadeInvoiceResponse,
    status_code=201,
    summary="Draft a sales invoice for a submitted delivery note",
    operation_id="invoicing_delivery_note_make_invoice",
    responses={
        400: {"description": "Note not submitted, over-billing, bad options or Sales disabled"},
        403: {"description": "No read grant on delivery notes, or no write grant on this note"},
        404: {"description": "Unknown delivery note in this tenant"},
        409: {"description": "Delivery note already fully invoiced"},
    },
)
@repeat_safe({"invoice": SALES_INVOICE, "source": SALES_DELIVERY_NOTE})
async def make_invoice_from_delivery_note(
    note_id: UUID,
    body: MakeInvoiceRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(SALES_DELIVERY_NOTE, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> MadeInvoiceResponse:
    """Draft one sales invoice for the unbilled quantities of a delivery note."""
    return await _make_invoice(
        tx=tx,
        engine=_engine(ctx, tx, registries),
        source_name="delivery-note",
        source_id=note_id,
        body=body,
    )


@router.post(
    "/purchase-orders/{order_id}/make-invoice",
    response_model=MadeInvoiceResponse,
    status_code=201,
    summary="Draft a purchase invoice for a submitted purchase order",
    operation_id="invoicing_purchase_order_make_invoice",
    responses={
        400: {"description": "Order not submitted, over-billing or Purchasing disabled"},
        403: {"description": "No read grant on orders, or no write grant on this order"},
        404: {"description": "Unknown order in this tenant"},
        409: {"description": "Order already fully invoiced"},
    },
)
@repeat_safe({"invoice": PURCHASE_INVOICE, "source": PURCHASE_ORDER})
async def make_invoice_from_purchase_order(
    order_id: UUID,
    body: MakeInvoiceRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(PURCHASE_ORDER, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> MadeInvoiceResponse:
    """Draft one purchase invoice for the unbilled quantities of a purchase order."""
    return await _make_invoice(
        tx=tx,
        engine=_engine(ctx, tx, registries),
        source_name="purchase-order",
        source_id=order_id,
        body=body,
    )


@router.post(
    "/purchase-receipts/{receipt_id}/make-invoice",
    response_model=MadeInvoiceResponse,
    status_code=201,
    summary="Draft a purchase invoice for a submitted purchase receipt",
    operation_id="invoicing_purchase_receipt_make_invoice",
    responses={
        400: {"description": "Receipt not submitted, over-billing or Purchasing disabled"},
        403: {"description": "No read grant on receipts, or no write grant on this receipt"},
        404: {"description": "Unknown receipt in this tenant"},
        409: {"description": "Receipt already fully invoiced"},
    },
)
@repeat_safe({"invoice": PURCHASE_INVOICE, "source": PURCHASE_RECEIPT})
async def make_invoice_from_purchase_receipt(
    receipt_id: UUID,
    body: MakeInvoiceRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(PURCHASE_RECEIPT, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> MadeInvoiceResponse:
    """Draft one purchase invoice for the unbilled quantities of a receipt."""
    return await _make_invoice(
        tx=tx,
        engine=_engine(ctx, tx, registries),
        source_name="purchase-receipt",
        source_id=receipt_id,
        body=body,
    )
