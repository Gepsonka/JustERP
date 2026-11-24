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

from erp_core.tax.types import (
    AccountRole,
    TaxBreakdown,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxTotal,
)

__all__ = ["SIMPLE_PROVIDER_CODE", "SimpleTaxProvider"]

#: Stable code of the fallback provider (``core.tax_settings.provider``).
SIMPLE_PROVIDER_CODE: Final = "simple"


def _rate_text(rate: Decimal) -> str:
    """Stable code suffix: ``10`` for ``10.00``, ``0`` for zero."""
    normalized = rate.normalize()
    if normalized == 0:
        return "0"
    return format(normalized, "f")


class SimpleTaxProvider:
    """Percentage-per-line tax, the kernel fallback (today's behaviour)."""

    code = SIMPLE_PROVIDER_CODE

    async def calculate(self, context: TaxContext, lines: Sequence[TaxLineInput]) -> TaxBreakdown:
        """Price every line at its own percentage (zero when absent)."""
        results: list[TaxLineResult] = []
        groups: dict[tuple[str, str, Decimal, str, bool, str | None, bool], TaxTotal] = {}
        for index, line in enumerate(lines):
            base = context.quantize(line.net_amount)
            rate = context.quantize(line.tax_rate if line.tax_rate is not None else Decimal(0))
            tax = context.quantize(base * rate / Decimal(100))
            code = f"simple-{_rate_text(rate)}"
            category = line.tax_category or "standard"
            role: AccountRole = "output" if context.transaction_kind == "sale" else "input"
            result = TaxLineResult(
                line_index=index,
                tax_code=code,
                tax_category=category,
                rate=rate,
                taxable_base=base,
                tax_amount=tax,
                account_role=role,
            )
            results.append(result)
            key = (code, category, rate, role, False, None, True)
            existing = groups.get(key)
            if existing is None:
                groups[key] = TaxTotal(
                    tax_code=code,
                    tax_category=category,
                    rate=rate,
                    taxable_base=base,
                    tax_amount=tax,
                    account_role=role,
                )
            else:
                groups[key] = TaxTotal(
                    tax_code=existing.tax_code,
                    tax_category=existing.tax_category,
                    rate=existing.rate,
                    taxable_base=existing.taxable_base + base,
                    tax_amount=existing.tax_amount + tax,
                    account_role=existing.account_role,
                )
        tax_total = sum((result.tax_amount for result in results if result.charged), Decimal(0))
        return TaxBreakdown(
            provider=self.code,
            lines=tuple(results),
            totals=tuple(groups[key] for key in sorted(groups)),
            tax_total=context.quantize(tax_total),
        )
