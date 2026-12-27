"""Invoice sources: order/delivery conversions and over-billing guards.

Sales and purchase invoices may be created from a submitted order or a
delivery/receipt, entirely or partially. Nothing may be invoiced twice:
every invoice line that carries a source line id counts against that
source line's quantity, and a line that names only a delivery/receipt
line counts against the order line that line delivers/receives too
(the order quantity is derived server-side, never trusted from the
stored data). The open remainder is the source quantity minus the
quantity billed by every non-cancelled invoice (drafts allocate,
cancelled invoices free their quantities) minus what this invoice adds.
Drafting from a source and submitting both lock the source rows before
they read the remainder (:func:`lock_source_lines`), so two concurrent
invoices cannot both take it, and refuse a quantity above it with an error
that says which drafts are in the way (issue #456).

One :class:`SourceSpec` describes each of the four sources (sales
order/delivery, purchase order/receipt), so the open-line queries, the
over-billing validation and the conversion headers share one
implementation and one test matrix. Sales, Purchasing and Inventory are
optional feature dependencies (``ARCHITECTURE.md`` §9.12): source rows
come from the owner's ``<module>.invoice_sources`` service (and item
names from ``inventory.items``), only while that feature is available.
Nothing here reads another module's tables or imports its package; the
billed quantities come from this module's own invoice lines and are
summed in Python per source line, in one query per check.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.competing_drafts import NO_DRAFTS
from erp_core.services import get_service_registry

from erp_invoicing.kinds import (
    INVOICE_KINDS,
    PURCHASE_INVOICE,
    SALES_INVOICE,
    InvoiceKind,
)
from erp_invoicing.money import to_decimal

__all__ = [
    "CUSTOMER",
    "ITEM",
    "PURCHASE_ORDER",
    "PURCHASE_RECEIPT",
    "SALES_DELIVERY_NOTE",
    "SALES_ORDER",
    "SOURCES",
    "SUPPLIER",
    "Billed",
    "BilledLine",
    "DocumentLevel",
    "OpenLines",
    "OverBilledError",
    "SourceSpec",
    "billed_lines",
    "billed_quantities",
    "document_source",
    "item_infos",
    "lock_source",
    "lock_source_lines",
    "open_lines",
    "parse_id",
    "party_name",
    "select_open_lines",
    "source_for",
    "source_service",
]

SALES_ORDER: Final = "sales.SalesOrder"
SALES_DELIVERY_NOTE: Final = "sales.DeliveryNote"
PURCHASE_ORDER: Final = "purchasing.PurchaseOrder"
PURCHASE_RECEIPT: Final = "purchasing.PurchaseReceipt"
CUSTOMER: Final = "crm.Customer"
SUPPLIER: Final = "purchasing.Supplier"
ITEM: Final = "inventory.Item"

#: Whether a source is invoiced from its order lines or from a document.
SourceLevel = Literal["order", "document"]


@dataclass(frozen=True, slots=True)
class DocumentLevel:
    """The delivery/receipt level of a source: how invoices reference it."""

    label: str
    header_field: str
    line_field: str
    order_column: str


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """One source document kind and its two invoicing levels.

    ``level`` is ``order`` (invoice directly from the order lines) or
    ``document`` (invoice from a delivery/receipt, whose lines link the
    order lines they fulfil). ``billing_spec`` is the document-level spec
    of the same invoice kind: its fields derive an invoice line's
    effective order line (its own order link when present, otherwise the
    link of the delivery/receipt line it names). Every check uses that
    one derivation, so a hand-built delivery-only line can never escape
    the order-line cap. ``feature`` names the owner's
    ``invoice_sources`` service, which is also the availability gate.
    """

    name: str
    invoice_kind: InvoiceKind
    feature: str
    module_label: str
    source_key: str
    party_entity: str
    party_field: str
    party_id_field: str
    date_field: str
    level: SourceLevel
    order_key: str
    order_line_key: str
    order_label: str
    order_header_field: str
    order_line_field: str
    document: DocumentLevel | None = None

    @property
    def document_level(self) -> bool:
        """Whether this source is a delivery/receipt (two levels)."""
        return self.level == "document"

    @property
    def billing_spec(self) -> SourceSpec:
        """The document-level spec that derives the effective order line.

        Order-level conversion specs have no delivery/receipt header, so
        the open-line and billing checks borrow the sibling document
        spec of the same invoice kind; a document spec is its own.
        """
        if self.document is not None:
            return self
        return document_source(self.invoice_kind)


_SALES_KIND = INVOICE_KINDS[SALES_INVOICE]
_PURCHASE_KIND = INVOICE_KINDS[PURCHASE_INVOICE]

#: Which document-level spec derives the billing of each invoice kind.
_DOCUMENT_SOURCE: Final = {
    SALES_INVOICE: "delivery-note",
    PURCHASE_INVOICE: "purchase-receipt",
}

#: The source services (and features) of Sales and Purchasing.
SALES_SOURCES: Final = "sales.invoice_sources"
PURCHASE_SOURCES: Final = "purchasing.invoice_sources"
#: Inventory's item lookups (item display names on converted lines).
ITEMS_SERVICE: Final = "inventory.items"

_SALES_ORDER: Final = SourceSpec(
    name="sales-order",
    invoice_kind=_SALES_KIND,
    feature=SALES_SOURCES,
    module_label="Sales",
    source_key=SALES_ORDER,
    party_entity=CUSTOMER,
    party_field="customer",
    party_id_field="customer_id",
    date_field="order_date",
    level="order",
    order_key=SALES_ORDER,
    order_line_key="sales.SalesOrderLine",
    order_label="sales order",
    order_header_field="sales_order",
    order_line_field="sales_order_line",
)
_PURCHASE_ORDER: Final = SourceSpec(
    name="purchase-order",
    invoice_kind=_PURCHASE_KIND,
    feature=PURCHASE_SOURCES,
    module_label="Purchasing",
    source_key=PURCHASE_ORDER,
    party_entity=SUPPLIER,
    party_field="supplier",
    party_id_field="supplier_id",
    date_field="order_date",
    level="order",
    order_key=PURCHASE_ORDER,
    order_line_key="purchasing.PurchaseOrderLine",
    order_label="purchase order",
    order_header_field="purchase_order",
    order_line_field="purchase_order_line",
)

#: The four source documents, keyed by their conversion name.
SOURCES: Final = {
    "sales-order": _SALES_ORDER,
    "delivery-note": replace(
        _SALES_ORDER,
        name="delivery-note",
        source_key=SALES_DELIVERY_NOTE,
        date_field="posting_date",
        level="document",
        document=DocumentLevel(
            label="delivery note",
            header_field="delivery_note",
            line_field="delivery_note_line",
            order_column="sales_order",
        ),
    ),
    "purchase-order": _PURCHASE_ORDER,
    "purchase-receipt": replace(
        _PURCHASE_ORDER,
        name="purchase-receipt",
        source_key=PURCHASE_RECEIPT,
        date_field="posting_date",
        level="document",
        document=DocumentLevel(
            label="purchase receipt",
            header_field="purchase_receipt",
            line_field="purchase_receipt_line",
            order_column="purchase_order",
        ),
    ),
}


def source_service(spec: SourceSpec, services: Any = None) -> Any:
    """The owner's ``invoice_sources`` service for ``spec``.

    ``services`` is the caller's registry (``engine.services``,
    ``ctx.services``), else the process registry. Callers check the
    feature first (it is the availability gate); a missing provider
    behind an available feature is a wiring bug.
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(spec.feature)
    if service is None:
        raise errors.IntegrationError(
            f"{spec.feature} is not registered; is {spec.module_label} installed?"
        )
    return service


