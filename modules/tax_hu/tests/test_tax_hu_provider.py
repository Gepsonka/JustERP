"""Hungary VAT provider behaviour and install seed (issue #63).

DB tests against the ticket stack: seeded 27/18/5/0 rates, exempt/reverse
charge/intra-EU/export categories, validity-dated rate changes, the
line-override policy, reverse charge not entering the total, and the
pack's own output/input account mapping.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.tax import TaxContext, TaxLineInput, assert_provider_contract
from erp_tax_hu import module as tax_hu_module
from erp_tax_hu.provider import HungarianTaxProvider

pytestmark = pytest.mark.db


def _context(tenant_id: UUID, connection: Any, **overrides: Any) -> TaxContext:
    values: dict[str, Any] = {
        "tenant_id": tenant_id,
        "transaction_kind": "sale",
        "document_date": date(2026, 2, 1),
        "currency": "HUF",
        "places": 0,
        "tax_country": "HU",
        "party_country": "HU",
        "connection": connection,
    }
    values.update(overrides)
    return TaxContext(**values)


async def _calculate(tenant: dict[str, Any], lines: list[TaxLineInput], **overrides: Any) -> Any:
    return await HungarianTaxProvider().calculate(
        _context(tenant["tenant_id"], tenant["admin"], **overrides), lines
    )


async def test_install_seeds_categories_and_rates_idempotently(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    for _ in range(2):
        await tax_hu_module.on_install(
            type("Ctx", (), {"tenant_id": tenant["tenant_id"], "connection": admin})()  # type: ignore[arg-type]
        )
    categories = await admin.fetchval(
        "SELECT count(*) FROM tax_hu.tax_category WHERE tenant_id = $1", tenant["tenant_id"]
    )
    rates = await admin.fetchval(
        "SELECT count(*) FROM tax_hu.tax_rate WHERE tenant_id = $1", tenant["tenant_id"]
    )
    assert categories == 8
    assert rates == 8


async def test_standard_reduced_and_zero_rates(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [
            TaxLineInput(net_amount=Decimal("1000"), tax_category="standard"),
            TaxLineInput(net_amount=Decimal("1000"), tax_category="reduced18"),
            TaxLineInput(net_amount=Decimal("1000"), tax_category="reduced5"),
            TaxLineInput(net_amount=Decimal("1000"), tax_category="zero"),
        ],
    )
    assert [(str(total.rate), str(total.tax_amount)) for total in result.totals] == [
        ("0", "0"),
        ("18", "180"),
        ("27", "270"),
        ("5", "50"),
    ]
    assert str(result.tax_total) == "500"


async def test_exempt_intra_eu_and_export_store_the_reason(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [
            TaxLineInput(net_amount=Decimal("1000"), tax_category="exempt"),
            TaxLineInput(net_amount=Decimal("1000"), tax_category="intra_eu"),
            TaxLineInput(net_amount=Decimal("1000"), tax_category="export"),
        ],
    )
    assert all(total.tax_amount == 0 for total in result.totals)
    assert {total.tax_category for total in result.totals} == {
        "exempt",
        "intra_eu",
        "export",
    }
    assert all(total.exemption_reason for total in result.totals)
    assert str(result.tax_total) == "0"


async def test_reverse_charge_computes_tax_but_does_not_charge_it(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"), tax_category="reverse_charge")],
        transaction_kind="purchase",
    )
    assert str(result.lines[0].rate) == "27"
    assert str(result.lines[0].tax_amount) == "270"
    assert result.lines[0].reverse_charge is True
    assert result.lines[0].charged is False
    assert str(result.tax_total) == "0"


async def test_unknown_category_and_missing_validity_are_refused(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    from erp_core import errors

    with pytest.raises(errors.ValidationError) as unknown:
        await _calculate(tenant, [TaxLineInput(net_amount=Decimal("10"), tax_category="nope")])
    assert unknown.value.field_errors[0]["field"] == "lines[0].tax_category"

    admin = tenant["admin"]
    category = await admin.fetchval(
        "SELECT id FROM tax_hu.tax_category WHERE tenant_id = $1 AND code = 'standard'",
        tenant["tenant_id"],
    )
    await admin.execute(
        "UPDATE tax_hu.tax_rate SET valid_to = '2025-12-31' WHERE tenant_id = $1 AND category = $2",
        tenant["tenant_id"],
        category,
    )
    with pytest.raises(errors.ValidationError) as expired:
        await _calculate(
            tenant,
            [TaxLineInput(net_amount=Decimal("10"), tax_category="standard")],
            document_date=date(2026, 2, 1),
        )
    assert "no 'standard' tax rate" in str(expired.value)


async def test_rate_validity_chooses_the_rate_for_the_document_date(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    category = await admin.fetchval(
        "SELECT id FROM tax_hu.tax_category WHERE tenant_id = $1 AND code = 'standard'",
        tenant["tenant_id"],
    )
    await admin.execute(
        "UPDATE tax_hu.tax_rate SET valid_to = '2026-12-31'"
        " WHERE tenant_id = $1 AND code = 'HU-27'",
        tenant["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO tax_hu.tax_rate"
        " (tenant_id, name, code, category, rate, valid_from, valid_to, active, is_system)"
        " VALUES ($1, 'HU-RATE-90001', 'HU-27', $2, 30, '2027-01-01', NULL, true, false)",
        tenant["tenant_id"],
        category,
    )
    old = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"), tax_category="standard")],
        document_date=date(2026, 6, 1),
    )
    new = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"), tax_category="standard")],
        document_date=date(2027, 6, 1),
    )
    assert str(old.tax_total) == "270"
    assert str(new.tax_total) == "300"


async def test_line_override_can_be_disabled(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    await admin.execute(
        "INSERT INTO tax_hu.tax_settings (tenant_id, name, default_category, allow_line_override)"
        " VALUES ($1, 'TAX-HU-SETTINGS', 'standard', false)"
        " ON CONFLICT (tenant_id) DO UPDATE SET allow_line_override = false",
        tenant["tenant_id"],
    )
    from erp_core import errors

    with pytest.raises(errors.ValidationError) as caught:
        await _calculate(
            tenant,
            [
                TaxLineInput(
                    net_amount=Decimal("1000"),
                    tax_category="standard",
                    tax_rate=Decimal("5"),
                )
            ],
        )
    assert caught.value.field_errors[0]["field"] == "lines[0].tax_rate"


async def test_default_category_and_party_rules(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    default = await _calculate(tenant, [TaxLineInput(net_amount=Decimal("1000"))])
    assert default.lines[0].tax_category == "standard"

    intra_eu = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"))],
        party_country="DE",
        party_tax_number="DE123456789",
    )
    assert intra_eu.lines[0].tax_category == "intra_eu"

    export = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"))],
        party_country="US",
    )
    assert export.lines[0].tax_category == "export"

    exempt = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000"))],
        party_tax_status="Exempt",
    )
    assert exempt.lines[0].tax_category == "exempt"


async def test_provider_contract_and_account_mapping(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    provider = HungarianTaxProvider()
    ctx = _context(tenant["tenant_id"], tenant["admin"])
    result = await assert_provider_contract(
        provider,
        context=ctx,
        lines=[TaxLineInput(net_amount=Decimal("1000"), tax_category="standard")],
    )
    assert result.provider == "hu"

    admin = tenant["admin"]
    output = await admin.fetchval(
        "INSERT INTO accounting.account"
        " (tenant_id, name, account_code, account_name, root_type, account_type, is_group,"
        "  owner_id, created_by, modified_by)"
        " VALUES ($1, 'ACC-TAXHU-OUT', 'HU-OUT', 'HU Output VAT', 'Liability', 'tax', false,"
        "  $1, $1, $1)"
        " ON CONFLICT DO NOTHING RETURNING id",
        tenant["tenant_id"],
    )
    if output is None:
        output = await admin.fetchval(
            "SELECT id FROM accounting.account WHERE tenant_id = $1 AND account_code = 'HU-OUT'",
            tenant["tenant_id"],
        )
    await admin.execute(
        "INSERT INTO tax_hu.tax_settings (tenant_id, name, default_category, output_tax_account)"
        " VALUES ($1, 'TAX-HU-SETTINGS', 'standard', $2)"
        " ON CONFLICT (tenant_id) DO UPDATE SET output_tax_account = $2",
        tenant["tenant_id"],
        output,
    )
    accounts = await provider.resolve_accounts(admin, tenant_id=tenant["tenant_id"])
    assert accounts.output == UUID(str(output))
    assert accounts.input is None


async def test_zero_and_negative_lines_are_supported(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [
            TaxLineInput(net_amount=Decimal("0"), tax_category="standard"),
            TaxLineInput(net_amount=Decimal("-1000"), tax_category="standard"),
        ],
    )
    assert [str(item.tax_amount) for item in result.lines] == ["0", "-270"]
    assert str(result.tax_total) == "-270"
