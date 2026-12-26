"""What an invoice line takes of the order or delivery line it bills (issue #440).

An invoice bills exactly what its source says. For a whole line that is
the source's own arithmetic (:mod:`erp_core.line_amounts`). A line billed
in parts is rounded once per invoice, and those roundings need not add up,
so each invoice line takes its share of the source line: what is billed so
far, this line included, less what the other invoices billed.

Only lines on the source's own terms (:mod:`erp_invoicing.terms`) take a
share. A price somebody changed on the invoice is billed as written. The
tax is shared as well when every part has the source's tax rate; otherwise
(a source without a tax rate, or a rate changed on one invoice) it is what
the tax provider calculates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.line_amounts import NOTHING, LineAmounts, LinePart, part_amounts, price_amounts

from erp_invoicing.kinds import InvoiceKind
from erp_invoicing.money import to_decimal
from erp_invoicing.sources import (
    SourceLevel,
    SourceSpec,
    billed_lines,
    document_source,
    lock_source_lines,
    parse_id,
    source_service,
)
from erp_invoicing.terms import Terms

__all__ = ["Share", "SourceShares"]


@dataclass(frozen=True, slots=True)
class Share:
    """The amounts of one invoice line; ``tax_rate`` is ``None`` when the tax is not shared."""

    amounts: LineAmounts
    tax_rate: Decimal | None


@dataclass(slots=True)
class _Source:
    """One source line and what invoices took of it on its own terms."""

    terms: Terms
    tax_rate: Decimal
    qty: Decimal
    #: What the source document shows for the line, when it is itself a part.
    amounts: LineAmounts | None
    places: int
    rounding: str
    taken: list[LinePart] = field(default_factory=list)
    tax_shared: bool = True

    def add(self, line: Mapping[str, Any], amounts: LineAmounts) -> None:
        """Count an invoice line on this source's terms."""
        if to_decimal(line.get("tax_rate")) != self.tax_rate:
            self.tax_shared = False
        self.taken.append(LinePart(to_decimal(line.get("qty")), amounts))

    def completes(self, qty: Decimal) -> bool:
        """Whether ``qty`` more bills the whole line."""
        return sum((part.qty for part in self.taken), qty) == self.qty

    def price(self, qty: Decimal) -> LineAmounts:
        return price_amounts(
            qty,
            self.terms.rate,
            discount_percent=self.terms.discount_percent,
            tax_rate=self.tax_rate,
            places=self.places,
            rounding=self.rounding,
        )

    def left(self, qty: Decimal) -> LineAmounts | None:
        """What ``qty`` more can take; ``None`` once more than the line is billed."""
        if sum((part.qty for part in self.taken), qty) > self.qty:
            return None
        whole = self.amounts or self.price(self.qty)
        return (whole - sum((part.amounts for part in self.taken), NOTHING)).at_least(NOTHING)

    def share(self, qty: Decimal) -> Share:
        """What ``qty`` more units take."""

        def known(amounts: LineAmounts) -> LineAmounts:
            return amounts if self.tax_shared else replace(amounts, tax=Decimal(0))

        amounts = part_amounts(
            qty,
            whole=LinePart(self.qty, known(self.amounts or self.price(self.qty))),
            taken=[LinePart(part.qty, known(part.amounts)) for part in self.taken],
            price=lambda units: known(self.price(units)),
        )
        return Share(amounts, self.tax_rate if self.tax_shared else None)


def _link(line: Mapping[str, Any], name: str) -> UUID | None:
    """A stored source link; submitting refuses a malformed one, pricing ignores it."""
    try:
        return parse_id(line.get(name) or None, field=name)
    except errors.ValidationError:
        return None


@dataclass(frozen=True, slots=True)
class _Locked:
    """The source lines that invoice lines bill, held until the transaction ends."""

    order_ids: list[UUID]
    document_ids: list[UUID]
    document_rows: Mapping[UUID, Any]
    #: The order line each delivery/receipt line fulfils.
    order_of: Mapping[UUID, UUID]