def document_source(kind: InvoiceKind) -> SourceSpec:
    """The delivery/receipt spec of ``kind``, which knows both source levels."""
    return SOURCES[_DOCUMENT_SOURCE[kind.entity]]


def source_for(name: str) -> SourceSpec:
    """The conversion spec for ``name`` (``KeyError`` is a wiring bug)."""
    return SOURCES[name]


class OverBilledError(errors.ValidationError):
    """More of a source line than it has left to invoice.

    ``drafts`` are the invoice drafts that already bill the line. Whether the
    caller may see their names is asked where the request is known.
    """

    def __init__(
        self,
        source: str,
        *,
        field: str,
        left: Decimal,
        line: UUID | None = None,
        drafts: Collection[UUID] = (),
    ) -> None:
        """``source`` is the label of the document the line is in."""
        left = max(left, Decimal(0))
        super().__init__(
            f"Invalid invoice: the quantity over-bills the {source} line",
            field_errors=[
                {
                    "field": field,
                    "code": "invoicing.error.only_left",
                    "message": f"only {left} left to invoice",
                }
            ],
            code="invoicing.error.over_billed",
            params={
                "source": source.replace(" ", "_"),
                "left": f"{left.normalize():f}",
                **NO_DRAFTS,
            },
        )
        self.line = line
        self.drafts = tuple(drafts)


