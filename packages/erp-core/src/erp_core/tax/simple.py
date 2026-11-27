"""The built-in simple-percentage tax provider (issue #63).

This is the kernel's fallback and the exact behaviour invoicing had before
the tax engine existed: each line carries a percentage on its own net
amount, each line tax is rounded with the document currency's places, and
the document tax total is the sum of the rounded line taxes.

The provider is pure: it never touches a database, so a minimal build and
an invoice draft without a configured country pack keep working
unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from erp_core.tax.breakdown import build_breakdown
from erp_core.tax.types import (
    ROUNDINGS,
    AccountRole,
    TaxBreakdown,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    format_rate,
)

__all__ = ["SIMPLE_PROVIDER_CODE", "SimpleTaxProvider", "simple_tax_amount"]

#: Stable code of the fallback provider (``core.tax_settings.provider``).
SIMPLE_PROVIDER_CODE: Final = "simple"


def simple_tax_amount(
    amount: Decimal, rate: Decimal | None, *, places: int, rounding: str = "half_up"
) -> Decimal:
    """The one pure percentage rule (also used by the legacy money helper)."""
    try:
        mode = ROUNDINGS[rounding]
    except KeyError as exc:
        raise ValueError(f"Unknown rounding rule {rounding!r}") from exc
    ratio = rate if rate is not None else Decimal(0)
    return (amount * ratio / Decimal(100)).quantize(Decimal(1).scaleb(-places), rounding=mode)


class SimpleTaxProvider:
    """Percentage-per-line tax, the kernel fallback (today's behaviour)."""

    code = SIMPLE_PROVIDER_CODE

    async def calculate(self, context: TaxContext, lines: Sequence[TaxLineInput]) -> TaxBreakdown:
        """Price every line at its own percentage (zero when absent)."""
        results: list[TaxLineResult] = []
        for index, line in enumerate(lines):
            base = context.quantize(line.net_amount)
            # A percentage is not money: keep every digit the caller gave
            # (7.5 stays 7.5) and quantize only the resulting tax.
            rate = line.tax_rate if line.tax_rate is not None else Decimal(0)
            tax = context.quantize(base * rate / Decimal(100))
            role: AccountRole = "output" if context.transaction_kind == "sale" else "input"
            results.append(
                TaxLineResult(
                    line_index=index,
                    tax_code=f"simple-{format_rate(rate)}",
                    tax_category=line.tax_category or "standard",
                    rate=rate,
                    taxable_base=base,
                    tax_amount=tax,
                    account_role=role,
                )
            )
        return build_breakdown(self.code, results, context)
