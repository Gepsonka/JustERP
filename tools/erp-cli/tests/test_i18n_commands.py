"""Unit tests for `erp i18n` (issue 254): pseudo generation freshness, the
hardcoded-string scanner, and catalog namespace/key helpers. Pure (no
database, no repo checkout needed except the real catalogs for the
freshness test).
"""

from __future__ import annotations

import json
from pathlib import Path

from erp_cli.i18n import (
    catalog_namespaces,
    check_catalogs,
    check_hardcoded,
    hardcoded_strings,
    pseudo_catalog,
)

REPO = Path(__file__).resolve().parents[3]
REPO_CATALOGS = REPO / "packages/erp-core/src/erp_core/i18n/catalogs"


def test_pseudo_catalogs_are_fresh() -> None:
    """Committed pseudo-locales match what `erp i18n pseudo --write` makes."""
    english = {
        key: value
        for key, value in json.loads(
            (REPO / "packages/erp-core/src/erp_core/i18n/catalogs/en.json").read_text(
                encoding="utf-8"
            )
        ).items()
        if key != "_meta"
    }
    for pseudo in ("en-XA", "ar-XB"):
        committed = json.loads(
            (REPO / f"packages/erp-core/src/erp_core/i18n/catalogs/{pseudo}.json").read_text(
                encoding="utf-8"
            )
        )
        assert committed == pseudo_catalog(pseudo, english)


def test_hardcoded_scanner_flags_rendered_text(tmp_path: Path) -> None:
    component = tmp_path / "Widget.tsx"
    component.write_text(
        "export function W(): JSX.Element {\n  return <p>Hello there</p>;\n}\n",
        encoding="utf-8",
    )
    findings = hardcoded_strings(component)
    assert any("jsx text" in finding for finding in findings)


def test_hardcoded_scanner_skips_code_and_symbols(tmp_path: Path) -> None:
    component = tmp_path / "Widget.tsx"
    component.write_text(
        "const t = (s: string): string => s;\n"
        "type Submit = (values: string) => Promise<void>;\n"
        "const load = async () => await fetchRows<Row>();\n"
        "export function W(): JSX.Element {\n"
        "  return (\n"
        '    <button type="button" aria-label={t("shell.nav.search")}>\n'
        "      <kbd>⌘K</kbd>\n"
        "    </button>\n"
        "  );\n"
        "}\n",
        encoding="utf-8",
    )
    assert hardcoded_strings(component) == []


def test_hardcoded_scanner_flags_toasts(tmp_path: Path) -> None:
    module = tmp_path / "actions.ts"
    module.write_text('toast("Saved");\n', encoding="utf-8")
    assert hardcoded_strings(module) != []


def test_catalog_namespaces_cover_kernel_and_crm() -> None:
    namespaces = catalog_namespaces(REPO)
    assert "kernel" in namespaces
    assert "crm" in namespaces


def test_check_catalogs_is_green_on_the_repo() -> None:
    assert check_catalogs(REPO) == []


DUMMY = "dummy"


def _scratch_module(root: Path, *, languages: list[str], keys: list[str]) -> None:
    import shutil

    # The real kernel catalogs: the scratch root exercises only the new
    # module namespace, with the kernel side already green.
    kernel_dir = root / "packages/erp-core/src/erp_core/i18n/catalogs"
    kernel_dir.mkdir(parents=True)
    for catalog in REPO_CATALOGS.glob("*.json"):
        shutil.copy(catalog, kernel_dir / catalog.name)
    module = root / "modules" / DUMMY
    i18n_dir = module / "src" / f"erp_{DUMMY}" / "i18n"
    i18n_dir.mkdir(parents=True)
    english = {key: f"Source {key}" for key in keys}
    (i18n_dir / "en.json").write_text(json.dumps(english), encoding="utf-8")
    for language in languages:
        translated = dict(english)
        if language != "ja":
            # Incomplete on purpose for every language but Japanese.
            translated.pop(keys[-1])
        (i18n_dir / f"{language}.json").write_text(json.dumps(translated), encoding="utf-8")
    (module / "module.yaml").write_text(
        f"name: {DUMMY}\nversion: 0.1.0\ni18n:\n  languages: [{', '.join(languages)}]\n",
        encoding="utf-8",
    )


