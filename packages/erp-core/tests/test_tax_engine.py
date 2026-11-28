"""Kernel tax engine tests (issue #63).

Pure tests: the protocol, the built-in simple provider, rounding with the
document currency's places, credit-note style negative amounts, grouping
drift over many lines, provider failures and inconsistent breakdowns, and
the tenant feature gate. No database is needed.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core import errors
from erp_core.services import ServiceRegistry
from erp_core.tax import (
    SIMPLE_PROVIDER_CODE,
    SimpleTaxProvider,
    TaxAccounts,
    TaxBreakdown,
    TaxCalculationError,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxProvider,
    TaxTotal,
    assert_provider_contract,
    calculate,
    calculate_for_tenant,
    configured_provider_code,
    provider_feature,
    provider_service_name,
    resolve_provider,
)

TENANT = uuid4()


def context(
    *,
    places: int = 2,
    rounding: str = "half_up",
    kind: str = "sale",
    currency: str = "EUR",
    document_date: date = date(2026, 1, 1),
) -> TaxContext:
    return TaxContext(
        tenant_id=TENANT,
        transaction_kind=kind,  # type: ignore[arg-type]
        document_date=document_date,
        currency=currency,
        places=places,
        rounding=rounding,
    )


def line(amount: str, rate: str | None = None, category: str | None = None) -> TaxLineInput:
    return TaxLineInput(
        net_amount=Decimal(amount),
        tax_rate=Decimal(rate) if rate is not None else None,
        tax_category=category,
    )


class _Provider:
    def __init__(self, code: str, mutate: Any = None) -> None:
        self.code = code
        self._mutate = mutate
        self._simple = SimpleTaxProvider()

    async def calculate(self, ctx: TaxContext, lines: Any) -> TaxBreakdown:
        result = await self._simple.calculate(ctx, lines)
        result = replace(result, provider=self.code)
        return self._mutate(result) if self._mutate is not None else result

    async def resolve_accounts(self, connection: Any, *, tenant_id: UUID) -> TaxAccounts:
        del connection, tenant_id
        return TaxAccounts()


class _Features:
    def __init__(self, available: set[str]) -> None:
        self._available = available

    async def available(self, feature: str) -> bool:
        return feature in self._available


class _Connection:
    """Minimal connection for configured_provider_code/calculate_for_tenant."""

    def __init__(self, provider: str | None, *, table: bool = True) -> None:
        self.provider = provider
        self.table = table

    async def fetchval(self, query: str, *args: Any) -> Any:
        del query, args
        return "core.tax_settings" if self.table else None

    async def fetchrow(self, query: str, *args: Any) -> Any:
        del query, args
        if not self.table:
            raise asyncpg.UndefinedTableError("core.tax_settings does not exist")
        if self.provider is None:
            return None
        return {"provider": self.provider}


@pytest.mark.asyncio
async def test_simple_provider_matches_the_previous_percentage_math() -> None:
    result = await calculate(
        context(),
        [line("200.00", "10"), line("49.50", "0")],
        provider=SimpleTaxProvider(),
    )
    assert result.provider == SIMPLE_PROVIDER_CODE
    assert [str(item.tax_amount) for item in result.lines] == ["20.00", "0.00"]
    assert str(result.tax_total) == "20.00"
    assert [
        (str(total.rate), str(total.taxable_base), str(total.tax_amount)) for total in result.totals
    ] == [
        ("0", "49.50", "0.00"),
        ("10", "200.00", "20.00"),
    ]


@pytest.mark.asyncio
async def test_currency_places_jpy_zero_and_kwd_three() -> None:
    jpy = await calculate(
        context(places=0, currency="JPY"),
        [line("1000", "10")],
        provider=SimpleTaxProvider(),
    )
    assert str(jpy.tax_total) == "100"
    assert str(jpy.lines[0].taxable_base) == "1000"

    kwd = await calculate(
        context(places=3, currency="KWD"),
        [line("3.085", "5")],
        provider=SimpleTaxProvider(),
    )
    assert str(kwd.tax_total) == "0.154"
    assert str(kwd.lines[0].tax_amount) == "0.154"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rounding", "expected"),
    [("half_up", "2.35"), ("half_even", "2.34"), ("up", "2.35"), ("down", "2.34")],
)
async def test_rounding_rules_are_honoured(rounding: str, expected: str) -> None:
    result = await calculate(
        context(rounding=rounding),
        [line("23.45", "10")],
        provider=SimpleTaxProvider(),
    )
    assert str(result.tax_total) == expected


@pytest.mark.asyncio
async def test_default_zero_rate_and_unknown_rounding() -> None:
    zero = await calculate(context(), [line("100.00")], provider=SimpleTaxProvider())
    assert str(zero.tax_total) == "0.00"
    assert str(zero.lines[0].rate) == "0"
    with pytest.raises(ValueError, match="Unknown rounding rule"):
        context(rounding="nonsense").quantize(Decimal("1.005"))


async def test_zero_and_negative_amounts_are_deterministic() -> None:
    result = await calculate(
        context(),
        [line("0.00", "27"), line("-100.00", "27")],
        provider=SimpleTaxProvider(),
    )
    assert str(result.tax_total) == "-27.00"
    assert [str(item.tax_amount) for item in result.lines] == ["0.00", "-27.00"]
    assert str(result.totals[0].taxable_base) == "-100.00"


@pytest.mark.asyncio
async def test_many_lines_round_per_line_not_on_the_document_total() -> None:
    lines = [line("0.99", "27") for _ in range(9)]
    result = await calculate(context(), lines, provider=SimpleTaxProvider())
    # 9 x round(0.2673) = 9 x 0.27 = 2.43; document rounding would be 2.41.
    assert str(result.tax_total) == "2.43"
    assert str(result.totals[0].taxable_base) == "8.91"


@pytest.mark.asyncio
async def test_purchase_role_and_grouping_by_rate_and_category() -> None:
    result = await calculate(
        context(kind="purchase"),
        [line("100.00", "27", "standard"), line("50.00", "27", "standard"), line("10.00", "5")],
        provider=SimpleTaxProvider(),
    )
    assert {item.account_role for item in result.lines} == {"input"}
    assert len(result.totals) == 2
    assert [(str(t.rate), str(t.taxable_base), str(t.tax_amount)) for t in result.totals] == [
        ("27", "150.00", "40.50"),
        ("5", "10.00", "0.50"),
    ]


@pytest.mark.asyncio
async def test_provider_contract_helper_accepts_the_simple_provider() -> None:
    result = await assert_provider_contract(SimpleTaxProvider())
    assert result.provider == "simple"


@pytest.mark.asyncio
async def test_unknown_provider_code_is_refused_not_silently_fallen_back() -> None:
    registry = ServiceRegistry()
    registry.freeze()
    with pytest.raises(TaxCalculationError, match="not available") as caught:
        resolve_provider(registry, "nope")
    assert caught.value.field_errors[0]["field"] == "provider"


@pytest.mark.asyncio
async def test_registered_provider_resolves_by_stable_service_name() -> None:
    registry = ServiceRegistry()
    registry.provide(provider_service_name("hu"), _Provider("hu"), module="fact")
    registry.freeze()
    provider = resolve_provider(registry, "HU")
    assert isinstance(provider, TaxProvider)
    result = await calculate(context(), [line("100.00", "27")], provider=provider)
    assert result.provider == "hu"


@pytest.mark.asyncio
async def test_provider_exception_becomes_a_clear_refusal() -> None:
    class Exploding:
        code = "boom"

        async def calculate(self, ctx: TaxContext, lines: Any) -> TaxBreakdown:
            raise RuntimeError("database on fire")

    with pytest.raises(TaxCalculationError, match="could not calculate") as caught:
        await calculate(context(), [line("10.00")], provider=Exploding())
    assert caught.value.field_errors[0]["field"] == "provider"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: replace(result, tax_total=Decimal("999.00")),
        lambda result: replace(result, lines=()),
        lambda result: replace(result, provider="not-the-provider"),
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], taxable_base=Decimal("99.00")),),
            totals=(replace(result.totals[0], taxable_base=Decimal("99.00")),),
        ),
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], tax_amount=Decimal("9.999")),),
        ),
        # Numerically equal but the wrong scale: money is asserted exactly.
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], tax_amount=Decimal("10.0")),),
        ),
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], taxable_base=Decimal("100.0")),),
        ),
        lambda result: replace(result, tax_total=Decimal("10.0")),
        lambda result: replace(
            result,
            totals=(replace(result.totals[0], tax_amount=Decimal("10.0")),),
        ),
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], account_role="sideways"),),
        ),
        lambda result: replace(
            result,
            lines=(replace(result.lines[0], reverse_charge=True, charged=True),),
        ),
        lambda result: replace(result, totals=()),
    ],
)
async def test_inconsistent_breakdown_is_refused(mutate: Any) -> None:
    provider = _Provider("broken", mutate)
    with pytest.raises(TaxCalculationError):
        await calculate(context(), [line("100.00", "10")], provider=provider)


@pytest.mark.asyncio
async def test_duplicate_line_index_is_refused() -> None:
    def duplicate(result: TaxBreakdown) -> TaxBreakdown:
        return replace(
            result, lines=(result.lines[0], replace(result.lines[0], tax_amount=Decimal("0.00")))
        )

    with pytest.raises(TaxCalculationError, match="repeats line index"):
        await calculate(
            context(),
            [line("100.00", "10"), line("50.00", "10")],
            provider=_Provider("dup", duplicate),
        )


@pytest.mark.asyncio
async def test_provider_failure_validation_errors_keep_their_field() -> None:
    class Refusing:
        code = "refuse"

        async def calculate(self, ctx: TaxContext, lines: Any) -> TaxBreakdown:
            raise errors.ValidationError(
                "bad category", field_errors=[{"field": "lines[0].tax_category", "message": "x"}]
            )

    with pytest.raises(errors.ValidationError) as caught:
        await calculate(context(), [line("1.00")], provider=Refusing())
    assert caught.value.field_errors[0]["field"] == "lines[0].tax_category"


@pytest.mark.asyncio
async def test_configured_provider_code_reads_the_singleton_and_defaults() -> None:
    assert await configured_provider_code(_Connection(None), tenant_id=TENANT) == "simple"
    assert await configured_provider_code(_Connection(" hu "), tenant_id=TENANT) == "hu"
    assert (
        await configured_provider_code(_Connection("hu", table=False), tenant_id=TENANT) == "simple"
    )


@pytest.mark.asyncio
async def test_tenant_gate_refuses_a_disabled_provider_feature() -> None:
    registry = ServiceRegistry()
    registry.provide(provider_service_name("hu"), _Provider("hu"), module="fact")
    registry.freeze()
    with pytest.raises(TaxCalculationError, match="not enabled") as caught:
        await calculate_for_tenant(
            _Connection("hu"),
            services=registry,
            tenant_id=TENANT,
            context=context(),
            lines=[line("100.00", "27")],
            features=_Features(set()),
        )
    assert caught.value.field_errors[0]["field"] == "provider"

    result = await calculate_for_tenant(
        _Connection("hu"),
        services=registry,
        tenant_id=TENANT,
        context=context(),
        lines=[line("100.00", "27")],
        features=_Features({provider_feature("hu")}),
    )
    assert result.provider == "hu"


@pytest.mark.asyncio
async def test_calculate_defaults_to_the_simple_provider() -> None:
    result = await calculate(context(), [line("100.00", "10")])
    assert result.provider == "simple"
    assert str(result.tax_total) == "10.00"


@pytest.mark.asyncio
async def test_totals_are_the_exact_grouping_of_line_results() -> None:
    result = await calculate(
        context(),
        [line("10.00", "27", "standard"), line("10.00", "27", "reduced")],
        provider=SimpleTaxProvider(),
    )
    assert len(result.totals) == 2
    assert sum((total.tax_amount for total in result.totals), Decimal(0)) == result.tax_total
    assert all(isinstance(total, TaxTotal) for total in result.totals)
    assert all(isinstance(item, TaxLineResult) for item in result.lines)


class _CountryConnection:
    """TaxSettings + Company rows for the provider-suggestion tests."""

    def __init__(self, provider: str | None, country: str | None = "HU") -> None:
        self.provider = provider
        self.country = country

    async def fetchrow(self, query: str, *args: Any) -> Any:
        del args
        if "core.company" in query:
            if self.country is None:
                return None
            return {"country": self.country, "language": None}
        if "core.tax_settings" in query:
            if self.provider is None:
                return None
            return {"provider": self.provider}
        raise AssertionError(query)


class _CountryPack:
    code = "HU"

    def __init__(self) -> None:
        from erp_core.countries import CountryDefaults

        self.defaults = CountryDefaults(
            code="HU",
            name="Hungary",
            language="hu",
            locale="hu-HU",
            currency="HUF",
            default_tax_provider="hu",
        )

    def validate_tax_id(self, value: str) -> bool:
        return bool(value)


def _suggestion_registry(*, with_provider: bool = True) -> ServiceRegistry:
    from erp_core.countries import CountryPack, country_pack_service_name

    registry = ServiceRegistry()
    registry.provide(
        country_pack_service_name("HU"), _CountryPack(), module="fact", protocol=CountryPack
    )
    if with_provider:
        registry.provide(provider_service_name("hu"), _Provider("hu"), module="fact")
    registry.freeze()
    return registry


@pytest.mark.asyncio
async def test_configured_provider_uses_the_pack_suggestion_until_an_explicit_choice() -> None:
    from erp_core.countries import country_pack_feature

    registry = _suggestion_registry()
    features = _Features({country_pack_feature("HU"), provider_feature("hu")})
    assert (
        await configured_provider_code(
            _CountryConnection(None), tenant_id=TENANT, services=registry, features=features
        )
        == "hu"
    )
    # The lazy settings row stores "no explicit choice", not "simple".
    assert (
        await configured_provider_code(
            _CountryConnection(""), tenant_id=TENANT, services=registry, features=features
        )
        == "hu"
    )
    # Explicit choices win, including explicit simple.
    assert (
        await configured_provider_code(
            _CountryConnection("simple"), tenant_id=TENANT, services=registry, features=features
        )
        == "simple"
    )
    assert (
        await configured_provider_code(
            _CountryConnection("hu"), tenant_id=TENANT, services=registry, features=features
        )
        == "hu"
    )


@pytest.mark.asyncio
async def test_provider_suggestion_requires_services_and_the_provider_feature() -> None:
    from erp_core.countries import country_pack_feature

    registry = _suggestion_registry()
    assert await configured_provider_code(_CountryConnection(None), tenant_id=TENANT) == "simple"
    # Country pack enabled, suggested provider feature disabled.
    assert (
        await configured_provider_code(
            _CountryConnection(None),
            tenant_id=TENANT,
            services=registry,
            features=_Features({country_pack_feature("HU")}),
        )
        == "simple"
    )
    # Country pack itself disabled.
    assert (
        await configured_provider_code(
            _CountryConnection(None),
            tenant_id=TENANT,
            services=registry,
            features=_Features({provider_feature("hu")}),
        )
        == "simple"
    )
    # No country configured.
    assert (
        await configured_provider_code(
            _CountryConnection(None, country=None),
            tenant_id=TENANT,
            services=registry,
            features=_Features({country_pack_feature("HU"), provider_feature("hu")}),
        )
        == "simple"
    )


@pytest.mark.asyncio
async def test_calculate_for_tenant_passes_services_and_features_to_the_suggestion() -> None:
    from erp_core.countries import country_pack_feature

    registry = _suggestion_registry()
    result = await calculate_for_tenant(
        _CountryConnection(None),
        services=registry,
        tenant_id=TENANT,
        context=context(),
        lines=[line("100.00", "27")],
        features=_Features({country_pack_feature("HU"), provider_feature("hu")}),
    )
    assert result.provider == "hu"
