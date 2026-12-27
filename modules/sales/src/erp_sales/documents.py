"""Sales write helpers: totals, rate defaulting and delivery tracking.

The engine hands controllers only the parent columns on create and
update (``erp_api.resource.write``), while the lines land in the child
table after ``before_insert`` — so the line math cannot run in
``validate``. These helpers run from the module's ``after_insert`` /
``after_update`` hooks instead: they read the stored lines in the same
transaction, fill empty rates from ``sales.pricing``, price every line
with the same money rules as the owner controller's
:meth:`compute_totals`, and persist the line amounts plus the header
totals. Raising rolls the whole write back, so a refused document leaves
no trace.

An order delivered in parts is rounded once per delivery note. So that the
notes add up to the order, a note line takes its share of the order line it
delivers instead of being rounded on its own (:class:`_OrderShares`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.competing_drafts import competing_drafts
from erp_core.line_amounts import LineAmounts, LinePart, part_amounts
from erp_core.sdk import NOW, EngineHandle, Table, update
from erp_core.services import get_service_registry
from erp_core.time_zones import today

from erp_sales.pricing import PRICING_SERVICE, DefaultPricingService
from erp_sales.totals import (
    DEFAULT_DECIMAL_PLACES,
    DEFAULT_ROUNDING,
    Totals,
    price_line,
    stored_amounts,
    sum_amounts,
)

__all__ = [
    "DELIVERY_NOTE",
    "DELIVERY_NOTE_LINE",
    "DOCUMENT_KINDS",
    "ITEM_PRICE",
    "QUOTATION",
    "QUOTATION_LINE",
    "SALES_ORDER",
    "SALES_ORDER_LINE",
    "WRITE_TABLES",
    "DocumentKind",
    "currency_rounding",
    "delivered_per_order_line",
    "drafts_delivering",
    "lock_order_lines",
    "over_delivered",
    "recalculate_totals",
    "undelivered_lines",
]

#: Entity keys owned by this module.
QUOTATION: Final = "sales.Quotation"
QUOTATION_LINE: Final = "sales.QuotationLine"
SALES_ORDER: Final = "sales.SalesOrder"
SALES_ORDER_LINE: Final = "sales.SalesOrderLine"
DELIVERY_NOTE: Final = "sales.DeliveryNote"
DELIVERY_NOTE_LINE: Final = "sales.DeliveryNoteLine"
ITEM_PRICE: Final = "sales.ItemPrice"


@dataclass(frozen=True, slots=True)
class DocumentKind:
    """How one priced parent maps to its tables and date field."""

    entity: str
    parent_table: str
    line_table: str
    date_field: str | None


#: The three priced documents and where their rows live.
DOCUMENT_KINDS: Final = {
    QUOTATION: DocumentKind(
        entity=QUOTATION,
        parent_table="sales.quotation",
        line_table="sales.quotation_line",
        date_field=None,
    ),
    SALES_ORDER: DocumentKind(
        entity=SALES_ORDER,
        parent_table="sales.sales_order",
        line_table="sales.sales_order_line",
        date_field="order_date",
    ),
    DELIVERY_NOTE: DocumentKind(
        entity=DELIVERY_NOTE,
        parent_table="sales.delivery_note",
        line_table="sales.delivery_note_line",
        date_field="posting_date",
    ),
}

#: Write-layer tables of the parents and lines, by table name.
WRITE_TABLES: Final = {
    table.name: table
    for kind in DOCUMENT_KINDS.values()
    for table in (
        Table(
            kind.parent_table,
            columns=(
                "subtotal",
                "discount_total",
                "tax_total",
                "grand_total",
                "status",
                "stock_entry",
                "deleted_at",
                "modified_at",
                "version",
            ),
        ),
        Table(
            kind.line_table,
            columns=(
                "rate",
                "amount",
                *(("discount_amount", "tax_amount") if kind.entity == DELIVERY_NOTE else ()),
                "version",
                "modified_at",
            ),
        ),
    )
}


#: Feature and service that own currency rounding rules (``masterdata``).
CURRENCY_SERVICE: Final = "masterdata.currency"


async def currency_rounding(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    features: Any,
    currency_code: str | None,
    services: Any = None,
) -> tuple[int, str]:
    """Rounding rule for ``currency_code`` (feature-gated, §9.12).

    With ``masterdata.currency`` available the currency service's rule
    for the code applies; otherwise, or for an unknown or inactive code,
    plain 2-decimal half-up rounding. Never raises for an unknown code —
    unknown money still rounds deterministically.
    """
    if features is None or not await features.available(CURRENCY_SERVICE):
        return (DEFAULT_DECIMAL_PLACES, DEFAULT_ROUNDING)
    registry = services if services is not None else get_service_registry()
    service = registry.optional(CURRENCY_SERVICE)
    if service is None:
        return (DEFAULT_DECIMAL_PLACES, DEFAULT_ROUNDING)
    code = (currency_code or "USD").strip().upper()
    rules = await service.active_currencies(connection, tenant_id=tenant_id, codes=[code])
    rule = rules.get(code)
    if rule is None:
        return (DEFAULT_DECIMAL_PLACES, DEFAULT_ROUNDING)
    return (int(rule.decimal_places), str(rule.rounding))


async def _pricing_service(services: Any) -> Any:
    """The ``sales.pricing`` implementation, defaulting to the built-in.

    The module provides the service at startup, so the registry normally
    has it; constructing the default directly keeps unit tests and
    registry-less contexts on the same code path instead of failing.
    """
    if services is not None:
        provided = services.optional(PRICING_SERVICE)
        if provided is not None:
            return provided
    return DefaultPricingService()


@dataclass(frozen=True, slots=True)
class _OrderLine:
    """An order line, and what the delivery notes already took of it."""

    terms: tuple[object, ...]
    whole: LinePart
    taken: list[LinePart]


def _terms(row: Mapping[str, Any]) -> tuple[object, ...]:
    """What a line is priced on; lines on other terms do not share amounts.

    The tax rate is one of them, unlike on an invoice (``erp_invoicing.shares``):
    a delivery note always taxes a line at the rate it states.
    """
    return (
        row["currency_code"] or "USD",
        row["rate"],
        row["discount_percent"] or 0,
        row["tax_rate"] or 0,
    )


class _OrderShares:
    """The amounts a delivery note's lines take of their order lines."""

    def __init__(self, orders: Mapping[UUID, _OrderLine], rule: tuple[int, str]) -> None:
        self._orders = orders
        self._places, self._rounding = rule

    @classmethod
    async def load(
        cls,
        connection: asyncpg.Connection,
        tenant_id: UUID,
        *,
        note_id: UUID,
        order_line_ids: Sequence[UUID],
        rule: tuple[int, str],
    ) -> _OrderShares:
        """Read the order lines, and the other live delivery notes' lines for them.

        The order lines stay locked until the note is saved: two notes saved
        at once would otherwise not see each other's amounts.
        """
        places, rounding = rule
        orders: dict[UUID, _OrderLine] = {}
        for row in await connection.fetch(
            "SELECT l.id, l.qty, l.rate, l.discount_percent, l.tax_rate, o.currency_code"
            " FROM sales.sales_order_line l"
            " JOIN sales.sales_order o ON o.id = l.parent_id AND o.tenant_id = l.tenant_id"
            " WHERE l.tenant_id = $1 AND l.id = ANY($2::uuid[]) AND l.rate IS NOT NULL"
            " AND l.deleted_at IS NULL ORDER BY l.id FOR UPDATE OF l",
            tenant_id,
            order_line_ids,
        ):
            whole = price_line(dict(row), decimal_places=places, rounding=rounding)
            orders[row["id"]] = _OrderLine(_terms(row), LinePart(row["qty"], whole), [])
        for row in await connection.fetch(
            "SELECT l.sales_order_line, l.qty, l.rate, l.discount_percent, l.tax_rate,"
            " l.amount, l.discount_amount, l.tax_amount, n.currency_code"
            " FROM sales.delivery_note_line l"
            " JOIN sales.delivery_note n ON n.id = l.parent_id AND n.tenant_id = l.tenant_id"
            " WHERE l.tenant_id = $1 AND l.sales_order_line = ANY($2::uuid[]) AND n.id <> $3"
            " AND n.docstatus <> 2"
            " AND l.deleted_at IS NULL AND n.deleted_at IS NULL",
            tenant_id,
            list(orders),
            note_id,
        ):
            order, amounts = orders[row["sales_order_line"]], stored_amounts(row)
            if amounts is not None and _terms(row) == order.terms:
                order.taken.append(LinePart(row["qty"], amounts))
        return cls(orders, rule)

    def take(self, row: Mapping[str, Any], own: LineAmounts) -> LineAmounts:
        """``row``'s share of its order line; ``own`` when it is on other terms."""
        order = self._orders.get(row["sales_order_line"])
        if order is None or _terms(row) != order.terms:
            return own
        amounts = part_amounts(
            row["qty"],
            whole=order.whole,
            taken=order.taken,
            price=lambda qty: price_line(
                {**row, "qty": qty}, decimal_places=self._places, rounding=self._rounding
            ),
        )
        order.taken.append(LinePart(row["qty"], amounts))
        return amounts


