"""Printing metadata loader tests (ARCHITECTURE.md §7.3, §7.4, issue #51).

Pure tests: no database needed. They pin the entity shapes, the view
stable element ids, and the module manifest the YAML sync consumes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import load_manifest
from erp_printing.prints import FAILURE_REASONS

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_DIR = REPO_ROOT / "modules" / "printing"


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


def test_manifest_shape() -> None:
    manifest = load_manifest(MODULE_DIR / "module.yaml")
    assert manifest.name == "printing"
    assert manifest.python_package == "erp_printing"
    assert "printing.render" in manifest.provides_features
    assert "PrintFormat" in manifest.provides_entities
    assert "PrintJob" in manifest.provides_entities


def test_manifest_system_dependencies_and_degradation() -> None:
    """Pango system libs are declared; the probe (not the manifest) degrades bare metal."""
    manifest = load_manifest(MODULE_DIR / "module.yaml")
    assert manifest.system_dependencies == (
        "libpango-1.0-0",
        "libpangoft2-1.0-0",
        "libharfbuzz-subset0",
    )
    # No manifest `available_when`: the feature probe imports the configured
    # backend, so `test-double` needs nothing while WeasyPrint degrades with
    # its precise reason on Pango-less hosts.
    assert manifest.available_when == ()


def test_print_format_entity_shape() -> None:
    metadata = load_module_metadata("printing", REPO_ROOT)
    keys = {entity.key for entity in metadata.entities}
    assert keys == {"printing.PrintFormat", "printing.PrintJob"}
    entity = next(e for e in metadata.entities if e.key == "printing.PrintFormat")
    assert entity.table_name == "printing.print_format"
    assert entity.label == "Print Format"
    assert entity.is_submittable is False

    by_name = {item.fieldname: item for item in metadata.fields if item.entity_key == entity.key}
    for required in ("entity_key", "title", "template", "paper_size", "orientation"):
        assert required in by_name, required
    assert by_name["template"].required is True
    assert by_name["entity_key"].in_list_view is True
    assert json.loads(str(by_name["paper_size"].options)) == {
        "choices": ["A3", "A4", "A5", "Letter", "Legal", "Custom"]
    }
    for required in (
        "custom_width_mm",
        "custom_height_mm",
        "show_page_numbers",
        "header_first_page_html",
        "footer_first_page_html",
        "show_watermark",
    ):
        assert required in by_name, required
    assert json.loads(str(by_name["orientation"].options)) == {"choices": ["portrait", "landscape"]}


def test_print_job_entity_shape() -> None:
    metadata = load_module_metadata("printing", REPO_ROOT)
    entity = next(e for e in metadata.entities if e.key == "printing.PrintJob")
    assert entity.table_name == "printing.print_job"
    by_name = {item.fieldname: item for item in metadata.fields if item.entity_key == entity.key}
    assert json.loads(str(by_name["status"].options)) == {
        "choices": ["queued", "rendering", "done", "failed"]
    }


def test_view_stable_ids() -> None:
    metadata = load_module_metadata("printing", REPO_ROOT)
    assert {view.key for view in metadata.views} == {
        "printing.PrintFormat.form",
        "printing.PrintFormat.list",
        "printing.PrintJob.list",
    }
    form = next(view for view in metadata.views if view.key == "printing.PrintFormat.form")
    form_ids = _ids(json.loads(form.layout))
    for stable_id in (
        "tab_details",
        "sec_main",
        "f_title",
        "f_entity_key",
        "f_template",
        "sec_margins",
        "f_margin_top",
        "sec_page",
        "f_custom_width",
        "f_show_numbers",
    ):
        assert stable_id in form_ids


def test_every_failure_reason_is_a_choice_and_has_a_text() -> None:
    """One list in the code; the metadata and the texts follow it."""
    reasons = set(FAILURE_REASONS)
    shipped = load_definitions(module_folders("printing", MODULE_DIR))
    described = {
        item.definition.key: item.definition.to_json()
        for item in (*shipped.entities, *shipped.tables)
    }
    for source in (described["printing.PrintJob"], described["printing.print_batch"]):
        assert _choices_of(source, "error") == reasons
    prefix = "printing.jobs.error."
    for catalog in sorted((MODULE_DIR / "src/erp_printing/i18n").glob("*.json")):
        texts = json.loads(catalog.read_text())
        assert {key.removeprefix(prefix) for key in texts if key.startswith(prefix)} == reasons


def _choices_of(node: Any, name: str) -> set[str]:
    """The choices of the field or column ``name``, wherever it is described."""
    if isinstance(node, list):
        return set().union(*(_choices_of(item, name) for item in node))
    if not isinstance(node, dict):
        return set()
    if node.get("name") == name or node.get("fieldname") == name:
        options = node.get("choices") or (node.get("options") or {}).get("choices") or []
        return {str(item["value"] if isinstance(item, dict) else item) for item in options}
    return set().union(*(_choices_of(item, name) for item in node.values()))
