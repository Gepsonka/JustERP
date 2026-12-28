"""Hungary VAT provider behaviour and install seed (issue #63).

DB tests against the ticket stack: seeded 27/18/5/0 rates, exempt/reverse
charge/intra-EU/export categories, validity-dated rate changes, the
line-override policy, reverse charge not entering the total, and the
pack's own output/input account mapping.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from erp_core import errors
from erp_core.tax import TaxContext, TaxLineInput, assert_provider_contract
from erp_tax_hu import _guard_seeded_category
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
    assert categories == 9
    assert rates == 9


async def test_standard_reduced_and_zero_rates(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [
            TaxLineInput(net_amount=Decimal(1000), tax_category="standard"),
            TaxLineInput(net_amount=Decimal(1000), tax_category="reduced18"),
            TaxLineInput(net_amount=Decimal(1000), tax_category="reduced5"),
            TaxLineInput(net_amount=Decimal(1000), tax_category="zero"),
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
            TaxLineInput(net_amount=Decimal(1000), tax_category="exempt"),
            TaxLineInput(net_amount=Decimal(1000), tax_category="intra_eu"),
            TaxLineInput(net_amount=Decimal(1000), tax_category="export"),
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


async def _reasons(tenant: dict[str, Any], *codes: str, **overrides: Any) -> list[str | None]:
    lines = [TaxLineInput(net_amount=Decimal(1000), tax_category=code) for code in codes]
    return [line.exemption_reason for line in (await _calculate(tenant, lines, **overrides)).lines]


async def test_the_reason_is_written_in_the_language_of_the_document(
    tax_hu_tenant: dict[str, Any],
) -> None:
    codes = ("exempt", "exempt_activity", "reverse_charge", "intra_eu", "export", "standard")
    assert await _reasons(tax_hu_tenant, *codes, language="hu") == [
        "Alanyi adómentes (AAM)",
        "Tárgyi adómentes (TAM)",
        "Fordított adózás",
        "Közösségen belüli értékesítés",
        "Export",
        None,
    ]
    english = [
        "Small business VAT exemption (AAM)",
        "VAT-exempt activity (TAM)",
        "Reverse charge",
        "Intra-EU supply",
        "Export",
        None,
    ]
    for language in ("en", "en-GB", "de"):  # no German catalog: English, never the key
        assert await _reasons(tax_hu_tenant, *codes, language=language) == english


async def test_the_text_of_the_tenant_wins_in_every_language(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    await tenant["admin"].execute(
        "UPDATE tax_hu.tax_category SET exemption_reason = 'Our text'"
        " WHERE tenant_id = $1 AND code = 'exempt'",
        tenant["tenant_id"],
    )
    assert await _reasons(tenant, "exempt", language="hu") == ["Our text"]
    assert await _reasons(tenant, "exempt", language="en") == ["Our text"]
    # A category of their own says only what they wrote, whatever its code.
    await tenant["admin"].execute(
        "UPDATE tax_hu.tax_category SET exemption_reason = NULL, is_system = false"
        " WHERE tenant_id = $1 AND code = 'exempt'",
        tenant["tenant_id"],
    )
    assert await _reasons(tenant, "exempt", language="hu") == [None]


async def test_a_seeded_category_keeps_its_code_and_treatment(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    row = await tenant["admin"].fetchrow(
        "SELECT id FROM tax_hu.tax_category WHERE tenant_id = $1 AND code = 'exempt'",
        tenant["tenant_id"],
    )
    ctx = SimpleNamespace(
        tenant_id=tenant["tenant_id"],
        document_id=row["id"],
        engine=SimpleNamespace(tx=SimpleNamespace(connection=tenant["admin"])),
    )
    same = {"code": "exempt", "treatment": "exempt", "exemption_reason": "Our text"}
    await _guard_seeded_category(same, ctx)
    for field, value in (("code", "aam"), ("code", ""), ("treatment", "vat"), ("treatment", None)):
        with pytest.raises(errors.ValidationError) as refused:
            await _guard_seeded_category({**same, field: value}, ctx)
        [entry] = refused.value.field_errors
        assert (entry["field"], entry["code"]) == (field, "tax_hu.error.seeded_category")
    await tenant["admin"].execute(
        "UPDATE tax_hu.tax_category SET is_system = false WHERE id = $1", row["id"]
    )
    await _guard_seeded_category({**same, "code": "aam"}, ctx)


async def test_reverse_charge_computes_tax_but_does_not_charge_it(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    result = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000), tax_category="reverse_charge")],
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
        await _calculate(tenant, [TaxLineInput(net_amount=Decimal(10), tax_category="nope")])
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
            [TaxLineInput(net_amount=Decimal(10), tax_category="standard")],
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
        [TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
        document_date=date(2026, 6, 1),
    )
    new = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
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
                    net_amount=Decimal(1000),
                    tax_category="standard",
                    tax_rate=Decimal(5),
                )
            ],
        )
    assert caught.value.field_errors[0]["field"] == "lines[0].tax_rate"


async def test_default_category_and_party_rules(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    default = await _calculate(tenant, [TaxLineInput(net_amount=Decimal(1000))])
    assert default.lines[0].tax_category == "standard"

    intra_eu = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000))],
        party_country="DE",
        party_tax_number="DE123456789",
    )
    assert intra_eu.lines[0].tax_category == "intra_eu"

    export = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000))],
        party_country="US",
    )
    assert export.lines[0].tax_category == "export"

    exempt = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000))],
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
        lines=[TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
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
            TaxLineInput(net_amount=Decimal(0), tax_category="standard"),
            TaxLineInput(net_amount=Decimal(-1000), tax_category="standard"),
        ],
    )
    assert [str(item.tax_amount) for item in result.lines] == ["0", "-270"]
    assert str(result.tax_total) == "-270"


async def test_fractional_rate_and_override_keep_full_precision(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    category = await admin.fetchval(
        "INSERT INTO tax_hu.tax_category (tenant_id, name, code, treatment)"
        " VALUES ($1, 'TAXCAT-FRACTION', 'fraction', 'vat') RETURNING id",
        tenant["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO tax_hu.tax_rate"
        " (tenant_id, name, code, category, rate, valid_from, valid_to, active, is_system)"
        " VALUES ($1, 'TAXRATE-FRACTION', 'HU-FRACTION', $2, 27.123456,"
        " '2026-01-01', NULL, true, false)",
        tenant["tenant_id"],
        category,
    )
    result = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal("1000.00"), tax_category="fraction")],
        places=2,
        currency="HUF",
    )
    assert str(result.lines[0].rate) == "27.123456"
    assert str(result.tax_total) == "271.23"

    override = await _calculate(
        tenant,
        [
            TaxLineInput(
                net_amount=Decimal("1000.00"),
                tax_category="standard",
                tax_rate=Decimal("7.545"),
            )
        ],
        places=2,
        currency="EUR",
    )
    assert str(override.lines[0].rate) == "7.545"
    assert str(override.tax_total) == "75.45"


async def test_rate_validity_edges_are_inclusive(tax_hu_tenant: dict[str, Any]) -> None:
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    category = await admin.fetchval(
        "INSERT INTO tax_hu.tax_category (tenant_id, name, code, treatment)"
        " VALUES ($1, 'TAXCAT-EDGE', 'edge', 'vat') RETURNING id",
        tenant["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO tax_hu.tax_rate"
        " (tenant_id, name, code, category, rate, valid_from, valid_to, active, is_system)"
        " VALUES ($1, 'TAXRATE-EDGE', 'HU-EDGE', $2, 10,"
        " '2026-01-01', '2026-01-31', true, false)",
        tenant["tenant_id"],
        category,
    )
    for day, expected in (
        ("2025-12-31", None),
        ("2026-01-01", "10.00"),
        ("2026-01-31", "10.00"),
        ("2026-02-01", None),
    ):
        line = TaxLineInput(net_amount=Decimal("100.00"), tax_category="edge")
        if expected is None:
            from erp_core import errors

            with pytest.raises(errors.ValidationError):
                await _calculate(tenant, [line], document_date=date.fromisoformat(day), places=2)
        else:
            result = await _calculate(
                tenant, [line], document_date=date.fromisoformat(day), places=2
            )
            assert str(result.tax_total) == expected


async def test_eu_purchase_defaults_to_reverse_charge_and_greek_buyer_is_intra_eu(
    tax_hu_tenant: dict[str, Any],
) -> None:
    tenant = tax_hu_tenant
    sale = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000), tax_category=None)],
        party_country="GR",
        party_tax_number="EL123456789",
        places=0,
    )
    assert sale.lines[0].tax_category == "intra_eu"
    assert sale.lines[0].tax_amount == 0

    purchase = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000), tax_category=None)],
        transaction_kind="purchase",
        party_country="DE",
        party_tax_number="DE123456789",
        places=0,
    )
    assert purchase.lines[0].tax_category == "reverse_charge"
    assert str(purchase.lines[0].tax_amount) == "270"
    assert purchase.lines[0].charged is False


async def test_two_tenants_get_their_own_provider_rates_settings_and_accounts(
    tax_hu_tenant: dict[str, Any],
) -> None:
    from erp_core.tax import configured_provider_code
    from tax_hu_helpers import cleanup_tenant, make_tenant

    tenant = tax_hu_tenant
    admin = tenant["admin"]
    other = await make_tenant(admin, "other")
    await tax_hu_module.on_install(
        type("Ctx", (), {"tenant_id": other["tenant_id"], "connection": admin})()  # type: ignore[arg-type]
    )
    try:
        await admin.execute(
            "INSERT INTO core.tax_settings (tenant_id, name, provider)"
            " VALUES ($1, 'TAXSET-A', 'hu'), ($2, 'TAXSET-B', 'simple')",
            tenant["tenant_id"],
            other["tenant_id"],
        )
        assert await configured_provider_code(admin, tenant_id=tenant["tenant_id"]) == "hu"
        assert await configured_provider_code(admin, tenant_id=other["tenant_id"]) == "simple"

        await admin.execute(
            "INSERT INTO tax_hu.tax_settings (tenant_id, name, default_category)"
            " VALUES ($1, 'TAX-HU-A', 'standard'), ($2, 'TAX-HU-B', 'reduced18')",
            tenant["tenant_id"],
            other["tenant_id"],
        )
        own = await _calculate(
            tenant, [TaxLineInput(net_amount=Decimal(1000), tax_category=None)], places=0
        )
        theirs = await _calculate(
            {**other, "admin": admin},
            [TaxLineInput(net_amount=Decimal(1000), tax_category=None)],
            places=0,
        )
        assert own.lines[0].tax_category == "standard"
        assert theirs.lines[0].tax_category == "reduced18"
        assert str(own.tax_total) == "270"
        assert str(theirs.tax_total) == "180"

        # Inactive and soft-deleted rows are invisible to their own tenant.
        await admin.execute(
            "UPDATE tax_hu.tax_rate SET active = false WHERE tenant_id = $1 AND code = 'HU-27'",
            tenant["tenant_id"],
        )
        from erp_core import errors

        with pytest.raises(errors.ValidationError):
            await _calculate(
                tenant,
                [TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
                places=0,
            )
        await admin.execute(
            "UPDATE tax_hu.tax_rate SET active = true, deleted_at = now()"
            " WHERE tenant_id = $1 AND code = 'HU-27'",
            tenant["tenant_id"],
        )
        with pytest.raises(errors.ValidationError):
            await _calculate(
                tenant,
                [TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
                places=0,
            )

        def account(tenant_id: Any, code: str, root: str, kind: str) -> Any:
            return admin.fetchval(
                "INSERT INTO accounting.account"
                " (tenant_id, name, account_code, account_name, root_type, account_type,"
                "  is_group, owner_id, created_by, modified_by)"
                " VALUES ($1, $2, $2, $2, $3, $4, false, $1, $1, $1) RETURNING id",
                tenant_id,
                code,
                root,
                kind,
            )

        own_output = await account(tenant["tenant_id"], "AA-OWN", "Liability", "tax")
        other_output = await account(other["tenant_id"], "AA-OTHER", "Liability", "tax")
        await admin.execute(
            "UPDATE tax_hu.tax_settings SET output_tax_account = $1 WHERE tenant_id = $2",
            own_output,
            tenant["tenant_id"],
        )
        await admin.execute(
            "UPDATE tax_hu.tax_settings SET output_tax_account = $1 WHERE tenant_id = $2",
            other_output,
            other["tenant_id"],
        )
        own_accounts = await HungarianTaxProvider().resolve_accounts(
            admin, tenant_id=tenant["tenant_id"]
        )
        other_accounts = await HungarianTaxProvider().resolve_accounts(
            admin, tenant_id=other["tenant_id"]
        )
        assert own_accounts.output == UUID(str(own_output))
        assert other_accounts.output == UUID(str(other_output))
    finally:
        await cleanup_tenant(admin, other["tenant_id"], other["user_id"])


async def test_latest_valid_from_wins_for_overlapping_rows_written_directly(
    tax_hu_tenant: dict[str, Any],
) -> None:
    """The provider tie-break is deterministic even for legacy overlapping data."""
    tenant = tax_hu_tenant
    admin = tenant["admin"]
    category = await admin.fetchval(
        "SELECT id FROM tax_hu.tax_category WHERE tenant_id = $1 AND code = 'standard'",
        tenant["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO tax_hu.tax_rate"
        " (tenant_id, name, code, category, rate, valid_from, valid_to, active, is_system)"
        " VALUES ($1, 'TAXRATE-49-LATER', 'HU-27-LATER', $2, 30,"
        " '2026-03-01', NULL, true, false)",
        tenant["tenant_id"],
        category,
    )
    result = await _calculate(
        tenant,
        [TaxLineInput(net_amount=Decimal(1000), tax_category="standard")],
        document_date=date(2026, 6, 1),
        places=0,
    )
    assert str(result.lines[0].rate) == "30"
    assert str(result.tax_total) == "300"


async def test_exempt_category_refuses_a_nonzero_override(
    tax_hu_tenant: dict[str, Any],
) -> None:
    from erp_core import errors

    with pytest.raises(errors.ValidationError) as caught:
        await _calculate(
            tax_hu_tenant,
            [
                TaxLineInput(
                    net_amount=Decimal(1000),
                    tax_category="exempt",
                    tax_rate=Decimal(5),
                )
            ],
            places=0,
        )
    assert caught.value.field_errors[0]["field"] == "lines[0].tax_rate"
