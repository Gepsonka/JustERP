"""The country-pack contract helper must reject broken providers (issue #63)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from erp_core.tax import (
    SimpleTaxProvider,
    TaxBreakdown,
    TaxContext,
    TaxContractError,
    TaxLineInput,
    assert_provider_contract,
)


class _NoCode:
    code = ""

    async def calculate(self, context: TaxContext, lines: Any) -> TaxBreakdown:
        return await SimpleTaxProvider().calculate(context, lines)


class _Noisy(SimpleTaxProvider):
    code = "noisy"

    def __init__(self) -> None:
        self.calls = 0

    async def calculate(self, context: TaxContext, lines: Any) -> TaxBreakdown:
        result = await SimpleTaxProvider().calculate(context, lines)
        self.calls += 1
        category = "standard" if self.calls % 2 else "alternate"
        line = replace(result.lines[0], tax_category=category)
        total = replace(result.totals[0], tax_category=category)
        return replace(result, provider=self.code, lines=(line,), totals=(total,))


class _WrongName(SimpleTaxProvider):
    code = "declared"

    async def calculate(self, context: TaxContext, lines: Any) -> TaxBreakdown:
        result = await SimpleTaxProvider().calculate(context, lines)
        return replace(result, provider="other")


class _Inconsistent(SimpleTaxProvider):
    code = "inconsistent"

    async def calculate(self, context: TaxContext, lines: Any) -> TaxBreakdown:
        result = await SimpleTaxProvider().calculate(context, lines)
        return replace(result, provider=self.code, tax_total=result.tax_total + 1)


@pytest.mark.asyncio
async def test_missing_protocol_is_rejected() -> None:
    with pytest.raises(TaxContractError, match="does not implement TaxProvider"):
        await assert_provider_contract(object())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_missing_code_is_rejected() -> None:
    with pytest.raises(TaxContractError, match="non-empty code"):
        await assert_provider_contract(_NoCode())


@pytest.mark.asyncio
async def test_nondeterministic_provider_is_rejected() -> None:
    with pytest.raises(TaxContractError, match="not deterministic"):
        await assert_provider_contract(_Noisy())


@pytest.mark.asyncio
async def test_wrong_breakdown_name_is_rejected() -> None:
    with pytest.raises(TaxContractError, match="kernel rejected"):
        await assert_provider_contract(_WrongName())


@pytest.mark.asyncio
async def test_inconsistent_breakdown_is_rejected() -> None:
    with pytest.raises(TaxContractError, match="kernel rejected"):
        await assert_provider_contract(_Inconsistent())


@pytest.mark.asyncio
async def test_accepts_a_valid_provider_and_returns_its_result() -> None:
    result = await assert_provider_contract(
        SimpleTaxProvider(),
        lines=(TaxLineInput(net_amount=Decimal("10.00")),),
    )
    assert result.provider == "simple"