def test_new_module_language_is_a_drop_in(tmp_path: Path) -> None:
    """A new module language ships as files plus a manifest entry (issue 254).

    No code change: a scratch module with ``i18n/<lang>.json`` catalogs
    and ``i18n.languages`` in its manifest passes ``check`` once its
    translations are complete, and fails before that with only the
    missing-key complaint.
    """
    keys = [f"{DUMMY}.area.title", f"{DUMMY}.area.action"]
    _scratch_module(tmp_path, languages=["de", "ja"], keys=keys)
    problems = check_catalogs(tmp_path)
    assert problems == [f"{DUMMY}: de.json is missing key '{DUMMY}.area.action'"]
    # The typo'd-key guard keeps working on scratch roots too.
    assert check_hardcoded(tmp_path) == []


def _scratch_complete_module(root: Path) -> Path:
    """A complete module catalog pair plus one metadata label."""
    import shutil

    kernel_dir = root / "packages/erp-core/src/erp_core/i18n/catalogs"
    kernel_dir.mkdir(parents=True)
    for catalog in REPO_CATALOGS.glob("*.json"):
        shutil.copy(catalog, kernel_dir / catalog.name)
    module = root / "modules" / DUMMY
    i18n_dir = module / "src" / f"erp_{DUMMY}" / "i18n"
    i18n_dir.mkdir(parents=True)
    english = {
        "dummy.area.title": "Hello {name}",
        "dummy.area.count": "{count, plural, one {# item} other {# items}}",
        "dummy.Thing.label": "Thing",
        "dummy.Thing.fields.title.label": "Title",
    }
    hungarian = {
        "dummy.area.title": "Szia {name}",
        "dummy.area.count": "{count, plural, one {# elem} other {# elem}}",
        "dummy.Thing.label": "Dolog",
        "dummy.Thing.fields.title.label": "Cím",
    }
    (i18n_dir / "en.json").write_text(json.dumps(english), encoding="utf-8")
    (i18n_dir / "hu.json").write_text(json.dumps(hungarian), encoding="utf-8")
    (module / "module.yaml").write_text(
        f"name: {DUMMY}\nversion: 0.1.0\ni18n:\n  languages: [hu]\n", encoding="utf-8"
    )
    entity = module / "metadata" / "entities"
    entity.mkdir(parents=True)
    (entity / "thing.yaml").write_text(
        "entity: Thing\nmodule: dummy\ntable: dummy.thing\nlabel: Thing\nfields:\n"
        "  - name: title\n    type: data\n    label: Title\n",
        encoding="utf-8",
    )
    return i18n_dir


def _mutate(path: Path, key: str, value: str) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    document[key] = value
    path.write_text(json.dumps(document), encoding="utf-8")


def test_check_rejects_bad_icu_placeholders_and_values(tmp_path: Path) -> None:
    i18n_dir = _scratch_complete_module(tmp_path)
    hu = i18n_dir / "hu.json"
    expected = {
        "lost": "different ICU placeholders",
        "extra": "different ICU placeholders",
        "syntax": "is not valid ICU",
        "plural": "plural requires an 'other' option",
        "category": "invalid plural category",
        "empty": "is empty",
        "html": "contains HTML",
    }
    mutations = {
        "lost": ("dummy.area.title", "Szia"),
        "extra": ("dummy.area.title", "Szia {name} {other}"),
        "syntax": ("dummy.area.title", "Szia {name"),
        "plural": ("dummy.area.count", "{count, plural, one {# elem}}"),
        "category": ("dummy.area.count", "{count, plural, uno {#} other {#}}"),
        "empty": ("dummy.area.title", ""),
        "html": ("dummy.area.title", "<b>Szia</b> {name}"),
    }
    for name, (key, value) in mutations.items():
        original = json.loads(hu.read_text(encoding="utf-8"))
        _mutate(hu, key, value)
        problems = check_catalogs(tmp_path)
        assert any(expected[name] in problem for problem in problems), (name, problems)
        hu.write_text(json.dumps(original), encoding="utf-8")


