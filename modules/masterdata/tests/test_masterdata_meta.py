"""Master data metadata loader tests (issue #45, ARCHITECTURE.md §7.3, §7.4).

Pure tests: no database needed. They pin the entity shapes, the view
stable element ids, and the module manifest the YAML sync consumes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "modules" / "masterdata" / "module.yaml"


def _ids(nodes: list[Any]) -> list[str]:
    """Stable ids in document order (both children shapes from §7.4/§10.2)."""
    found: list[str] = []
    for node in nodes:
        assert isinstance(node, dict)
        direct = node.get("id")
        if isinstance(direct, str):
            found.append(direct)
        for value in node.values():
            if isinstance(value, dict):
                nested_id = value.get("id")
                if isinstance(nested_id, str):
                    found.append(nested_id)
                nested = value.get("children")
                if isinstance(nested, list):
                    found.extend(_ids(nested))
        children = node.get("children")
        if isinstance(children, list):
            found.extend(_ids(children))
    return found


def test_masterdata_manifest() -> None:
    manifest = load_manifest(MANIFEST)
    assert manifest.name == "masterdata"
    assert manifest.python_package == "erp_masterdata"
    assert manifest.requirements == ()  # the kernel is always there, never a dependency
    assert manifest.application is False
    assert manifest.provides_entities == (
        "Currency",
        "CurrencyRate",
        "Uom",
        "UomConversion",
        "Country",
    )
    assert len(manifest.navigation) == 5
    assert {entry.section for entry in manifest.navigation} == {"Master data"}
    assert all(entry.entity for entry in manifest.navigation)


def test_masterdata_entity_shapes() -> None:
    metadata = load_module_metadata("masterdata", REPO_ROOT)
    assert [entity.key for entity in metadata.entities] == [
        "masterdata.Country",
        "masterdata.Currency",
        "masterdata.CurrencyRate",
        "masterdata.Uom",
        "masterdata.UomConversion",
    ]
    tables = {entity.key: entity.table_name for entity in metadata.entities}
    assert tables == {
        "masterdata.Currency": "masterdata.currency",
        "masterdata.CurrencyRate": "masterdata.currency_rate",
        "masterdata.Uom": "masterdata.uom",
        "masterdata.UomConversion": "masterdata.uom_conversion",
        "masterdata.Country": "masterdata.country",
    }
    by_name = {(item.entity_key, item.fieldname): item for item in metadata.fields}
    currency = {name for (key, name) in by_name if key == "masterdata.Currency"}
    assert currency == {
        "code",
        "currency_name",
        "symbol",
        "decimal_places",
        "rounding",
        "active",
    }
    assert by_name[("masterdata.Currency", "code")].required is True
    assert by_name[("masterdata.Currency", "code")].unique_field is True
    assert by_name[("masterdata.Currency", "code")].in_list_view is True
    assert by_name[("masterdata.Currency", "decimal_places")].required is True
    rate = {name for (key, name) in by_name if key == "masterdata.CurrencyRate"}
    assert rate == {"from_currency", "to_currency", "rate_date", "rate", "source"}
    assert by_name[("masterdata.CurrencyRate", "from_currency")].fieldtype == "link"
    assert by_name[("masterdata.CurrencyRate", "rate")].fieldtype == "decimal"
    assert by_name[("masterdata.CurrencyRate", "rate_date")].fieldtype == "date"
    uom = {name for (key, name) in by_name if key == "masterdata.Uom"}
    assert uom == {"uom_name", "symbol", "category", "active"}
    assert by_name[("masterdata.Uom", "symbol")].unique_field is True
    conversion = {name for (key, name) in by_name if key == "masterdata.UomConversion"}
    assert conversion == {"from_uom", "to_uom", "factor"}
    assert by_name[("masterdata.UomConversion", "factor")].fieldtype == "decimal"
    country = {name for (key, name) in by_name if key == "masterdata.Country"}
    assert country == {
        "alpha2",
        "alpha3",
        "country_name",
        "numeric_code",
        "calling_code",
        "currency",
        "active",
    }
    assert by_name[("masterdata.Country", "alpha2")].unique_field is True
    assert by_name[("masterdata.Country", "currency")].fieldtype == "link"


def test_masterdata_view_stable_ids() -> None:
    import json

    metadata = load_module_metadata("masterdata", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "masterdata.Currency.form",
        "masterdata.Currency.list",
        "masterdata.CurrencyRate.form",
        "masterdata.CurrencyRate.list",
        "masterdata.Uom.form",
        "masterdata.Uom.list",
        "masterdata.UomConversion.form",
        "masterdata.UomConversion.list",
        "masterdata.Country.form",
        "masterdata.Country.list",
    }
    expected: dict[str, list[str]] = {
        "masterdata.Currency.form": [
            "tab_details",
            "sec_main",
            "f_code",
            "f_currency_name",
            "f_symbol",
            "f_decimal_places",
            "f_rounding",
            "f_active",
        ],
        "masterdata.Currency.list": [
            "tbl_currencies",
            "c_code",
            "c_currency_name",
            "c_symbol",
            "c_decimal_places",
            "c_rounding",
            "c_active",
        ],
        "masterdata.CurrencyRate.form": [
            "tab_details",
            "sec_main",
            "f_from_currency",
            "f_to_currency",
            "f_rate_date",
            "f_rate",
            "f_source",
        ],
        "masterdata.CurrencyRate.list": [
            "tbl_currency_rates",
            "c_from_currency",
            "c_to_currency",
            "c_rate_date",
            "c_rate",
            "c_source",
        ],
        "masterdata.Uom.form": [
            "tab_details",
            "sec_main",
            "f_uom_name",
            "f_symbol",
            "f_category",
            "f_active",
        ],
        "masterdata.Uom.list": [
            "tbl_uoms",
            "c_uom_name",
            "c_symbol",
            "c_category",
            "c_active",
        ],
        "masterdata.UomConversion.form": [
            "tab_details",
            "sec_main",
            "f_from_uom",
            "f_to_uom",
            "f_factor",
        ],
        "masterdata.UomConversion.list": [
            "tbl_uom_conversions",
            "c_from_uom",
            "c_to_uom",
            "c_factor",
        ],
        "masterdata.Country.form": [
            "tab_details",
            "sec_main",
            "f_alpha2",
            "f_alpha3",
            "f_country_name",
            "f_numeric_code",
            "f_calling_code",
            "f_currency",
            "f_active",
        ],
        "masterdata.Country.list": [
            "tbl_countries",
            "c_alpha2",
            "c_alpha3",
            "c_country_name",
            "c_calling_code",
            "c_currency",
            "c_active",
        ],
    }
    for view in metadata.views:
        ids = _ids(json.loads(view.layout))
        assert ids, f"view {view.key} carries no stable ids"
        assert len(ids) == len(set(ids)), f"view {view.key} repeats an id"
        assert ids == expected[view.key], f"view {view.key} ids drifted"


def test_masterdata_navigation_targets_declared_entities() -> None:
    metadata = load_module_metadata("masterdata", REPO_ROOT)
    manifest = load_manifest(MANIFEST)
    declared = {entity.key for entity in metadata.entities}
    for entry in manifest.navigation:
        assert entry.entity in declared
