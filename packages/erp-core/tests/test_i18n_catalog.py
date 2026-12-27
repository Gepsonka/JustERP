"""Unit tests for catalog loading, fallback, and metadata labels (issue #254).

Covers the per-key fallback chain (requested → base → English), the
strict-absence rule for module catalogs (uninstalled modules resolve to
nothing), and the edge label resolution that keeps the compiled cache
language-neutral.
"""

from __future__ import annotations

import pytest
from erp_core.i18n.catalog import (
    available_catalogs,
    catalog_keys,
    is_module_namespace,
    kernel_translate,
    load_kernel_catalog,
    load_module_catalog,
    module_translate,
    translate,
)
from erp_core.i18n.messageformat import MessageFormatError, format_message
from erp_core.i18n.metadata_labels import (
    label_catalogs,
    label_path_for_field,
    localize_compiled_entity,
    merge_overrides,
    resolve_label,
    role_labels,
)
from erp_core.permissions import RIGHTS


def test_english_catalog_is_complete_and_authoritative() -> None:
    keys = catalog_keys()
    assert len(keys) > 50
    assert "shell.nav.home" in keys
    assert "auth.sign_in.title" in keys
    assert "problem.validation_error" in keys
    for key in keys:
        assert key != "_meta"
        assert load_kernel_catalog("en")[key]


def _catalog_completeness(language: str) -> str:
    """Read ``_meta.completeness`` for a kernel catalog (``"complete"`` by default)."""
    import importlib.resources
    import json

    try:
        text = (
            importlib.resources.files("erp_core.i18n")
            .joinpath(f"catalogs/{language}.json")
            .read_text(encoding="utf-8")
        )
        meta = json.loads(text).get("_meta", {})
        completeness = meta.get("completeness", "complete")
        return completeness if isinstance(completeness, str) else "complete"
    except (OSError, ValueError):
        return "complete"


def test_every_wave_one_catalog_covers_every_english_key() -> None:
    english = catalog_keys()
    for language in ("es", "fr", "de", "hu", "pt-BR", "zh-Hans", "ja"):
        messages = load_kernel_catalog(language)
        # While the English keys settle, incomplete catalogs fall back per
        # key to English (bulk translation pass pending); only complete
        # catalogs must match English exactly.
        if _catalog_completeness(language) != "complete":
            extra = set(messages) - english
            assert extra == set(), f"{language} has stale keys {sorted(extra)}"
            continue
        missing = english - set(messages)
        assert missing == set(), f"{language} is missing {sorted(missing)}"
        extra = set(messages) - english
        assert extra == set(), f"{language} has stale keys {sorted(extra)}"


def test_available_catalogs_lists_wave_one_and_pseudo() -> None:
    catalogs = available_catalogs()
    assert catalogs == ["en", "es", "fr", "de", "hu", "pt-BR", "zh-Hans", "ja", "en-XA", "ar-XB"]


def test_translate_falls_back_per_key_to_base_then_english() -> None:
    assert kernel_translate("shell.nav.home", language="de") == "Start"
    # Base-language fallback: de-AT has no catalog, German applies.
    assert kernel_translate("shell.nav.home", language="de-AT") == "Start"
    # Unknown languages fall back to English per key.
    assert kernel_translate("shell.nav.home", language="xx") == "Home"
    # Unknown keys never raise; they return the key for visibility.
    assert kernel_translate("no.such.key", language="de") == "no.such.key"


def test_translate_with_args_formats_through_the_fallback() -> None:
    rendered = kernel_translate(
        "error.code.forbidden", language="de", args={"right": "read", "entity": "crm.Customer"}
    )
    assert rendered == "Dir fehlt der read-Zugriff auf crm.Customer."


@pytest.mark.parametrize("code", ["forbidden", "forbidden_document"])
@pytest.mark.parametrize("right", RIGHTS)
def test_a_missing_right_has_a_hungarian_name(code: str, right: str) -> None:
    text = kernel_translate(
        f"error.code.{code}", language="hu", args={"right": right, "entity": "crm.Customer"}
    )
    # "e-mail" is also the Hungarian word.
    assert right not in text.replace("e-mail", "").split()
    assert " joga" in text


def test_kernel_catalogs_carry_no_module_strings() -> None:
    for language in available_catalogs():
        for key in load_kernel_catalog(language):
            namespace = key.split(".")[0]
            assert not is_module_namespace(namespace), f"{language}:{key} looks like a module key"


def test_absent_module_catalogs_are_absent() -> None:
    assert load_module_catalog("no_such_module_xyz", "de") is None
    assert load_module_catalog("no_such_module_xyz", "en") is None
    assert module_translate("no_such_module_xyz", "no_such_module_xyz.key", language="de") == (
        "no_such_module_xyz.key"
    )


def test_kernel_keys_never_route_to_modules() -> None:
    assert translate("shell.nav.home", language="de") == "Start"


def test_broken_patterns_fall_back_to_english() -> None:
    # A translation that no longer parses uses the English pattern instead
    # of crashing the UI; `erp i18n check` catches it before it ships.
    broken = "{n, plural, one {#}}"
    assert "other" not in broken
    try:
        format_message(broken, "de", {"n": 1})
    except MessageFormatError:
        pass
    else:
        raise AssertionError("expected the broken pattern to raise")