def test_check_rejects_stale_and_missing_keys(tmp_path: Path) -> None:
    i18n_dir = _scratch_complete_module(tmp_path)
    hu = i18n_dir / "hu.json"
    document = json.loads(hu.read_text(encoding="utf-8"))
    document["dummy.stale.key"] = "Elavult"
    hu.write_text(json.dumps(document), encoding="utf-8")
    assert any("has stale key 'dummy.stale.key'" in item for item in check_catalogs(tmp_path))
    document.pop("dummy.stale.key")
    document.pop("dummy.area.title")
    hu.write_text(json.dumps(document), encoding="utf-8")
    assert any("is missing key 'dummy.area.title'" in item for item in check_catalogs(tmp_path))


def _write_approval(module: Path) -> None:
    workflows = module / "metadata" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "thing.yaml").write_text(
        "workflow: ThingApproval\nentity: dummy.Thing\nstates:\n"
        "  - { name: Open, docstatus: 0, edit_roles: [Clerk] }\n"
        "  - { name: Closed, docstatus: 1, notify_roles: [Auditor] }\n"
        "transitions:\n"
        "  - { from: Open, name: Close, to: Closed, roles: [Boss] }\n",
        encoding="utf-8",
    )


def test_check_wants_a_text_for_every_role_a_module_names(tmp_path: Path) -> None:
    _scratch_complete_module(tmp_path)
    module = tmp_path / "modules" / DUMMY
    _write_approval(module)
    (module / "metadata" / "permissions.yaml").write_text(
        "permissions:\n"
        "  - { entity: dummy.Thing, role: Porter, read: true }\n"
        "  - { entity: dummy.Thing, role: Tenant Admin, read: true }\n",
        encoding="utf-8",
    )
    problems = [item for item in check_catalogs(tmp_path) if "role " in item]
    assert problems == [
        f"dummy: role {role!r} needs 'dummy.roles.{role}' in en.json"
        for role in ("Auditor", "Boss", "Clerk", "Porter")
    ]


def test_metadata_label_keys_collects_entity_field_option_and_view(tmp_path: Path) -> None:
    from erp_cli.i18n import metadata_label_keys
    from erp_core.definitions.loader import module_folders

    module = tmp_path / "modules" / DUMMY
    entities = module / "metadata" / "entities"
    views = module / "metadata" / "views"
    entities.mkdir(parents=True)
    views.mkdir(parents=True)
    (entities / "thing.yaml").write_text(
        "entity: Thing\nmodule: dummy\ntable: dummy.thing\nlabel: Thing\nfields:\n"
        "  - name: status\n    type: select\n    label: Status\n"
        "    options: { choices: [Active, Archived], help: Who may use it }\n",
        encoding="utf-8",
    )
    (views / "thing.form.yaml").write_text(
        "view: Thing.form\nentity: dummy.Thing\ntype: form\nlayout:\n"
        "  - tab: { id: tab_details, label: Details }\n",
        encoding="utf-8",
    )
    _write_approval(module)
    keys = metadata_label_keys(module_folders(DUMMY, module))
    assert keys == {
        "dummy.Thing.workflow.states.Open",
        "dummy.Thing.workflow.states.Closed",
        "dummy.Thing.workflow.actions.Close",
        "dummy.Thing.label",
        "dummy.Thing.fields.status.label",
        "dummy.Thing.fields.status.help",
        "dummy.Thing.fields.status.options.Active",
        "dummy.Thing.fields.status.options.Archived",
        "dummy.Thing.views.form.tab_details.label",
    }


