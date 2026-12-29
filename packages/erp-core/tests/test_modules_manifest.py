"""Manifest loading and validation (module.yaml against schemas/module.schema.json)."""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.errors import ManifestError
from erp_core.modules.manifest import (
    ModuleManifest,
    find_repo_schema,
    load_manifest,
    validate_against_schema,
)


def repo_root() -> Path:
    """Repository root: first ancestor holding schemas/module.schema.json."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "schemas" / "module.schema.json").is_file():
            return parent
    raise AssertionError("schemas/module.schema.json not found above the test file")


def write_manifest(tmp_path: Path, name: str, body: str) -> Path:
    module_dir = tmp_path / name
    module_dir.mkdir()
    path = module_dir / "module.yaml"
    path.write_text(f"name: {name}\n{body}", encoding="utf-8")
    return path


def test_loads_crm_manifest_from_repo() -> None:
    manifest = load_manifest(repo_root() / "modules" / "crm" / "module.yaml")

    assert manifest.name == "crm"
    assert manifest.version == "0.3.0"
    assert manifest.depends == ()
    assert manifest.optional_depends == ()
    assert manifest.auto_install is False
    assert manifest.application is True


def test_loads_odoo_style_fields(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "sales_inventory",
        """title: Sales Inventory Bridge
version: 1.2.0
application: false
category: Technical
summary: Delivery notes from sales orders
description: README.md
icon: static/icon.svg
author: JustERP
website: https://justerp.example/apps/sales-inventory
license: Proprietary
python_package: erp_sales_inventory
frontend_package: "@justerp/module-sales-inventory"
depends: [sales >=1.0, inventory >=1.0]
optional_depends: [accounting >=1.0]
auto_install: true
demo: [demo/items.yaml]
provides:
  entities: [DeliveryNote]
  roles: [Stock User]
trust: first_party
""",
    )

    manifest = load_manifest(path, schema_path=repo_root() / "schemas" / "module.schema.json")

    assert manifest.title == "Sales Inventory Bridge"
    assert manifest.application is False
    assert manifest.category == "Technical"
    assert manifest.auto_install is True
    assert manifest.auto_install_triggers() == ("sales", "inventory")
    assert manifest.required_names == ("sales", "inventory")
    assert manifest.provides_entities == ("DeliveryNote",)
    assert manifest.provides_roles == ("Stock User",)
    assert manifest.trust == "first_party"
    assert [str(req) for req in manifest.requirements] == ["sales>=1.0", "inventory>=1.0"]


def test_auto_install_trigger_list(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path, "bridge", "version: 0.1.0\ndepends: [sales]\nauto_install: [sales, test]\n"
    )

    manifest = load_manifest(path)

    assert manifest.auto_install == ("sales", "test")
    assert manifest.auto_install_triggers() == ("sales", "test")


def test_i18n_languages_default_empty(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "plain", "version: 0.1.0\n")

    assert load_manifest(path).i18n_languages == ()


def test_i18n_languages_accept_supported_languages(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "crm", "version: 0.1.0\ni18n:\n  languages: [de, ja]\n")

    assert load_manifest(path).i18n_languages == ("de", "ja")


def test_i18n_languages_reject_unknown_and_pseudo(tmp_path: Path) -> None:
    for name, languages in (("bad", "[xx]"), ("pseudo", "[en-XA]")):
        path = write_manifest(tmp_path, name, f"version: 0.1.0\ni18n:\n  languages: {languages}\n")
        with pytest.raises(ManifestError, match=r"i18n\.languages"):
            load_manifest(path)


def test_crm_manifest_declares_proven_languages() -> None:
    manifest = load_manifest(repo_root() / "modules" / "crm" / "module.yaml")

    assert manifest.i18n_languages == ("de", "ja", "hu")


def test_missing_name_fails(tmp_path: Path) -> None:
    path = tmp_path / "module.yaml"
    path.write_text("version: 1.0.0\n", encoding="utf-8")

    with pytest.raises(ManifestError, match=r"name.*required"):
        load_manifest(path)


def test_invalid_version_fails(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "broken", "version: not-a-version\n")

    with pytest.raises(ManifestError, match="invalid version"):
        load_manifest(path)


def test_unparsable_depends_fails_fast(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "broken", "version: 1.0.0\ndepends: ['???']\n")

    with pytest.raises(ManifestError, match="unparsable depends"):
        load_manifest(path)


def test_schema_rejects_uppercase_name(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "Broken", "version: 1.0.0\n")

    with pytest.raises(ManifestError, match="schema validation"):
        load_manifest(path, schema_path=repo_root() / "schemas" / "module.schema.json")


def test_schema_rejects_string_auto_install(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "broken", "version: 1.0.0\nauto_install: sales\n")

    with pytest.raises(ManifestError, match="schema validation"):
        load_manifest(path, schema_path=repo_root() / "schemas" / "module.schema.json")


def test_structural_checks_apply_without_schema(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "broken", "version: 1.0.0\ntrust: side_party\n")

    with pytest.raises(ManifestError, match="'trust' must be"):
        load_manifest(path)


def test_missing_file_fails(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="Cannot read manifest"):
        load_manifest(tmp_path / "nope" / "module.yaml")


def test_invalid_yaml_fails(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "broken", "version: 1.0.0\ndepends: [unclosed\n")

    with pytest.raises(ManifestError, match="not valid YAML"):
        load_manifest(path)


def test_non_mapping_document_fails(tmp_path: Path) -> None:
    path = tmp_path / "module.yaml"
    path.write_text("- just\n- a\n- list\n", encoding="utf-8")

    with pytest.raises(ManifestError, match="must be a mapping"):
        load_manifest(path)


def test_explicit_missing_schema_fails(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, "plain", "version: 1.0.0\n")

    with pytest.raises(ManifestError, match="does not exist"):
        load_manifest(path, schema_path=tmp_path / "no-schema.json")


def test_find_repo_schema_returns_none_outside_checkout(tmp_path: Path) -> None:
    assert find_repo_schema(tmp_path / "module.yaml") is None


def test_find_repo_schema_finds_checkout_schema() -> None:
    found = find_repo_schema(repo_root() / "modules" / "crm" / "module.yaml")

    assert found == repo_root() / "schemas" / "module.schema.json"


def test_validate_against_schema_reports_all_violations() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name", "version"],
    }

    with pytest.raises(ManifestError, match="version"):
        validate_against_schema({"name": "x"}, schema)


def test_manifest_defaults() -> None:
    manifest = ModuleManifest(name="solo", version="1.0.0")

    assert manifest.depends == ()
    assert manifest.optional_depends == ()
    assert manifest.auto_install is False
    assert manifest.auto_install_triggers() == ()
    assert manifest.required_names == ()


def test_loads_feature_fields(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "sender",
        """version: 1.0.0
