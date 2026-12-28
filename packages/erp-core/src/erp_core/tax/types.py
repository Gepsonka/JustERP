"""Plain tax data types shared by the kernel and country packs (issue #63).

The tax engine is a kernel service (``ARCHITECTURE.md`` §20): the kernel
owns the protocol, the data shapes and the fallback provider, while an
optional country module supplies the actual rules. Nothing here imports a
module or a document type, so the interface works in a minimal build too.

Money is always :class:`~decimal.Decimal`, never float. Rounding follows
the currency's own places and rule carried on :class:`TaxContext`; the
provider returns a deterministic result for the same context and lines.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Any, Final, Literal, Protocol, runtime_checkable
from uuid import UUID

__all__ = [
    "AccountRole",
    "TaxAccountProvider",
    "TaxAccounts",
    "TaxBreakdown",
    "TaxContext",
    "TaxLineInput",
    "TaxLineResult",
    "TaxProvider",
    "TaxTotal",
    "TransactionKind",
]

#: Sale documents charge output tax; purchase documents receive input tax.
TransactionKind = Literal["sale", "purchase"]

#: Which side of the VAT ledger a tax line belongs to.
AccountRole = Literal["output", "input"]

#: Rounding rule names shared with the currency master data.
ROUNDINGS: Final = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "up": ROUND_UP,
    "down": ROUND_DOWN,
}


@dataclass(frozen=True, slots=True)
class TaxContext:
    """Everything a provider may use to price one document.

    ``connection`` is an optional request-transaction handle for a country
    pack's own read-only lookups (rate rows and its settings). The engine
    itself never writes through it, and ``calculate`` is deterministic for
    the same stored data. A provider that does not need stored rates
    ignores it (the built-in simple provider does).
    """

    tenant_id: UUID
    transaction_kind: TransactionKind
    document_date: date
    currency: str
    places: int
    rounding: str = "half_up"
    tax_country: str | None = None
    party_country: str | None = None
    party_tax_number: str | None = None
    party_tax_status: str | None = None
    company_id: UUID | None = None
    #: The language of the document: a reason that is printed on it is written in it.
    language: str = "en"
    #: Opaque request-scoped asyncpg connection for provider lookups.
    connection: Any = field(default=None, repr=False, compare=False)

    def quantize(self, value: Decimal) -> Decimal:
        """Round ``value`` to the currency's places with its own rule.

        An unknown rounding name is a wiring error, never a silent
        fallback: money must never be rounded by a rule the caller did not
        ask for.
        """
        try:
            mode = ROUNDINGS[self.rounding]
        except KeyError as exc:
            raise ValueError(f"Unknown rounding rule {self.rounding!r}") from exc
        return value.quantize(Decimal(1).scaleb(-self.places), rounding=mode)


@dataclass(frozen=True, slots=True)
class TaxLineInput:
    """One document line the engine must price.

    ``net_amount`` is already rounded to the document currency. A
    ``tax_rate`` set here is an explicit override; ``None`` means the
    provider's category/default rules apply. ``tax_category`` is the
    country pack's category code (for example ``standard`` or ``exempt``).
    """

    net_amount: Decimal
    tax_rate: Decimal | None = None
    tax_category: str | None = None
    item: str | None = None


@dataclass(frozen=True, slots=True)
class TaxLineResult:
    """The tax computed for one input line.

    ``tax_amount`` is the tax the rule computes, even for a reverse-charge
    line the seller does not charge. ``charged`` says whether it enters the
    document total (reverse charge sets it false); the stored tax line and
    the ledger use both values.
    """

    line_index: int
    tax_code: str
    tax_category: str
    rate: Decimal
    taxable_base: Decimal
    tax_amount: Decimal
    account_role: AccountRole = "output"
    reverse_charge: bool = False
    exemption_reason: str | None = None
    charged: bool = True


@dataclass(frozen=True, slots=True)
class TaxTotal:
    """One stored tax row: the sum of lines sharing the same tax code."""

    tax_code: str
    tax_category: str
    rate: Decimal
    taxable_base: Decimal
    tax_amount: Decimal
    account_role: AccountRole = "output"
    reverse_charge: bool = False
    exemption_reason: str | None = None
    charged: bool = True


@dataclass(frozen=True, slots=True)
class TaxBreakdown:
    """A validated calculation: per-line results, grouped rows and totals."""

    provider: str
    lines: tuple[TaxLineResult, ...]
    totals: tuple[TaxTotal, ...]
    tax_total: Decimal


@dataclass(frozen=True, slots=True)
class TaxAccounts:
    """A country pack's preferred VAT accounts (``None`` falls back)."""

    output: UUID | None = None
    input: UUID | None = None


@runtime_checkable
class TaxProvider(Protocol):
    """A pluggable tax calculation (one active provider per tenant).

    Implementations are registered as ``tax.provider.<code>`` services and
    declare a matching ``tax.provider.<code>`` feature so the engine can
    tenant-gate them. ``calculate`` may be async for the provider's own
    read-only rate/settings lookups; it must never write.
    """

    code: str

    async def calculate(self, context: TaxContext, lines: Sequence[TaxLineInput]) -> TaxBreakdown:
        """Price every input line for one document."""
        ...


@runtime_checkable
class TaxAccountProvider(Protocol):
    """Optional extension: a country pack's preferred VAT accounts."""

    async def resolve_accounts(self, connection: Any, *, tenant_id: UUID) -> TaxAccounts:
        """Return the pack's configured output/input VAT accounts."""
        ...


def text_or_none(value: object) -> str | None:
    """Trimmed text, or ``None`` for a blank/absent value."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def format_rate(rate: Decimal) -> str:
    """Stable human/code suffix for a percentage (``10.00`` -> ``10``)."""
    normalized = rate.normalize()
    return "0" if normalized == 0 else format(normalized, "f")
