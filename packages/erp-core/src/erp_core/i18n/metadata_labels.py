"""Metadata label localization at the edge (issue #254 §4).

Labels, option values, and view node labels come from catalogs keyed by
metadata path (``crm.Customer.fields.customer_name.label``) with the
compiled source text as default. Tenant per-language labels and tenant
string overrides (the ``string_override`` customization kind) win over
catalogs. Resolution happens on the dumped document in the API layer —
the compiled-metadata cache is NOT multiplied by language; the served
responses carry a per-language ETag suffix instead.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, override

from erp_core.i18n.catalog import (
    LocalizedText,
    load_kernel_catalog,
    load_module_catalog,
)
from erp_core.i18n.registry import DEFAULT_LANGUAGE, fallback_chain

__all__ = [
    "METADATA_LABEL_SUFFIX",
    "FieldLabels",
    "label_catalogs",
    "label_path_for_entity",
    "label_path_for_field",
    "label_path_for_help",
    "label_path_for_option",
    "label_path_for_view_node",
    "label_path_for_workflow",
    "localize_compiled_entity",
    "merge_overrides",
    "resolve_label",
    "role_labels",
    "select_choices",
]


#: Suffix marking a label path (``<entity>.fields.<name>.label``).
METADATA_LABEL_SUFFIX: str = ".label"


def label_path_for_entity(entity_key: str) -> str:
    """Catalog key of an entity's label."""
    return f"{entity_key}{METADATA_LABEL_SUFFIX}"


def label_path_for_field(entity_key: str, field_name: str) -> str:
    """Catalog key of a field's label."""
    return f"{entity_key}.fields.{field_name}{METADATA_LABEL_SUFFIX}"


def label_path_for_view_node(entity_key: str, view_type: str, node_id: str) -> str:
    """Catalog key of a view node's label."""
    return f"{entity_key}.views.{view_type}.{node_id}{METADATA_LABEL_SUFFIX}"


def label_path_for_option(entity_key: str, field_name: str, value: str) -> str:
    """Catalog key of a select option's label."""
    return f"{entity_key}.fields.{field_name}.options.{value}"


def label_path_for_help(entity_key: str, field_name: str) -> str:
    """Catalog key of the help text shown below a field (``options.help``)."""
    return f"{entity_key}.fields.{field_name}.help"


def label_path_for_workflow(entity_key: str, part: str, name: str) -> str:
    """Catalog key of a state or a step of the workflow (``part``: ``states``, ``actions``)."""
    return f"{entity_key}.workflow.{part}.{name}"


def label_catalogs(entity_key: str, language: str) -> list[dict[str, str]]:
    """Catalog dicts for metadata paths, in lookup order.

    Per chain tag (``pt-BR`` → ``pt`` → ``en``) the module catalog comes
    before the kernel catalog, so a module translation wins over a kernel
    default for the same path. Empty files contribute nothing; the
    compiled source text stays the final default.
    """
    module = entity_key.split(".", 1)[0] if "." in entity_key else ""
    catalogs: list[dict[str, str]] = []
    for tag in fallback_chain(language):
        if module and module != "core":
            catalogs.append(load_module_catalog(module, tag) or {})
        catalogs.append(load_kernel_catalog(tag))
    return catalogs


def role_labels(modules: Collection[str], language: str) -> dict[str, str]:
    """The names of the roles that ``modules`` bring, as ``roles.<name>`` texts.

    A role is known by its name alone and several modules may use the same
    one, so each brings its text as ``<module>.roles.<name>``. One in a more
    specific language wins. The kernel's own roles are in its catalog; a name
    without a text stays as typed.
    """
    labels: dict[str, str] = {}
    for tag in fallback_chain(language):
        for module in sorted(modules):
            prefix = f"{module}.roles."
            for key, text in (load_module_catalog(module, tag) or {}).items():
                if key.startswith(prefix):
                    labels.setdefault(f"roles.{key.removeprefix(prefix)}", text)
    return labels


def merge_overrides(rows: list[dict[str, Any]], *, language: str) -> dict[str, str]:
    """Merge tenant ``string_override`` rows into a winning value per path.

    Rows carry ``(target, language, value)``; the requested language wins
    over its base language (``pt-BR`` over ``pt``), and later rows win
    over earlier ones. Pure, so tests cover it without a database.
    """
    rank = {tag: index for index, tag in enumerate(fallback_chain(language))}
    best: dict[str, tuple[int, int, str]] = {}
    for order, row in enumerate(rows):
        target = row.get("target", "")
        tag = row.get("language", "")
        value = row.get("value")
        if not isinstance(target, str) or not target:
            continue
        if not isinstance(tag, str) or tag not in rank:
            continue
        if not isinstance(value, str):
            continue
        candidate = (rank[tag], order, value)
        current = best.get(target)
        if (
            current is None
            or candidate[0] < current[0]
            or (candidate[0] == current[0] and candidate[1] > current[1])
        ):
            best[target] = candidate
    return {target: value for target, (_, _, value) in best.items()}


def resolve_label(
    path: str,
    default: str,
    *,
    language: str,
    catalogs: list[dict[str, str]] | None = None,
    overrides: dict[str, str] | None = None,
) -> str:
    """Resolve one label path: tenant overrides, catalogs, source default."""
    del language  # chain order is fixed by label_catalogs/merge_overrides
    if overrides and path in overrides:
        return overrides[path]
    for catalog in catalogs or ():
        if path in catalog:
            return catalog[path]
    return default


