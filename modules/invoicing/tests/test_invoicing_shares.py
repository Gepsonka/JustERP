"""Orders, delivery notes and invoices share amounts without losing a cent (issue #440).

The classes the documents are saved with, without a database: Sales splits an
order line over delivery notes, and Invoicing splits both over invoices.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.line_amounts import NOTHING, LineAmounts, LinePart, price_amounts
from erp_invoicing.kinds import INVOICE_KINDS, SALES_INVOICE
from erp_invoicing.shares import SourceShares, _Source
from erp_invoicing.sources import document_source
from erp_invoicing.terms import Terms

try:
    from erp_sales.documents import _OrderLine, _OrderShares, _terms
except ImportError:  # pragma: no cover - Sales is an optional module
    pytest.skip("needs the workspace install: Sales absent", allow_module_level=True)

D = Decimal
SPEC = document_source(INVOICE_KINDS[SALES_INVOICE])
RULE = (2, "half_up")
MOST_ROUNDING = D("0.04")


@dataclass(frozen=True)
class Note:
    qty: Decimal
    amounts: LineAmounts
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, eq=False)
class Billed:
    """An invoice line; ``note`` is ``None`` when it bills the order itself."""

    qty: Decimal
    amounts: LineAmounts
    note: UUID | None


def _total(parts: Iterable[Note | Billed]) -> LineAmounts:
    return sum((part.amounts for part in parts), NOTHING)


class OrderLine:
    """One order line, its delivery notes and its invoice lines."""

    def __init__(self, qty: Decimal, rate: Decimal, discount: Decimal, tax: Decimal) -> None:
        self.id = uuid4()
        self.qty = qty
        self.row = {
            "currency_code": "USD",
            "rate": rate,
            "discount_percent": discount,
            "tax_rate": tax,
            "sales_order_line": self.id,
        }
        self.whole = self._price(qty)
        self.notes: list[Note] = []
        self.billed: list[Billed] = []

    def _price(self, qty: Decimal) -> LineAmounts:
        return price_amounts(
            qty,
            self.row["rate"],
            discount_percent=self.row["discount_percent"],
            tax_rate=self.row["tax_rate"],
            places=RULE[0],
            rounding=RULE[1],
        )

    def deliver(self, qty: Decimal) -> None:
        taken = [LinePart(note.qty, note.amounts) for note in self.notes]
        line = _OrderLine(_terms(self.row), LinePart(self.qty, self.whole), taken)
        amounts = _OrderShares({self.id: line}, RULE).take(
            {**self.row, "qty": qty}, self._price(qty)
        )
        self.notes.append(Note(qty, amounts))

    def _source(self, qty: Decimal, amounts: LineAmounts | None) -> _Source:
        return _Source(
            Terms.of(self.row, currency="USD"), self.row["tax_rate"], qty, amounts, *RULE
        )

    def _line(self, qty: Decimal, note: UUID | None) -> dict[str, Any]:
        return {**self.row, "qty": qty, "delivery_note_line": note}

    def invoice(self, *lines: tuple[Decimal, UUID | None]) -> None:
        """Save one invoice with these quantities, next to those that exist."""
        shares = SourceShares(
            SPEC,
            "USD",
            orders={self.id: self._source(self.qty, None)},
            documents={note.id: self._source(note.qty, note.amounts) for note in self.notes},
        )
        for other in self.billed:
            stored = {
                **self._line(other.qty, other.note),
                "amount": other.amounts.net,
                "discount_amount": other.amounts.discount,
                "tax_amount": other.amounts.tax,
            }
            shares.count(stored, self.id, other.note)
        for qty, note in lines:
            share = shares.take(self._line(qty, note))
            assert share is not None
            assert share.tax_rate == self.row["tax_rate"]
            # Rounding moves a part by a few cents at most, never more.
            assert abs(share.amounts.total - self._price(qty).total) <= MOST_ROUNDING
            assert min(share.amounts.net, share.amounts.discount, share.amounts.tax) >= 0
            self.billed.append(Billed(qty, share.amounts, note))

    def check(self, *, by_note: bool) -> None:
        """All of it is delivered and billed."""
        assert _total(self.notes) == self.whole
        assert _total(self.billed) == self.whole
        if by_note:
            for note in self.notes:
                assert _total(part for part in self.billed if part.note == note.id) == note.amounts


def _split(rng: random.Random, qty: int) -> list[Decimal]:
    parts = []
    while qty:
        parts.append(rng.randint(1, qty))
        qty -= parts[-1]
    return [D(part) for part in parts]


def _sample[T](rng: random.Random, items: Sequence[T]) -> list[T]:
    return rng.sample(items, rng.randint(0, len(items)))


def test_cent_sized_lines_bill_what_their_notes_say() -> None:
    """28 x 0.01 less 12.5% plus 18% is 0.28; three notes used to be billed 0.30."""
    line = OrderLine(D(28), D("0.01"), D("12.5"), D(18))
    for qty in (D(10), D(10), D(8)):
        line.deliver(qty)
    for note in line.notes:
        for _ in range(int(note.qty)):
            line.invoice((D(1), note.id))
    assert line.whole.total == D("0.28")
    line.check(by_note=True)


def test_a_note_beyond_the_order_keeps_its_price() -> None:
    """A draft that bills too much shows what it bills; submitting it is refused."""
    line = OrderLine(D(3), D(40), D(10), D(27))
    line.invoice((D(3), None))
    line.deliver(D(1))
    line.invoice((D(1), line.notes[0].id))
    assert line.billed[-1].amounts == line.notes[0].amounts
    assert line.notes[0].amounts.total == D("45.72")


@pytest.mark.parametrize("by_note", [True, False], ids=["from-notes", "also-from-the-order"])
def test_any_split_adds_up(by_note: bool) -> None:
    """Random splits, with notes and invoices cancelled and made again."""
    rng = random.Random(440)
    for _ in range(400):
        line = OrderLine(
            D(rng.randint(1, 30)),
            D(rng.choice([rng.randint(1, 30), rng.randint(1, 100000)])) / 1000,
            rng.choice([D(0), D("7.25"), D("12.5"), D("33.33"), D(99)]),
            rng.choice([D(0), D(5), D(18), D(27)]),
        )
        for qty in _split(rng, int(line.qty)):
            line.deliver(qty)
        for note in _sample(rng, line.notes):
            line.notes.remove(note)
            line.deliver(note.qty)

        lines: list[tuple[Decimal, UUID | None]] = [
            (qty, note.id if by_note or rng.random() < 0.5 else None)
            for note in line.notes
            for qty in _split(rng, int(note.qty))
        ]
        rng.shuffle(lines)
        while lines:
            count = rng.randint(1, 3)
            line.invoice(*lines[:count])
            lines = lines[count:]
        for _ in range(2):
            cancelled = _sample(rng, line.billed)
            line.billed = [part for part in line.billed if part not in cancelled]
            for part in cancelled:
                line.invoice((part.qty, part.note))
        line.check(by_note=by_note)