provides:
  entities: [OutboxMail]
  roles: [Mail User]
  features: [notifications.send, notifications.status]
uses:
  - feature: import.csv
    fallback: skip
    reason: Bulk contact import
  - feature: attachments.upload
    fallback: log
available_when:
  - config: SMTP_HOST
  - setting: mail_enabled
""",
    )

    manifest = load_manifest(path, schema_path=repo_root() / "schemas" / "module.schema.json")

    assert manifest.provides_features == ("notifications.send", "notifications.status")
    assert manifest.uses[0].feature == "import.csv"
    assert manifest.uses[0].fallback == "skip"
    assert manifest.uses[0].reason == "Bulk contact import"
    assert manifest.uses[1].fallback == "log"
    assert manifest.uses[1].reason is None
    assert manifest.available_when[0].kind == "config"
    assert manifest.available_when[0].name == "SMTP_HOST"
    assert manifest.available_when[1].kind == "setting"
    assert manifest.available_when[1].name == "mail_enabled"


def test_feature_defaults_empty(tmp_path: Path) -> None:
    manifest = load_manifest(write_manifest(tmp_path, "plain", "version: 1.0.0\n"))

    assert manifest.provides_features == ()
    assert manifest.uses == ()
    assert manifest.available_when == ()


@pytest.mark.parametrize("bad", ["Send", "NOTIFY.send", "notify.send!", ".send", "a..b", "9lives"])
def test_bad_feature_id_fails(tmp_path: Path, bad: str) -> None:
    path = write_manifest(tmp_path, "sender", f"version: 1.0.0\nprovides:\n  features: [{bad}]\n")

    with pytest.raises(ManifestError, match="not a valid feature id"):
        load_manifest(path)


def test_bad_uses_feature_id_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "user",
        "version: 1.0.0\nuses:\n  - feature: NOPE\n    fallback: skip\n",
    )

    with pytest.raises(ManifestError, match="not a valid feature id"):
        load_manifest(path)


def test_bad_uses_fallback_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "user",
        "version: 1.0.0\nuses:\n  - feature: notifications.send\n    fallback: retry\n",
    )

    with pytest.raises(ManifestError, match=r"fallback.*skip.*log.*error"):
        load_manifest(path)


def test_uses_missing_fallback_fails_schema(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "user",
        "version: 1.0.0\nuses:\n  - feature: notifications.send\n",
    )

    with pytest.raises(ManifestError, match="schema validation"):
        load_manifest(path, schema_path=repo_root() / "schemas" / "module.schema.json")


def test_uses_unknown_key_fails(tmp_path: Path) -> None:

    path = write_manifest(
        tmp_path,
        "user",
        "version: 1.0.0\nuses:\n  - feature: notifications.send\n"
        "    fallback: skip\n    retries: 3\n",
    )

    schema = repo_root() / "schemas" / "module.schema.json"
    with pytest.raises(ManifestError, match="schema validation"):
        load_manifest(path, schema_path=schema)


def test_duplicate_provided_feature_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "sender",
        "version: 1.0.0\nprovides:\n  features: [notifications.send, notifications.send]\n",
    )

    with pytest.raises(ManifestError, match=r"lists .* twice"):
        load_manifest(path)


def test_bad_available_when_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "sender",
        "version: 1.0.0\navailable_when:\n  - env: SMTP_HOST\n",
    )

    with pytest.raises(ManifestError, match="available_when"):
        load_manifest(path)


def test_system_dependencies_and_new_available_when_kinds(tmp_path: Path) -> None:
    """Debian packages plus python_import/system_library checks load."""
    path = write_manifest(
        tmp_path,
        "printing",
        "version: 1.0.0\nprovides:\n  features: [printing.render]\n"
        "available_when:\n  - python_import: weasyprint\n  - system_library: pango-1.0\n"
        "system_dependencies:\n  debian: [libpango-1.0-0, libpangoft2-1.0-0]\n",
    )
    manifest = load_manifest(path)
    assert manifest.system_dependencies == ("libpango-1.0-0", "libpangoft2-1.0-0")
    kinds = {check.kind: check.name for check in manifest.available_when}
    assert kinds == {"python_import": "weasyprint", "system_library": "pango-1.0"}


def test_bad_system_dependencies_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path,
        "printing",
        "version: 1.0.0\nsystem_dependencies:\n  debian: [NOT-A-PACKAGE!!]\n",
    )
    with pytest.raises(ManifestError, match="system_dependencies"):
        load_manifest(path)


def test_bad_new_available_when_kind_fails(tmp_path: Path) -> None:
    path = write_manifest(
        tmp_path, "sender", "version: 1.0.0\navailable_when:\n  - env: SMTP_HOST\n"
    )
    with pytest.raises(ManifestError, match="available_when"):
        load_manifest(path)


def test_system_dependencies_branches(tmp_path: Path) -> None:
    """Non-mapping, non-debian key and duplicates are rejected or deduped."""
    non_mapping = write_manifest(
        tmp_path, "badmap", "version: 1.0.0\nsystem_dependencies: [libpango-1.0-0]\n"
    )
    with pytest.raises(ManifestError, match="system_dependencies"):
        load_manifest(non_mapping)
    non_debian = write_manifest(
        tmp_path,
        "baddistro",
        "version: 1.0.0\nsystem_dependencies:\n  rpm: [pango]\n",
    )
    with pytest.raises(ManifestError, match="debian"):
        load_manifest(non_debian)
    dupes = write_manifest(
        tmp_path,
        "dupes",
        "version: 1.0.0\nsystem_dependencies:\n  debian: [libpango-1.0-0, libpango-1.0-0]\n",
    )
    assert load_manifest(dupes).system_dependencies == ("libpango-1.0-0",)


def test_settings_name_what_a_deployment_passes_on(tmp_path: Path) -> None:
    """Issue #605: `erp build` writes them into the Compose file of the module's distributions."""
    path = write_manifest(
        tmp_path,
        "sender",
        "version: 1.0.0\nsettings:\n  - name: SENDER_KEY\n    description: signs letters\n"
        "  - name: SENDER_LIMIT\n",
    )
    settings = load_manifest(path).settings
    assert [(setting.name, setting.description) for setting in settings] == [
        ("SENDER_KEY", "signs letters"),
        ("SENDER_LIMIT", None),
    ]