@dataclass(frozen=True)
class FieldLabels(LocalizedText):
    """Labels of fields for a message whose reader is known only when it is shown.

    ``fields`` pairs a name with its compiled label. A label the tenant
    translated itself is not looked up: that takes a database.
    """

    entity_key: str = ""
    fields: Sequence[tuple[str, str]] = ()

    @override
    def text(self, language: str = DEFAULT_LANGUAGE) -> str:
        catalogs = label_catalogs(self.entity_key, language)
        return ", ".join(
            resolve_label(
                label_path_for_field(self.entity_key, name),
                label,
                language=language,
                catalogs=catalogs,
            )
            for name, label in self.fields
        )


def select_choices(options: Any) -> list[str]:
    """The stored values that the ``options`` of a select field allow."""
    if not isinstance(options, dict):
        return []
    choices = options.get("choices", options.get("options"))
    if isinstance(choices, list) and all(isinstance(choice, str) for choice in choices):
        return list(choices)
    return []


def _choice(value: str, label: str) -> str | dict[str, str]:
    """A choice for the client: the value, with its label where that differs.

    The value is what documents store and filters compare, so a translation
    never takes its place.
    """
    return value if label == value else {"value": value, "label": label}


def localize_compiled_entity(
    document: dict[str, Any],
    *,
    entity_key: str,
    language: str,
    catalogs: list[dict[str, str]] | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return a copy of a dumped compiled entity with labels resolved.

    Entity label, field labels and help texts, the columns of table fields,
    select option labels and view layout node labels resolve through
    :func:`resolve_label`; everything else passes through untouched. A select
    choice keeps its value and gains a label
    (``{"value": ..., "label": ...}``) where the two differ, and so do the
    states and steps of the workflow, whose names are stored. The input document
    is never mutated, so the shared compiled cache stays language-neutral.
    """
    resolved_catalogs = catalogs if catalogs is not None else label_catalogs(entity_key, language)

    def label(path: str, default: Any) -> Any:
        if not isinstance(default, str):
            return default
        return resolve_label(
            path, default, language=language, catalogs=resolved_catalogs, overrides=overrides
        )

    localized = dict(document)
    if isinstance(localized.get("label"), str):
        localized["label"] = label(label_path_for_entity(entity_key), localized["label"])
    fields: list[dict[str, Any]] = []
    for field in localized.get("fields", []) or []:
        if not isinstance(field, dict):
            fields.append(field)
            continue
        item = dict(field)
        name = str(item.get("name", ""))
        if isinstance(item.get("label"), str):
            item["label"] = label(label_path_for_field(entity_key, name), item["label"])
        choices = select_choices(item.get("options"))
        if choices:
            item["options"] = {
                **item["options"],
                "choices": [
                    _choice(choice, label(label_path_for_option(entity_key, name, choice), choice))
                    for choice in choices
                ],
            }
        help_text = item["options"].get("help") if isinstance(item.get("options"), dict) else None
        if isinstance(help_text, str):
            item["options"] = {
                **item["options"],
                "help": label(label_path_for_help(entity_key, name), help_text),
            }
        fields.append(_localize_columns(item, language=language, overrides=overrides))
    localized["fields"] = fields
    localized["views"] = {
        view_type: _localize_view(view, entity_key, view_type, label)
        for view_type, view in (localized.get("views") or {}).items()
    }
    if isinstance(localized.get("workflow"), dict):
        localized["workflow"] = _localize_workflow(localized["workflow"], entity_key, label)
    return localized


def _localize_workflow(workflow: dict[str, Any], entity_key: str, label: Any) -> dict[str, Any]:
    def labelled(part: str, items: Any) -> list[dict[str, Any]]:
        named = []
        for item in items or ():
            text = label(label_path_for_workflow(entity_key, part, item["name"]), item["name"])
            named.append(item if text == item["name"] else {**item, "label": text})
        return named

    return {
        **workflow,
        "states": labelled("states", workflow.get("states")),
        "transitions": labelled("actions", workflow.get("transitions")),
    }


def _localize_columns(
    field: dict[str, Any], *, language: str, overrides: dict[str, str] | None
) -> dict[str, Any]:
    """Label the columns of a table field as the child entity's fields."""
    target, options = field.get("target"), field.get("options")
    if not isinstance(target, str) or not isinstance(options, dict) or "fields" not in options:
        return field
    child = localize_compiled_entity(
        {"fields": options["fields"]}, entity_key=target, language=language, overrides=overrides
    )
    return {**field, "options": {**options, "fields": child["fields"]}}


def _localize_view(view: Any, entity_key: str, view_type: str, label: Any) -> Any:
    if not isinstance(view, dict):
        return view
    localized = dict(view)
    layout = localized.get("layout")
    if isinstance(layout, list):
        localized["layout"] = [
            _localize_node(node, entity_key, view_type, label) for node in layout
        ]
    return localized


def _localize_node(node: Any, entity_key: str, view_type: str, label: Any) -> Any:
    """One layout element: ``{kind: {id, label, ...}, children: [...]}``."""
    if not isinstance(node, dict):
        return node
    localized: dict[str, Any] = {}
    for key, body in node.items():
        if key == "children" and isinstance(body, list):
            localized[key] = [_localize_node(child, entity_key, view_type, label) for child in body]
        elif (
            isinstance(body, dict)
            and isinstance(body.get("id"), str)
            and isinstance(body.get("label"), str)
        ):
            path = label_path_for_view_node(entity_key, view_type, body["id"])
            localized[key] = {**body, "label": label(path, body["label"])}
        else:
            localized[key] = body
    return localized