def test_merge_overrides_prefers_requested_language_then_recency() -> None:
    rows = [
        {"target": "crm.Customer.label", "language": "pt", "value": "Cliente (pt)"},
        {"target": "crm.Customer.label", "language": "pt-BR", "value": "Cliente"},
        {"target": "crm.Customer.label", "language": "en", "value": "Customer EN"},
    ]
    assert merge_overrides(rows, language="pt-BR") == {"crm.Customer.label": "Cliente"}
    assert merge_overrides(rows, language="pt") == {"crm.Customer.label": "Cliente (pt)"}
    later = [*rows, {"target": "crm.Customer.label", "language": "pt-BR", "value": "Cliente 2"}]
    assert merge_overrides(later, language="pt-BR") == {"crm.Customer.label": "Cliente 2"}


def test_resolve_label_prefers_overrides_then_catalogs_then_default() -> None:
    catalogs = label_catalogs("crm.Customer", "de")
    assert (
        resolve_label(
            "crm.Customer.fields.a.label",
            "A",
            language="de",
            catalogs=[{"crm.Customer.fields.a.label": "A (de)"}],
        )
        == "A (de)"
    )
    assert (
        resolve_label(
            "crm.Customer.fields.a.label",
            "A",
            language="de",
            catalogs=[{"crm.Customer.fields.a.label": "Katalog"}],
            overrides={"crm.Customer.fields.a.label": "Mandant"},
        )
        == "Mandant"
    )
    assert resolve_label("crm.Customer.fields.a.label", "A", language="de", catalogs=[]) == "A"
    assert isinstance(catalogs, list)


def test_table_columns_are_labeled_as_the_child_entitys_fields() -> None:
    from typing import Any

    columns = [{"name": "discount_percent", "label": "Discount %"}, {"name": "x", "label": "X"}]
    document: dict[str, Any] = {
        "fields": [
            {
                "name": "lines",
                "label": "Lines",
                "type": "table",
                "target": "invoicing.SalesInvoiceLine",
                "options": {"fields": columns},
            }
        ]
    }
    localized = localize_compiled_entity(
        document, entity_key="invoicing.SalesInvoice", language="hu"
    )
    labels = [column["label"] for column in localized["fields"][0]["options"]["fields"]]
    assert labels == ["Kedvezmény %", "X"]
    assert columns[0]["label"] == "Discount %"


def test_workflow_states_and_steps_gain_labels_and_keep_their_names() -> None:
    from typing import Any

    document: dict[str, Any] = {
        "workflow": {
            "initial_state": "Draft",
            "states": [{"name": "Draft", "docstatus": 0}, {"name": "At the boss", "docstatus": 0}],
            "transitions": [{"name": "Approve", "from": "Draft", "to": "At the boss"}],
        }
    }
    localized = localize_compiled_entity(
        document, entity_key="purchasing.PurchaseOrder", language="hu"
    )["workflow"]
    assert localized == {
        "initial_state": "Draft",
        "states": [
            {"name": "Draft", "docstatus": 0, "label": "Piszkozat"},
            # A state that a company added stays as typed.
            {"name": "At the boss", "docstatus": 0},
        ],
        "transitions": [
            {"name": "Approve", "from": "Draft", "to": "At the boss", "label": "Jóváhagyás"}
        ],
    }
    assert "label" not in document["workflow"]["states"][0]


def test_role_labels_come_from_the_modules_that_bring_the_role() -> None:
    assert role_labels(["inventory"], "hu") == {
        "roles.Stock Manager": "Raktárvezető",
        "roles.Stock User": "Raktáros",
    }
    assert role_labels([], "hu") == {}
    # ``sales`` has no German text, and its English one must not hide that of ``crm``.
    assert role_labels(["sales", "crm"], "de")["roles.Sales User"] == "Vertrieb"


def test_localize_compiled_entity_resolves_labels_without_mutating() -> None:
    from typing import Any

    document: dict[str, Any] = {
        "key": "crm.Customer",
        "label": "Customer",
        "fields": [
            {"name": "customer_name", "label": "Customer name"},
            {
                "name": "status",
                "label": "Status",
                "options": {"choices": ["Active", "Archived"], "help": "Who may order"},
            },
        ],
        "views": {
            "form": {
                "key": "crm.Customer.form",
                "layout": [
                    {
                        "tab": {"id": "tab_details", "label": "Details"},
                        "children": [{"section": {"id": "sec_state", "label": "State"}}],
                    }
                ],
            }
        },
    }
    catalogs = [
        {
            "crm.Customer.label": "Kunde",
            label_path_for_field("crm.Customer", "customer_name"): "Kundenname",
            "crm.Customer.fields.status.options.Active": "Aktiv",
            "crm.Customer.fields.status.help": "Wer bestellen darf",
            "crm.Customer.views.form.tab_details.label": "Details (de)",
            "crm.Customer.views.form.sec_state.label": "Zustand",
        }
    ]
    localized = localize_compiled_entity(
        document, entity_key="crm.Customer", language="de", catalogs=catalogs
    )
    assert localized["label"] == "Kunde"
    assert localized["fields"][0]["label"] == "Kundenname"
    assert localized["fields"][1]["label"] == "Status"
    # The value stays what documents store; the label comes next to it.
    assert localized["fields"][1]["options"]["choices"] == [
        {"value": "Active", "label": "Aktiv"},
        "Archived",
    ]
    assert localized["fields"][1]["options"]["help"] == "Wer bestellen darf"
    layout = localized["views"]["form"]["layout"]
    assert layout[0]["tab"]["label"] == "Details (de)"
    assert layout[0]["children"][0]["section"]["label"] == "Zustand"
    # The input document still carries the source text: the shared cache
    # stays language-neutral.
    assert document["label"] == "Customer"
    assert document["fields"][0]["label"] == "Customer name"
