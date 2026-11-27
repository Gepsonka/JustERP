"""One focused test per tax-breakdown guard (issue #63 review).

Each case mutates a valid simple-provider result so exactly one kernel guard
can fire, then asserts the exception type, field and message. Removing a
guard makes its case pass, which keeps the validator independently proven.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.tax import (
    SimpleTaxProvider,
    TaxBreakdown,
    TaxCalculationError,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxTotal,
    calculate,
)

TENANT = UUID(int=1)


def context() -> TaxContext:
    return TaxContext(
        tenant_id=TENANT,
        transaction_kind="sale",
        document_date=date(2026, 1, 1),
        currency="EUR",
        places=2,
    )


def lines() -> tuple[TaxLineInput, ...]:
    return (
        TaxLineInput(net_amount=Decimal("100.00"), tax_rate=Decimal("10")),
        TaxLineInput(net_amount=Decimal("50.00"), tax_rate=Decimal("10")),
    )


class _Provider:
    def __init__(self, code: str, mutate: Callable[[TaxBreakdown], object]) -> None:
        self.code = code
        self._mutate = mutate

    async def calculate(self, context: TaxContext, lines: Any) -> Any:
        result = await SimpleTaxProvider().calculate(context, lines)
        result = replace(result, provider=self.code)
        return self._mutate(result)


async def _refused(
    mutate: Callable[[TaxBreakdown], object],
    *,
    field: str,
    message: str,
    rows: tuple[TaxLineInput, ...] | None = None,
    code: str = "bad",
) -> None:
    provider = _Provider(code, mutate)
    with pytest.raises(TaxCalculationError) as caught:
        await calculate(context(), rows or lines(), provider=provider)
    assert caught.value.field_errors[0]["field"] == field
    assert message in caught.value.field_errors[0]["message"]


def _line(result: TaxBreakdown, index: int = 0, **changes: Any) -> TaxLineResult:
    return replace(result.lines[index], **changes)


def _total(result: TaxBreakdown, **changes: Any) -> TaxTotal:
    return replace(result.totals[0], **changes)


@pytest.mark.asyncio
async def test_provider_must_return_a_breakdown() -> None:
    provider = _Provider("bad", lambda _result: {"provider": "bad"})
    with pytest.raises(TaxCalculationError) as caught:
        await calculate(context(), lines(), provider=provider)
    assert caught.value.field_errors[0]["field"] == "provider"
    assert "did not return a tax breakdown" in caught.value.field_errors[0]["message"]


@pytest.mark.asyncio
async def test_provider_name_must_match_the_service_code() -> None:
    await _refused(
        lambda result: replace(result, provider="other"),
        field="provider",
        message="returned a breakdown named",
    )


@pytest.mark.asyncio
async def test_line_count_must_match_the_input() -> None:
    await _refused(
        lambda result: replace(result, lines=result.lines[:1]),
        field="lines",
        message="returned 1 line(s) for 2 input line(s)",
    )


@pytest.mark.asyncio
async def test_line_must_be_a_tax_line_result() -> None:
    await _refused(
        lambda result: replace(result, lines=(object(), result.lines[1])),  # type: ignore[arg-type]
        field="lines",
        message="invalid line",
    )


@pytest.mark.asyncio
async def test_line_index_must_be_in_range() -> None:
    await _refused(
        lambda result: replace(result, lines=(_line(result, 0, line_index=3), result.lines[1])),
        field="lines",
        message="invalid line index",
    )


@pytest.mark.asyncio
async def test_line_index_must_be_unique() -> None:
    await _refused(
        lambda result: replace(result, lines=(result.lines[0], _line(result, 1, line_index=0))),
        field="lines",
        message="repeats line index",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field_name", ["tax_code", "tax_category"])
async def test_line_code_and_category_must_not_be_blank(field_name: str) -> None:
    await _refused(
        lambda result: replace(
            result, lines=(_line(result, 0, **{field_name: " "}), result.lines[1])
        ),
        field="lines",
        message="no tax code or category",
    )


@pytest.mark.asyncio
async def test_account_role_must_be_output_or_input() -> None:
    await _refused(
        lambda result: replace(
            result, lines=(_line(result, 0, account_role="sideways"), result.lines[1])
        ),
        field="lines",
        message="invalid account role",
    )


@pytest.mark.asyncio
async def test_rate_must_stay_between_zero_and_hundred() -> None:
    await _refused(
        lambda result: replace(
            result, lines=(_line(result, 0, rate=Decimal("101")), result.lines[1])
        ),
        field="lines[0].rate",
        message="rate outside 0-100",
    )


@pytest.mark.asyncio
async def test_taxable_base_must_equal_the_input_net_amount() -> None:
    await _refused(
        lambda result: replace(
            result,
            lines=(_line(result, 0, taxable_base=Decimal("99.00")), result.lines[1]),
        ),
        field="lines[0].taxable_base",
        message="does not match its net amount",
    )


@pytest.mark.asyncio
async def test_tax_must_match_base_times_rate() -> None:
    wrong_line = _line(
        result := await SimpleTaxProvider().calculate(context(), lines()),
        0,
        tax_amount=Decimal("11.00"),
    )
    # Recompute the total so only the tax-formula guard can fire.
    wrong_total = _total(result, tax_amount=Decimal("26.00"))

    def mutate(_result: TaxBreakdown) -> TaxBreakdown:
        return replace(
            _result,
            lines=(wrong_line, _result.lines[1]),
            totals=(wrong_total,),
            tax_total=Decimal("26.00"),
        )

    await _refused(mutate, field="lines[0].tax_amount", message="inconsistent tax amount")


@pytest.mark.asyncio
async def test_reverse_charge_cannot_enter_the_document_total() -> None:
    await _refused(
        lambda result: replace(
            result,
            lines=(_line(result, 0, reverse_charge=True), result.lines[1]),
        ),
        field="lines[0].reverse_charge",
        message="reverse charge but enters the total",
    )


@pytest.mark.asyncio
async def test_totals_must_be_tax_total_objects() -> None:
    await _refused(
        lambda result: replace(result, totals=(object(),)),  # type: ignore[arg-type]
        field="totals",
        message="invalid total",
    )


@pytest.mark.asyncio
async def test_totals_must_not_repeat_a_key() -> None:
    await _refused(
        lambda result: replace(result, totals=(result.totals[0], result.totals[0])),
        field="totals",
        message="repeats a tax total",
    )


@pytest.mark.asyncio
async def test_totals_must_match_the_line_grouping() -> None:
    await _refused(
        lambda result: replace(result, totals=(_total(result, tax_amount=Decimal("14.00")),)),
        field="totals",
        message="do not match its line results",
    )


@pytest.mark.asyncio
async def test_totals_order_is_deterministic() -> None:
    rows = (
        TaxLineInput(net_amount=Decimal("100.00"), tax_rate=Decimal("10")),
        TaxLineInput(net_amount=Decimal("100.00"), tax_rate=Decimal("5")),
    )
    await _refused(
        lambda result: replace(result, totals=tuple(reversed(result.totals))),
        field="totals",
        message="do not match its line results",
        rows=rows,
    )


@pytest.mark.asyncio
async def test_totals_use_the_currency_scale() -> None:
    await _refused(
        lambda result: replace(result, totals=(_total(result, tax_amount=Decimal("15.0")),)),
        field="totals",
        message="do not use 2 decimal place(s)",
    )


@pytest.mark.asyncio
async def test_tax_total_uses_the_currency_scale() -> None:
    await _refused(
        lambda result: replace(result, tax_total=Decimal("15.0")),
        field="tax_total",
        message="does not use 2 decimal place(s)",
    )


@pytest.mark.asyncio
async def test_tax_total_sums_only_charged_lines() -> None:
    result = await SimpleTaxProvider().calculate(context(), lines())
    uncharged_line = replace(result.lines[0], charged=False)
    uncharged_total = replace(
        result.totals[0],
        taxable_base=Decimal("100.00"),
        tax_amount=Decimal("10.00"),
        charged=False,
    )

    # A provider claiming 15.00 while every line is uncharged must be refused;
    # dropping the charged filter in build_breakdown would accept it.
    def mutate(valid: TaxBreakdown) -> TaxBreakdown:
        return replace(
            valid,
            lines=(uncharged_line,),
            totals=(uncharged_total,),
            tax_total=Decimal("15.00"),
        )

    await _refused(
        mutate,
        field="tax_total",
        message="does not equal its charged line taxes",
        rows=(TaxLineInput(net_amount=Decimal("100.00"), tax_rate=Decimal("10")),),
    )


@pytest.mark.asyncio
async def test_non_finite_line_amount_is_refused() -> None:
    await _refused(
        lambda result: replace(
            result, lines=(_line(result, 0, tax_amount=Decimal("NaN")), result.lines[1])
        ),
        field="lines[0].tax_amount",
        message="non-finite",
    )
