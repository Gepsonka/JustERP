"""Build and validate the grouped tax rows shared by every provider (issue #63).

Country packs return per-line results; this helper is the one place that
groups them into ``TaxTotal`` rows, sorts them deterministically and sums
the charged lines into the document tax total. The engine validator uses
the same helper, so a provider cannot hand-build a shape the kernel would
have built differently.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from erp_core.tax.types import TaxBreakdown, TaxContext, TaxLineResult, TaxTotal

__all__ = ["build_breakdown", "total_key"]


def total_key(item: TaxLineResult | TaxTotal) -> tuple[object, ...]:
    """Stable grouping key: one stored row per distinct tax code/rule."""
    return (
        item.tax_code,
        item.tax_category,
        item.rate,
        item.account_role,
        item.reverse_charge,
        item.exemption_reason,
        item.charged,
    )


def build_breakdown(
    provider: str, results: Sequence[TaxLineResult], context: TaxContext
) -> TaxBreakdown:
    """Group line results into totals and sum the charged taxes.

    ``tax_total`` is the sum of charged line taxes (reverse charge is
    self-assessed and excluded), quantized to the context's currency
    places. The rows are sorted by their grouping key so the document and
    the ledger see a deterministic order.
    """
    groups: dict[tuple[object, ...], TaxTotal] = {}
    for result in results:
        key = total_key(result)
        existing = groups.get(key)
        if existing is None:
            groups[key] = TaxTotal(
                tax_code=result.tax_code,
                tax_category=result.tax_category,
                rate=result.rate,
                taxable_base=result.taxable_base,
                tax_amount=result.tax_amount,
                account_role=result.account_role,
                reverse_charge=result.reverse_charge,
                exemption_reason=result.exemption_reason,
                charged=result.charged,
            )
        else:
            groups[key] = TaxTotal(
                tax_code=existing.tax_code,
                tax_category=existing.tax_category,
                rate=existing.rate,
                taxable_base=existing.taxable_base + result.taxable_base,
                tax_amount=existing.tax_amount + result.tax_amount,
                account_role=existing.account_role,
                reverse_charge=existing.reverse_charge,
                exemption_reason=existing.exemption_reason,
                charged=existing.charged,
            )
    tax_total = sum((item.tax_amount for item in results if item.charged), Decimal(0))
    return TaxBreakdown(
        provider=provider,
        lines=tuple(results),
        totals=tuple(groups[key] for key in sorted(groups)),
        tax_total=context.quantize(tax_total),
    )
