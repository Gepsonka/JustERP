"""Hungary tax pack metadata contract (issue #63). Pure tests, no database."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_manifest_is_optional_and_registers_a_provider() -> None:
    manifest = load_manifest(REPO_ROOT / "modules" / "tax_hu" / "module.yaml")
    assert manifest.name == "tax_hu"
    assert manifest.python_package == "erp_tax_hu"
    assert manifest.depends == ()
    assert "tax.provider.hu" in manifest.provides_features
    assert {use.feature for use in manifest.uses} == {"tax.engine", "accounting.posting"}
    assert {
        "TaxCategory",
        "TaxRate",
        "TaxSettings",
    } <= set(manifest.provides_entities)
    navigation = {entry.entity for entry in manifest.navigation if entry.entity}
    assert navigation == {"tax_hu.TaxCategory", "tax_hu.TaxRate", "tax_hu.TaxSettings"}


def test_entities_and_views_are_stable() -> None:
    metadata = load_module_metadata("tax_hu", REPO_ROOT)
    assert sorted(entity.key for entity in metadata.entities) == [
        "tax_hu.TaxCategory",
        "tax_hu.TaxRate",
        "tax_hu.TaxSettings",
    ]
    settings = next(item for item in metadata.entities if item.key == "tax_hu.TaxSettings")
    definition = json.loads(settings.definition)
    assert definition.get("singleton") is True
    fields = {field["name"]: field for field in definition["fields"]}
    assert fields["output_tax_account"]["target"] == "accounting.Account"
    assert fields["default_category"]["default"] == "standard"
    views = {view.key for view in metadata.views}
    assert {
        "tax_hu.TaxCategory.form",
        "tax_hu.TaxCategory.list",
        "tax_hu.TaxRate.form",
        "tax_hu.TaxRate.list",
        "tax_hu.TaxSettings.form",
    } == views


def test_seed_categories_and_rates_cover_the_statutory_values() -> None:
    from erp_tax_hu import CATEGORIES, RATES

    categories = dict(CATEGORIES)
    assert categories == {
        "standard": "vat",
        "reduced18": "vat",
        "reduced5": "vat",
        "zero": "vat",
        "exempt": "exempt",
        "exempt_activity": "exempt",
        "reverse_charge": "reverse_charge",
        "intra_eu": "intra_eu",
        "export": "export",
    }
    rates = {code: (category, percentage) for code, category, percentage in RATES}
    assert rates["HU-27"] == ("standard", "27")
    assert rates["HU-18"] == ("reduced18", "18")
    assert rates["HU-5"] == ("reduced5", "5")
    assert rates["HU-0"] == ("zero", "0")
    assert rates["HU-EXEMPT"] == ("exempt", "0")
    assert rates["HU-EXEMPT-ACTIVITY"] == ("exempt_activity", "0")
    assert {category for category, _percentage in rates.values()} == set(categories)


@pytest.mark.parametrize("language", ["en", "hu"])
def test_every_category_without_vat_says_why(language: str) -> None:
    """The codes are those of the tax authority: AAM is the seller, TAM what is sold."""
    from erp_tax_hu import CATEGORIES

    texts = json.loads(
        (REPO_ROOT / f"modules/tax_hu/src/erp_tax_hu/i18n/{language}.json").read_text()
    )
    reasons = {
        key.removeprefix("tax_hu.reason."): text
        for key, text in texts.items()
        if key.startswith("tax_hu.reason.")
    }
    assert set(reasons) == {code for code, treatment in CATEGORIES if treatment != "vat"}
    assert reasons["exempt"].endswith("(AAM)")
    assert reasons["exempt_activity"].endswith("(TAM)")
    if language == "hu":
        assert reasons["exempt"].startswith("Alanyi adómentes")
        assert reasons["exempt_activity"].startswith("Tárgyi adómentes")