def parse_id(value: object, *, field: str) -> UUID | None:
    """Parse an optional id (400 when malformed)."""
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid source reference {value!r}",
            field_errors=[{"field": field, "message": "is not a valid id"}],
        ) from exc


async def lock_source_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    order_ids: Collection[UUID],
    document_ids: Collection[UUID],
    services: Any = None,
) -> None:
    """Hold the source lines until the transaction ends.

    Always the order lines first, then the delivery/receipt lines, each in id
    order. Everything that bills a source locks through here, so no two
    requests can hold what the other one waits for.
    """
    service = source_service(spec, services)
    await service.lock_lines(connection, tenant_id=tenant_id, level="order", ids=order_ids)
    await service.lock_lines(connection, tenant_id=tenant_id, level="document", ids=document_ids)


async def lock_source(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    source_id: UUID,
    services: Any = None,
) -> None:
    """Hold every line a conversion of ``source_id`` can bill.

    Check the source and the caller's rights before, so that nothing is locked
    for a request that is refused anyway, and again after: what is read then
    includes whatever the requests before this one did.
    """
    lines = await source_service(spec, services).lines_of(
        connection, tenant_id=tenant_id, level=spec.level, parent_id=source_id
    )
    ids = [line.id for line in lines]
    await lock_source_lines(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=(
            [line.order_line for line in lines if line.order_line is not None]
            if spec.document_level
            else ids
        ),
        document_ids=ids if spec.document_level else (),
        services=services,
    )


def select_open_lines(
    spec: SourceSpec,
    still_open: OpenLines,
    requested: Sequence[Mapping[str, object]] | None,
) -> list[dict[str, object]]:
    """Pick the lines to invoice: every open line, or an explicit selection.

    ``requested`` entries name a source line in ``line`` and a quantity;
    a quantity above the open remainder is refused with an
    :class:`OverBilledError`, also when nothing is open, and a line of another
    document as unknown. Without a selection every open line
    is billed at exactly its open remainder, never the source line's
    original quantity (a partial invoice may already have consumed part
    of it).
    """
    if requested is None:
        return [{**row, "qty": to_decimal(row["remaining"])} for row in still_open.lines]
    by_id = {UUID(str(row["id"])): row for row in still_open.lines}
    label = spec.document.label if spec.document is not None else spec.order_label
    seen: set[UUID] = set()
    picked: list[dict[str, object]] = []
    for index, item in enumerate(requested):
        try:
            line_id = UUID(str(item.get("line")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: line is not a valid id",
                field_errors=[{"field": f"lines[{index}].line", "message": "not a valid id"}],
            ) from exc
        if line_id in seen:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: the source line is repeated",
                field_errors=[{"field": f"lines[{index}].line", "message": "line appears twice"}],
            )
        qty = to_decimal(item.get("qty"))
        if qty <= 0:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: quantity must be greater than zero",
                field_errors=[
                    {"field": f"lines[{index}].qty", "message": "must be greater than zero"}
                ],
            )
        seen.add(line_id)
        if line_id not in still_open.drafts:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: not a line of the {label}",
                field_errors=[
                    {
                        "field": f"lines[{index}].line",
                        "code": "invoicing.error.unknown_source_line",
                        "message": f"not a line of the {label}",
                    }
                ],
                code="invoicing.error.unknown_source_line",
                params={"source": label.replace(" ", "_"), "line": index + 1},
            )
        row = by_id.get(line_id)
        left = to_decimal(row["remaining"]) if row is not None else Decimal(0)
        if row is None or qty > left:
            raise OverBilledError(label, field=f"lines[{index}].qty", left=left, line=line_id)
        picked.append({**row, "qty": qty})
    return picked