class SourceShares:
    """The source lines of one invoice. Lines of an invoice are taken in order."""

    def __init__(
        self,
        spec: SourceSpec,
        currency: str,
        *,
        orders: Mapping[UUID, _Source] | None = None,
        documents: Mapping[UUID, _Source] | None = None,
        order_of: Mapping[UUID, UUID] | None = None,
    ) -> None:
        """``order_of`` is the order line each delivery/receipt line fulfils."""
        self._spec = spec
        self._currency = currency
        self._orders = orders or {}
        self._documents = documents or {}
        self._order_of = order_of or {}

    @classmethod
    async def lock(
        cls,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        kind: InvoiceKind,
        lines: Sequence[Mapping[str, Any]],
        features: Any,
        services: Any,
    ) -> _Locked | None:
        """Hold the source lines that ``lines`` bill; ``None`` when they bill none.

        Two invoices saved at once would otherwise not see each other's amounts.
        """
        spec = document_source(kind)
        unlinked = cls(spec, "")
        links = [unlinked._links(line) for line in lines]
        document_ids = [document for _, document in links if document is not None]
        if not any(order or document for order, document in links):
            return None
        if features is None or not await features.available(spec.feature):
            return None
        document_rows = await source_service(spec, services).lines(
            connection, tenant_id=tenant_id, level="document", ids=document_ids
        )
        order_of = {
            line_id: row.order_line for line_id, row in document_rows.items() if row.order_line
        }
        linked = cls(spec, "", order_of=order_of)
        order_ids = sorted({order for line in lines if (order := linked._links(line)[0])})
        await lock_source_lines(
            connection,
            tenant_id=tenant_id,
            spec=spec,
            order_ids=order_ids,
            document_ids=document_ids,
            services=services,
        )
        return _Locked(order_ids, document_ids, document_rows, order_of)

    @classmethod
    async def load(
        cls,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        kind: InvoiceKind,
        invoice_id: UUID,
        lines: Sequence[Mapping[str, Any]],
        currency: str,
        places: int,
        rounding: str,
        features: Any,
        services: Any,
    ) -> SourceShares:
        """Lock and read the source lines, and what other invoices billed of them."""
        spec = document_source(kind)
        locked = await cls.lock(
            connection,
            tenant_id=tenant_id,
            kind=kind,
            lines=lines,
            features=features,
            services=services,
        )
        if locked is None:
            return cls(spec, currency)
        service = source_service(spec, services)

        async def sources(level: SourceLevel, rows: Mapping[UUID, Any]) -> dict[UUID, _Source]:
            headers = await service.headers(
                connection,
                tenant_id=tenant_id,
                level=level,
                ids={row.parent_id for row in rows.values()},
            )
            return {
                line_id: _Source(
                    terms=Terms.of_source(row, currency=headers[row.parent_id].currency_code),
                    tax_rate=to_decimal(row.tax_rate),
                    qty=row.qty,
                    amounts=row.amounts,
                    places=places,
                    rounding=rounding,
                )
                for line_id, row in rows.items()
                if row.parent_id in headers
            }

        orders = await sources(
            "order",
            await service.lines(
                connection, tenant_id=tenant_id, level="order", ids=locked.order_ids
            ),
        )
        # A receipt has no amounts of its own: its lines take from the order's.
        documents = await sources(
            "document",
            {key: row for key, row in locked.document_rows.items() if row.amounts is not None},
        )
        shares = cls(spec, currency, orders=orders, documents=documents, order_of=locked.order_of)
        for billed in await billed_lines(
            connection,
            tenant_id=tenant_id,
            spec=spec,
            order_ids=list(orders),
            document_ids=list(documents),
            exclude_invoice=invoice_id,
            services=services,
        ):
            shares.count(billed.row, billed.order, billed.document)
        return shares

    def _links(self, line: Mapping[str, Any]) -> tuple[UUID | None, UUID | None]:
        """The order line and the delivery/receipt line that ``line`` bills."""
        level = self._spec.document
        document = _link(line, level.line_field) if level is not None else None
        order = _link(line, self._spec.order_line_field)
        if order is None and document is not None:
            order = self._order_of.get(document)
        return order, document

    def count(
        self, row: Mapping[str, Any], order_id: UUID | None, document_id: UUID | None
    ) -> None:
        """Count another invoice's line against its sources."""
        discount = to_decimal(row.get("discount_amount"))
        amounts = LineAmounts(row["amount"] + discount, discount, row["tax_amount"])
        terms = Terms.of(row, currency=row["currency_code"])
        for source in self._on_terms(terms, order_id, document_id):
            if source is not None:
                source.add(row, amounts)

    def _on_terms(
        self, terms: Terms, order_id: UUID | None, document_id: UUID | None
    ) -> tuple[_Source | None, _Source | None]:
        """The order line and the delivery line, each only if it has these ``terms``."""
        order = self._orders.get(order_id) if order_id is not None else None
        document = self._documents.get(document_id) if document_id is not None else None
        return (
            order if order is not None and order.terms == terms else None,
            document if document is not None and document.terms == terms else None,
        )

    def take(self, line: Mapping[str, Any]) -> Share | None:
        """``line``'s share, or ``None`` when it bills no source line on its terms.

        The line that completes the order takes what is left of the order.
        Otherwise a delivery note's line counts before the order's, because
        the invoice then shows what that delivery note shows, unless the
        note has another tax rate, such as none.
        """
        qty, tax_rate = to_decimal(line.get("qty")), to_decimal(line.get("tax_rate"))
        terms = Terms.of(line, currency=self._currency)
        order, document = self._on_terms(terms, *self._links(line))
        if document is not None and (
            order is None or (not order.completes(qty) and document.tax_rate == tax_rate)
        ):
            share = self._document_share(document, order, qty)
        elif order is not None:
            share = order.share(qty)
        else:
            return None
        for source in (order, document):
            if source is not None:
                source.add(line, share.amounts)
        return share

    @staticmethod
    def _document_share(document: _Source, order: _Source | None, qty: Decimal) -> Share:
        """``qty`` of a delivery line, but no more than its order line has left.

        Direct invoices of the order can have taken some of it. The order limits
        the tax only when both are taxed at the same rate.
        """
        share = document.share(qty)
        left = order.left(qty) if order is not None else None
        if order is None or left is None:
            return share
        if not (order.tax_shared and order.tax_rate == document.tax_rate):
            left = replace(left, tax=share.amounts.tax)
        return replace(share, amounts=share.amounts.at_most(left))
