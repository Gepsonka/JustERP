"""What the editor offers: entities to make a label for, and their fields."""

from __future__ import annotations

from dataclasses import dataclass, field

from erp_core import errors
from erp_core.i18n import module_translate
from erp_core.i18n.metadata_labels import (
    label_catalogs,
    label_path_for_entity,
    label_path_for_field,
    resolve_label,
)
from erp_core.sdk import EngineHandle

from erp_labels.data import Reader, enabled_modules, printable

__all__ = ["Offered", "offered_entities", "offered_fields"]


@dataclass(slots=True)
class Offered:
    """Tables and fields as (path, label, type)."""

    tables: list[tuple[str, str, str]] = field(default_factory=list)
    fields: list[tuple[str, str, str]] = field(default_factory=list)


async def offered_entities(engine: EngineHandle, language: str) -> list[tuple[str, str]]:
    """Key and label of every document type the caller may read, by label."""
    modules = await enabled_modules(engine)
    rows = await engine.tx.connection.fetch(
        "SELECT key, label FROM meta.entity"
        " WHERE module = ANY($1::text[]) AND is_active AND NOT is_child AND NOT is_singleton",
        sorted(modules),
    )
    reader = Reader(engine, modules=modules)
    found = []
    for row in rows:
        key = str(row["key"])
        shape = await reader.entity(key)
        if shape is None or not shape.readable:
            continue
        label = resolve_label(
            label_path_for_entity(key),
            str(row["label"] or key),
            language=language,
            catalogs=label_catalogs(key, language),
        )
        found.append((key, label))
    return sorted(found, key=lambda item: (item[1].casefold(), item[0]))


def _field_label(language: str, key: str, name: str, default: str) -> str:
    return resolve_label(
        label_path_for_field(key, name),
        default,
        language=language,
        catalogs=label_catalogs(key, language),
    )


async def _add_fields(
    offered: Offered,
    reader: Reader,
    key: str,
    *,
    prefix: str,
    label: str,
    language: str,
    links: bool = True,
) -> None:
    """Add the fields of an entity, then those of the documents it links to."""
    shape = await reader.entity(key)
    if shape is None or not shape.readable:
        return
    number = module_translate("labels", "labels.editor.number", language=language, default="Number")
    offered.fields.append((f"{prefix}.name", f"{label}{number}", "data"))
    linked = []
    for item in shape.fields.values():
        if not shape.allows(item.name) or not printable(item.type):
            continue
        path = f"{prefix}.{item.name}"
        text = label + _field_label(language, key, item.name, item.label)
        offered.fields.append((path, text, item.type))
        if links and item.type == "link" and item.target:
            linked.append((item.target, path, f"{text} > "))
    for target, path, text in linked:
        await _add_fields(
            offered, reader, target, prefix=path, label=text, language=language, links=False
        )


async def offered_fields(
    engine: EngineHandle, entity: str, *, rows: str | None, language: str
) -> Offered:
    """The fields a label of ``entity`` can show, linked documents included.

    With ``rows`` the fields of that table come first and the document's own
    follow under ``doc.parent``. Fields the caller may not read are left out.
    """
    reader = Reader(engine, modules=await enabled_modules(engine))
    document = await reader.entity(entity)
    if document is None:
        raise errors.NotFound(f"Unknown entity {entity!r}")
    offered = Offered(
        tables=[
            (item.name, _field_label(language, entity, item.name, item.label), item.type)
            for item in document.fields.values()
            if item.type == "table" and document.allows(item.name)
        ]
    )
    prefix, label = "doc", ""
    if rows:
        table = document.fields.get(rows)
        if table is None or table.type != "table" or not table.target:
            raise errors.NotFound(f"{entity} has no rows called {rows!r}")
        if document.allows(rows):  # Rows follow their document: a hidden table hides them.
            await _add_fields(
                offered, reader, table.target, prefix="doc", label="", language=language
            )
        name = module_translate(
            "labels", "labels.editor.document", language=language, default="Document"
        )
        prefix, label = "doc.parent", f"{name} > "
    await _add_fields(offered, reader, entity, prefix=prefix, label=label, language=language)
    return offered