@pytest.mark.parametrize(
    ("settings", "says"),
    [
        ("SENDER_KEY", "must be a list"),
        ("[SENDER_KEY]", r"settings\[0\]"),
        ("[{description: signs letters}]", r"settings\[0\]"),
        ("[{name: SENDER_KEY, default: x}]", r"settings\[0\]"),
        ("[{name: sender-key}]", "in capitals"),
        ('[{name: "KEY: x"}]', "in capitals"),
        ("[{name: SENDER_KEY}, {name: SENDER_KEY}]", "twice"),
    ],
)
def test_bad_settings_fail(tmp_path: Path, settings: str, says: str) -> None:
    path = write_manifest(tmp_path, "sender", f"version: 1.0.0\nsettings: {settings}\n")
    with pytest.raises(ManifestError, match=says):
        load_manifest(path)


def test_legacy_core_dependency_warns_but_loads(tmp_path: Path) -> None:
    """Legacy ``depends: [core]`` loads with a DeprecationWarning (§9.11)."""
    import warnings

    path = write_manifest(tmp_path, "legacy", "version: 1.0.0\ndepends:\n  - core >=0.1\n")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        manifest = load_manifest(path)
    assert manifest.depends == ("core >=0.1",)
    assert any(issubclass(w.category, DeprecationWarning) for w in caught)


def test_navigation_roles_are_a_list_of_role_names(tmp_path: Path) -> None:
    entry = "navigation:\n  - label: Exports\n    path: /x\n    roles: {}\n"
    good = write_manifest(tmp_path, "good", "version: 1.0.0\n" + entry.format("[Tenant Admin]"))
    assert load_manifest(good).navigation[0].roles == ("Tenant Admin",)
    for name, roles in (("text", "Tenant Admin"), ("blank", "['']"), ("number", "[1]")):
        bad = write_manifest(tmp_path, name, "version: 1.0.0\n" + entry.format(roles))
        with pytest.raises(ManifestError, match="roles"):
            load_manifest(bad)


def test_no_module_takes_the_name_of_entities_made_in_the_app(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="no module can be called 'custom'"):
        load_manifest(write_manifest(tmp_path, "custom", "version: 1.0.0\n"))