def test_check_reports_each_missing_metadata_label(tmp_path: Path) -> None:
    i18n_dir = _scratch_complete_module(tmp_path)
    module = tmp_path / "modules" / DUMMY
    entities = module / "metadata" / "entities"
    views = module / "metadata" / "views"
    views.mkdir(parents=True)
    (entities / "thing.yaml").write_text(
        "entity: Thing\nmodule: dummy\ntable: dummy.thing\nlabel: Thing\nfields:\n"
        "  - name: status\n    type: select\n    label: Status\n"
        "    options: { choices: [Active, Archived] }\n",
        encoding="utf-8",
    )
    (views / "thing.form.yaml").write_text(
        "view: Thing.form\nentity: dummy.Thing\ntype: form\nlayout:\n"
        "  - tab: { id: tab_details, label: Details }\n",
        encoding="utf-8",
    )
    document = json.loads((i18n_dir / "en.json").read_text(encoding="utf-8"))
    document.pop("dummy.Thing.label")
    (i18n_dir / "en.json").write_text(json.dumps(document), encoding="utf-8")
    problems = check_catalogs(tmp_path)
    for key in (
        "dummy.Thing.fields.status.label",
        "dummy.Thing.fields.status.options.Active",
        "dummy.Thing.fields.status.options.Archived",
        "dummy.Thing.views.form.tab_details.label",
    ):
        assert any(f"metadata label {key!r} is missing from en.json" in p for p in problems), key


def test_complete_catalog_with_many_english_values_warns(tmp_path: Path) -> None:
    from erp_cli.i18n import catalog_fallback_warnings

    i18n_dir = _scratch_complete_module(tmp_path)
    hu_path = i18n_dir / "hu.json"
    document = json.loads(hu_path.read_text(encoding="utf-8"))
    for index in range(15):
        document[f"dummy.area.english_{index}"] = f"English {index}"
        english = json.loads((i18n_dir / "en.json").read_text(encoding="utf-8"))
        english[f"dummy.area.english_{index}"] = f"English {index}"
        (i18n_dir / "en.json").write_text(json.dumps(english), encoding="utf-8")
    hu_path.write_text(json.dumps(document), encoding="utf-8")
    warnings = catalog_fallback_warnings(tmp_path)
    assert any("identical to English" in warning for warning in warnings)


def test_navigation_sections_require_catalog_keys(tmp_path: Path) -> None:
    i18n_dir = _scratch_complete_module(tmp_path)
    manifest = tmp_path / "modules" / DUMMY / "module.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + "navigation:\n  - label: Things\n    entity: dummy.Thing\n    section: Warehouse\n",
        encoding="utf-8",
    )
    problems = check_catalogs(tmp_path)
    assert any(
        "navigation section 'Warehouse' needs 'dummy.nav.section.warehouse'" in item
        for item in problems
    ), problems

    for language, value in (("en", "Warehouse"), ("hu", "Raktár")):
        path = i18n_dir / f"{language}.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["dummy.nav.section.warehouse"] = value
        path.write_text(json.dumps(document), encoding="utf-8")
    assert check_catalogs(tmp_path) == []


def test_automatic_navigation_titles_require_catalog_keys(tmp_path: Path) -> None:
    i18n_dir = _scratch_complete_module(tmp_path)
    entity = tmp_path / "modules" / DUMMY / "metadata" / "entities" / "extra.yaml"
    entity.write_text(
        "entity: Extra\nmodule: dummy\ntable: dummy.extra\nlabel: Extra\nfields:\n"
        "  - { name: title, type: data, label: Title }\n",
        encoding="utf-8",
    )
    problems = check_catalogs(tmp_path)
    assert any(
        "navigation section 'dummy' needs 'dummy.nav.section.dummy' in en.json" in item
        for item in problems
    ), problems
    for language, value in (("en", "Dummy"), ("hu", "Próba")):
        path = i18n_dir / f"{language}.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["dummy.nav.section.dummy"] = value
        document["dummy.Extra.label"] = "Extra"
        document["dummy.Extra.fields.title.label"] = "Title"
        path.write_text(json.dumps(document), encoding="utf-8")
    assert check_catalogs(tmp_path) == []


def test_kernel_navigation_sections_require_hungarian_keys(tmp_path: Path) -> None:
    _scratch_complete_module(tmp_path)
    hu = tmp_path / "packages/erp-core/src/erp_core/i18n/catalogs/hu.json"
    document = json.loads(hu.read_text(encoding="utf-8"))
    document.pop("nav.section.accounting")
    hu.write_text(json.dumps(document), encoding="utf-8")
    problems = check_catalogs(tmp_path)
    assert any(
        "kernel: hu.json is missing navigation section key 'nav.section.accounting'" in item
        for item in problems
    )