async def party_name(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    party_id: object,
    services: Any = None,
) -> str | None:
    """Display name of the source's customer or supplier (``None`` when unknown).

    Only called from a conversion whose source feature is available; the
    owner's source service answers (Sales asks CRM for its customers).
    """
    parsed = parse_id(party_id, field=spec.party_field)
    if parsed is None:
        return None
    names = await source_service(spec, services).party_names(
        connection, tenant_id=tenant_id, ids=[parsed], services=services
    )
    name = names.get(parsed)
    return str(name) if name is not None else None


async def item_infos(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    item_ids: Sequence[object],
    services: Any = None,
) -> dict[str, Any]:
    """Name and unit (``ItemInfo``) of inventory items, keyed by id text.

    Only called from a Sales/Purchasing conversion, both of which
    hard-depend Inventory, so the ``inventory.items`` service is there;
    unknown items (or a build without it) fall back to their id, without a
    unit, in the conversion payload. One service call covers every line.
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(ITEMS_SERVICE)
    if service is None:
        return {}
    found = await service.items(connection, tenant_id=tenant_id, ids=item_ids)
    return {str(item_id): info for item_id, info in found.items()}


@dataclass(slots=True)
class Billed:
    """What non-cancelled invoices bill, by source line id."""

    order: dict[UUID, Decimal] = field(default_factory=dict)
    document: dict[UUID, Decimal] = field(default_factory=dict)
    #: The drafts among those invoices, for order and document lines alike.
    drafts: dict[UUID, set[UUID]] = field(default_factory=dict)


async def billed_quantities(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    order_ids: Sequence[UUID],
    document_ids: Sequence[UUID] = (),
    exclude_invoice: UUID | None = None,
    services: Any = None,
) -> Billed:
    """The quantities that non-cancelled invoices bill of the given lines."""
    billed = Billed()
    for line in await billed_lines(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=order_ids,
        document_ids=document_ids,
        exclude_invoice=exclude_invoice,
        services=services,
    ):
        qty = to_decimal(line.row["qty"])
        for totals, source_line in (
            (billed.order, line.order),
            (billed.document, line.document),
        ):
            if source_line is None:
                continue
            totals[source_line] = totals.get(source_line, Decimal(0)) + qty
            if int(line.row["invoice_docstatus"]) == 0:
                billed.drafts.setdefault(source_line, set()).add(line.row["parent_id"])
    return billed


@dataclass(frozen=True, slots=True)
class BilledLine:
    """A live invoice line and the wanted source lines it bills."""

    order: UUID | None
    document: UUID | None
    row: Mapping[str, Any]


async def billed_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    order_ids: Sequence[UUID],
    document_ids: Sequence[UUID] = (),
    exclude_invoice: UUID | None = None,
    services: Any = None,
) -> list[BilledLine]:
    """The lines of non-cancelled invoices that bill the given source lines.

    An invoice line counts against its effective order line: its own
    order link, else the order line of the delivery/receipt line it names
    (the owner's service says which live document lines deliver the
    given order lines). Drafts allocate, cancelled invoices free their
    quantities; ``exclude_invoice`` leaves out the invoice being
    validated. One service call and one query on this module's own
    invoice lines, whatever the number of source lines.
    """
    billing = spec.billing_spec
    document = billing.document
    if document is None:  # pragma: no cover - every invoice kind has a document level
        raise errors.IntegrationError(f"{spec.name} has no delivery/receipt level")
    orders = set(order_ids)
    documents = set(document_ids)
    links: dict[UUID, UUID] = (
        await source_service(spec, services).document_lines_for(
            connection, tenant_id=tenant_id, order_line_ids=sorted(orders)
        )
        if orders
        else {}
    )
    if not orders and not documents:
        return []
    kind = spec.invoice_kind
    rows = await connection.fetch(
        "SELECT il.*, i.currency_code, i.docstatus AS invoice_docstatus,"
        f" il.{billing.order_line_field} AS order_ref,"
        f" il.{document.line_field} AS document_ref"
        f" FROM {kind.line_table} il"
        f" JOIN {kind.parent_table} i ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
        " WHERE il.tenant_id = $1 AND i.docstatus <> 2"
        " AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
        " AND ($4::uuid IS NULL OR i.id <> $4)"
        f" AND (il.{billing.order_line_field} = ANY($2::uuid[])"
        f" OR il.{document.line_field} = ANY($3::uuid[]))",
        tenant_id,
        list(orders),
        list(documents | set(links)),
        exclude_invoice,
    )
    billed: list[BilledLine] = []
    for row in rows:
        order_ref, document_ref = row["order_ref"], row["document_ref"]
        if order_ref is None and document_ref is not None:
            order_ref = links.get(document_ref)
        billed.append(
            BilledLine(
                order=order_ref if order_ref in orders else None,
                document=document_ref if document_ref in documents else None,
                row=row,
            )
        )
    return billed


@dataclass(frozen=True, slots=True)
class OpenLines:
    """The lines of a source that can still be invoiced."""

    lines: list[dict[str, object]]
    #: Every line of the source, closed ones included, with the drafts that bill it.
    drafts: dict[UUID, set[UUID]]


def _open_line(line: Any, *, order: Any | None, remaining: Decimal) -> dict[str, object]:
    """One line to bill, on its own terms; what it does not state is the order line's.

    A tax rate of 0 is a line's default and states nothing.
    """

    def term(name: str) -> Decimal:
        value = getattr(line, name)
        stated = value is not None and (name != "tax_rate" or value != 0)
        return to_decimal(value if stated or order is None else getattr(order, name))

    return {
        "id": line.id,
        "item": line.item,
        "qty": to_decimal(line.qty),
        "rate": term("rate"),
        "discount_percent": term("discount_percent"),
        "tax_rate": term("tax_rate"),
        "remaining": remaining,
    }


async def _order_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    order_id: UUID,
    services: Any = None,
) -> OpenLines:
    """Order lines with the quantity still open for invoicing (derived links counted)."""
    lines = await source_service(spec, services).lines_of(
        connection, tenant_id=tenant_id, level="order", parent_id=order_id
    )
    billed = await billed_quantities(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=[line.id for line in lines],
        services=services,
    )
    open_lines: list[dict[str, object]] = []
    for line in lines:
        remaining = to_decimal(line.qty) - billed.order.get(line.id, Decimal(0))
        if remaining > 0:
            open_lines.append(
                {**_open_line(line, order=None, remaining=remaining), "linked_order": line.id}
            )
    return OpenLines(open_lines, {line.id: billed.drafts.get(line.id, set()) for line in lines})


async def _document_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    document_id: UUID,
    services: Any = None,
) -> OpenLines:
    """Delivery/receipt lines with the quantity open on both levels.

    A line's open quantity is the smaller of what is unbilled on the
    delivery/receipt line itself and what is unbilled on the order line
    it fulfils, so invoicing the order first also closes the matching
    delivery/receipt quantity (and vice versa). A delivery note line is
    billed at its own rate, discount and tax rate, or at the order line's
    tax rate when it has none; a receipt line states only a rate, so the
    rest is the order line's.
    """
    service = source_service(spec, services)
    lines = await service.lines_of(
        connection, tenant_id=tenant_id, level="document", parent_id=document_id
    )
    links = [line.order_line for line in lines if line.order_line is not None]
    orders = await service.lines(connection, tenant_id=tenant_id, level="order", ids=links)
    billed = await billed_quantities(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=list(orders),
        document_ids=[line.id for line in lines],
        services=services,
    )
    open_lines: list[dict[str, object]] = []
    drafts: dict[UUID, set[UUID]] = {}
    for line in lines:
        drafts[line.id] = billed.drafts.get(line.id, set()) | billed.drafts.get(
            line.order_line, set()
        )
        remaining = to_decimal(line.qty) - billed.document.get(line.id, Decimal(0))
        order = orders.get(line.order_line) if line.order_line is not None else None
        if order is not None:
            order_remaining = to_decimal(order.qty) - billed.order.get(order.id, Decimal(0))
            remaining = min(remaining, order_remaining)
        if remaining <= 0:
            continue
        open_lines.append(
            {
                **_open_line(line, order=order, remaining=remaining),
                "linked_order": line.order_line,
            }
        )
    return OpenLines(open_lines, drafts)


async def open_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    source_id: UUID,
    services: Any = None,
) -> OpenLines:
    """Open lines of one source document (order, delivery note or receipt)."""
    if spec.document_level:
        return await _document_lines(
            connection, tenant_id=tenant_id, spec=spec, document_id=source_id, services=services
        )
    return await _order_lines(
        connection, tenant_id=tenant_id, spec=spec, order_id=source_id, services=services
    )