async def recalculate_totals(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    kind: DocumentKind,
    document_id: UUID,
    *,
    services: Any = None,
    features: Any = None,
    on_date: date | None = None,
) -> Totals:
    """Recompute one document's line amounts and header totals (same transaction).

    Reads the stored lines in ``idx`` order, fills empty rates from
    ``sales.pricing`` (a missing price refuses the line with a 400),
    prices every line and persists the amounts plus the header totals.
    Documents without lines are refused: a priced document with nothing
    on it is never valid.
    """
    parent = await connection.fetchrow(
        "SELECT id, customer, currency_code"
        + (f", {kind.date_field}" if kind.date_field else "")
        + f" FROM {kind.parent_table} WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if parent is None:
        raise errors.NotFound(f"Unknown {kind.entity} document {document_id}")
    delivery = kind.entity == DELIVERY_NOTE
    rows = await connection.fetch(
        "SELECT id, item, qty, rate, discount_percent, tax_rate"
        + (", sales_order_line" if delivery else "")
        + f" FROM {kind.line_table}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        document_id,
    )
    if not rows:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: at least one line is required",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    currency_code = parent["currency_code"] or "USD"
    decimal_places, rounding = await currency_rounding(
        connection, tenant_id, features, currency_code, services
    )
    pricing = await _pricing_service(services)
    priced_on = parent[kind.date_field] if kind.date_field else None
    pricing_date = priced_on if isinstance(priced_on, date) else (on_date or today())
    try:
        customer_id = UUID(str(parent["customer"]))
    except ValueError:  # no customer
        customer_id = None
    shares = (
        await _OrderShares.load(
            connection,
            tenant_id,
            note_id=document_id,
            order_line_ids=[row["sales_order_line"] for row in rows if row["sales_order_line"]],
            rule=(decimal_places, rounding),
        )
        if delivery
        else None
    )
    priced_lines: list[LineAmounts] = []
    line_table = WRITE_TABLES[kind.line_table]
    for index, row in enumerate(rows):
        where = f"lines[{index}]"
        try:
            item_id = UUID(str(row["item"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: {where}.item is not a valid id",
                field_errors=[{"field": f"{where}.item", "message": "item is not a valid id"}],
            ) from exc
        rate_raw = row["rate"]
        if rate_raw is None:
            if customer_id is None:
                raise errors.ValidationError(
                    f"Invalid {kind.entity} document: {where}.rate needs a price",
                    field_errors=[
                        {
                            "field": f"{where}.rate",
                            "message": "no rate and the document has no customer to price",
                        }
                    ],
                )
            resolved = await pricing.price_for(
                connection,
                tenant_id,
                item_id,
                customer_id,
                Decimal(str(row["qty"])),
                pricing_date,
                currency=currency_code,
            )
            if resolved is None:
                raise errors.ValidationError(
                    f"Invalid {kind.entity} document: {where}.rate needs a price",
                    field_errors=[
                        {
                            "field": f"{where}.rate",
                            "message": (
                                f"no {currency_code} price for this item"
                                f" on {pricing_date.isoformat()}"
                            ),
                        }
                    ],
                )
            rate_raw = resolved
            await update(
                connection,
                line_table,
                row["id"],
                {"rate": Decimal(str(resolved))},
                tenant_id=tenant_id,
            )
        line = {
            "qty": row["qty"],
            "rate": rate_raw,
            "discount_percent": row["discount_percent"] or 0,
            "tax_rate": row["tax_rate"] or 0,
        }
        try:
            priced = price_line(line, where=where, decimal_places=decimal_places, rounding=rounding)
        except ValueError as exc:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: {exc}",
                field_errors=[{"field": where, "message": str(exc)}],
            ) from exc
        amounts: dict[str, Decimal] = {}
        if shares is not None:
            link = row["sales_order_line"]
            priced = shares.take(
                {**line, "sales_order_line": link, "currency_code": currency_code}, priced
            )
            amounts = {"discount_amount": priced.discount, "tax_amount": priced.tax}
        priced_lines.append(priced)
        await update(
            connection,
            line_table,
            row["id"],
            {"amount": priced.total, **amounts},
            tenant_id=tenant_id,
        )
    totals = sum_amounts(priced_lines)
    await update(
        connection,
        WRITE_TABLES[kind.parent_table],
        document_id,
        {
            "subtotal": totals.subtotal,
            "discount_total": totals.discount_total,
            "tax_total": totals.tax_total,
            "grand_total": totals.grand_total,
            "modified_at": NOW,
        },
        tenant_id=tenant_id,
    )
    return totals


async def delivered_per_order_line(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    order_id: UUID,
    *,
    submitted_only: bool = False,
    exclude_note_id: UUID | None = None,
) -> dict[UUID, Decimal]:
    """Delivered quantity per sales order line from linked delivery lines.

    Sums non-cancelled delivery note lines by ``sales_order_line`` (every
    draft and submitted note by default; only submitted ones when
    ``submitted_only`` — drafts allocate, submissions deliver). Manual
    lines without a link never count. ``exclude_note_id`` leaves one note
    out, so the submit guard does not count the submitting note twice.
    """
    # Submitted notes only (docstatus 1), or every non-cancelled note (0, 1).
    statuses = [1] if submitted_only else [0, 1]
    rows = await connection.fetch(
        "SELECT l.sales_order_line AS order_line, COALESCE(SUM(l.qty), 0) AS qty"
        " FROM sales.delivery_note_line l"
        " JOIN sales.delivery_note n ON n.id = l.parent_id AND n.tenant_id = l.tenant_id"
        " WHERE l.tenant_id = $1 AND n.sales_order = $2 AND l.sales_order_line IS NOT NULL"
        " AND l.parent_field = 'lines' AND l.deleted_at IS NULL AND n.deleted_at IS NULL"
        " AND n.docstatus = ANY($3::smallint[])"
        " AND ($4::uuid IS NULL OR n.id != $4)"
        " GROUP BY l.sales_order_line",
        tenant_id,
        order_id,
        statuses,
        exclude_note_id,
    )
    return {UUID(str(row["order_line"])): Decimal(str(row["qty"])) for row in rows}


async def lock_order_lines(connection: asyncpg.Connection, tenant_id: UUID, order_id: UUID) -> None:
    """Hold the lines of an order, in id order, until the transaction ends.

    Every new delivery note locks the order lines it takes from
    (:class:`_OrderShares`). Call this before counting what is left, so that
    simultaneous requests see each other's notes (issue #456).
    """
    await connection.fetch(
        "SELECT id FROM sales.sales_order_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY id FOR UPDATE",
        tenant_id,
        order_id,
    )


async def drafts_delivering(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    order_id: UUID,
    *,
    order_line: UUID | None = None,
    exclude_note_id: UUID | None = None,
) -> list[UUID]:
    """The draft delivery notes that take from an order, or from one line of it."""
    rows = await connection.fetch(
        "SELECT DISTINCT n.id FROM sales.delivery_note n"
        " JOIN sales.delivery_note_line l ON l.parent_id = n.id AND l.tenant_id = n.tenant_id"
        " WHERE n.tenant_id = $1 AND n.sales_order = $2 AND n.docstatus = 0"
        " AND n.deleted_at IS NULL AND l.deleted_at IS NULL"
        " AND l.sales_order_line IS NOT NULL"
        " AND ($3::uuid IS NULL OR l.sales_order_line = $3)"
        " AND ($4::uuid IS NULL OR n.id <> $4)",
        tenant_id,
        order_id,
        order_line,
        exclude_note_id,
    )
    return [row["id"] for row in rows]


async def over_delivered(
    engine: EngineHandle,
    order_id: UUID,
    order_line: UUID,
    *,
    message: str,
    field: str,
    left: Decimal,
    exclude_note_id: UUID | None = None,
) -> errors.ValidationError:
    """The refusal of more than ``order_line`` has left, naming the drafts in the way."""
    left = max(left, Decimal(0))
    drafts = await drafts_delivering(
        engine.tx.connection,
        engine.tenant_id,
        order_id,
        order_line=order_line,
        exclude_note_id=exclude_note_id,
    )
    return errors.ValidationError(
        message,
        field_errors=[
            {
                "field": field,
                "code": "sales.error.only_left",
                "message": f"only {left} left to deliver",
            }
        ],
        code="sales.error.over_delivered",
        params={
            "left": f"{left.normalize():f}",
            **await competing_drafts(engine, DELIVERY_NOTE, drafts),
        },
    )


async def undelivered_lines(
    connection: asyncpg.Connection,
    tenant_id: UUID,
    order_id: UUID,
    *,
    submitted_only: bool = False,
    exclude_note_id: UUID | None = None,
) -> list[dict[str, Any]]:
    """Order lines with remaining quantity (non-cancelled notes allocate).

    Returns ``order_line`` id, ``item``, ``rate``, ``discount_percent``,
    ``tax_rate`` and the remaining ``qty`` for every line that still has
    something to deliver, in line order. Fully delivered orders return an empty list. Completion
    checks pass ``submitted_only`` (drafts allocate, only submissions
    deliver); the cancel path excludes the note being cancelled.
    """
    lines = await connection.fetch(
        "SELECT id, item, qty, rate, discount_percent, tax_rate FROM sales.sales_order_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        order_id,
    )
    delivered = await delivered_per_order_line(
        connection,
        tenant_id,
        order_id,
        submitted_only=submitted_only,
        exclude_note_id=exclude_note_id,
    )
    remaining: list[dict[str, Any]] = []
    for line in lines:
        line_id = UUID(str(line["id"]))
        left = Decimal(str(line["qty"])) - delivered.get(line_id, Decimal(0))
        if left > 0:
            remaining.append(
                {
                    "order_line": line_id,
                    "item": UUID(str(line["item"])),
                    "rate": line["rate"],
                    "discount_percent": line["discount_percent"],
                    "tax_rate": line["tax_rate"],
                    "qty": left,
                }
            )
    return remaining


def order_fully_delivered(
    order_lines: Sequence[Mapping[str, Any]], delivered: Mapping[UUID, Decimal]
) -> bool:
    """Whether submitted deliveries cover every order line (per-line, no averaging)."""
    for line in order_lines:
        try:
            line_id = UUID(str(line["id"]))
            ordered = Decimal(str(line["qty"]))
        except (ValueError, TypeError, ArithmeticError):
            return False
        if delivered.get(line_id, Decimal(0)) < ordered:
            return False
    return True
