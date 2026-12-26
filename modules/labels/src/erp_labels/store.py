"""Templates and stock of a tenant: reading, merging, saving, seeding."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.sdk import (
    EngineHandle,
    Table,
    create_document,
    insert_many,
    patch_document,
    read_document,
)

from erp_labels.data import check_paths, enabled_modules, list_all
from erp_labels.model import (
    Definition,
    LocalText,
    Stock,
    apply_layer,
    diff_layer,
    parse_definition,
    parse_layer,
    parse_stock,
)
from erp_labels.shipped import shipped_templates

__all__ = [
    "LABEL_STOCK",
    "LABEL_TEMPLATE",
    "Template",
    "check_stock_document",
    "check_template_document",
    "load_stock",
    "load_template",
    "load_templates",
    "save_template",
    "seed_stock",
]

LABEL_STOCK: Final = "labels.LabelStock"
LABEL_TEMPLATE: Final = "labels.LabelTemplate"

_MAX_TEMPLATES: Final = 1000
_STOCK_FIELDS: Final = tuple(Stock.model_fields)


@dataclass(slots=True)
class Template:
    """A template as the tenant sees it: shipped, changed or its own."""

    #: ``inventory.item`` for a shipped one, the row id for the tenant's own.
    key: str
    title: LocalText
    entity: str
    definition: Definition
    shipped: bool
    #: The tenant's row (its own template or its changes), if there is one.
    row_id: UUID | None = None
    version: int | None = None
    disabled: bool = False
    #: Changes that no longer apply because the module dropped the element.
    orphans: list[str] = field(default_factory=list)
    #: Why the changes cannot be used at all; the shipped version is shown.
    problem: str | None = None


def _content(row: Mapping[str, Any]) -> Any:
    content = row.get("content")
    return json.loads(content) if isinstance(content, str) else content


def _own(row: Mapping[str, Any]) -> Template:
    return Template(
        key=str(row["id"]),
        title=str(row["title"]),
        entity=str(row["entity_key"]),
        definition=parse_definition(_content(row)),
        shipped=False,
        row_id=UUID(str(row["id"])),
        version=int(row["version"]),
        disabled=bool(row.get("disabled")),
    )


async def load_templates(engine: EngineHandle, *, entity: str | None = None) -> list[Template]:
    """Every template of the tenant, disabled ones included.

    Shipped templates count only while their module and the module of their
    entity are enabled, and so do the tenant's own.
    """
    modules = await enabled_modules(engine)
    condition = {"field": "entity_key", "op": "=", "value": entity} if entity else None
    rows = await list_all(
        engine,
        LABEL_TEMPLATE,
        filters=json.dumps(condition) if condition else None,
        order_by="title",
        limit=_MAX_TEMPLATES,
    )
    layers = {str(row["base_key"]): row for row in rows if row.get("base_key")}
    found = []
    for key, shipped in shipped_templates().items():
        if shipped.module not in modules or shipped.entity.partition(".")[0] not in modules:
            continue
        if entity is not None and shipped.entity != entity:
            continue
        template = Template(key, shipped.title, shipped.entity, shipped.definition, shipped=True)
        row = layers.get(key)
        if row is not None:
            template.row_id = UUID(str(row["id"]))
            template.version = int(row["version"])
            template.disabled = bool(row.get("disabled"))
            try:
                template.definition, template.orphans = apply_layer(
                    template.definition, parse_layer(_content(row))
                )
            except errors.ValidationError as exc:
                # An update of the module changed what the changes build on.
                template.problem = str(exc)
        found.append(template)
    found.extend(
        _own(row)
        for row in rows
        if not row.get("base_key") and str(row["entity_key"]).partition(".")[0] in modules
    )
    return found


async def load_template(engine: EngineHandle, key: str) -> Template:
    """One template by key; ``NotFound`` when the tenant has none like it."""
    for template in await load_templates(engine):
        if template.key == key:
            return template
    raise errors.NotFound(f"Unknown label template {key!r}")


async def save_template(
    engine: EngineHandle,
    *,
    key: str | None,
    title: str,
    entity: str,
    definition: Definition,
    disabled: bool,
    version: int | None,
) -> Template:
    """Create or change a template; ``key`` is ``None`` for a new one.

    For a shipped template only the differences are stored. The generic
    write path checks grants, the version and the content
    (:func:`check_template_document`).
    """
    if key is None:
        values = {
            "title": title,
            "entity_key": entity,
            "content": definition.model_dump(mode="json"),
            "disabled": disabled,
        }
        created = await create_document(engine, LABEL_TEMPLATE, values)
        return await load_template(engine, str(created["id"]))
    current = await load_template(engine, key)
    if current.shipped:
        base = shipped_templates()[key]
        layer = diff_layer(base.definition, definition)
        changes: dict[str, Any] = {
            "content": layer.model_dump(mode="json", exclude_defaults=True),
            "disabled": disabled,
        }
        if current.row_id is None:
            shipped_title = base.title if isinstance(base.title, str) else base.title.get("en")
            await create_document(
                engine,
                LABEL_TEMPLATE,
                {
                    **changes,
                    "title": shipped_title or base.name,
                    "entity_key": base.entity,
                    "base_key": key,
                },
            )
            return await load_template(engine, key)
    else:
        changes = {
            "title": title,
            "content": definition.model_dump(mode="json"),
            "disabled": disabled,
        }
    if current.row_id is None or version is None:
        raise errors.ValidationError(
            "version is required to change a template",
            field_errors=[{"field": "version", "message": "required"}],
        )
    await patch_document(engine, LABEL_TEMPLATE, current.row_id, {**changes, "version": version})
    return await load_template(engine, key)


async def check_template_document(doc: Any, ctx: Any) -> None:
    """``validate`` hook: the content is a usable template on every write path."""
    engine: EngineHandle = ctx.engine
    base_key = doc.get("base_key") or None
    if base_key is None:
        definition = parse_definition(_content(doc))
    else:
        shipped = shipped_templates().get(str(base_key))
        if shipped is None or shipped.module not in await enabled_modules(engine):
            raise errors.ValidationError(
                f"no module ships the label template {base_key!r}",
                field_errors=[{"field": "base_key", "message": "unknown template"}],
            )
        if doc.get("entity_key") != shipped.entity:
            raise errors.ValidationError(
                f"{base_key} is a label for {shipped.entity}",
                field_errors=[{"field": "entity_key", "message": f"must be {shipped.entity}"}],
            )
        definition, _ = apply_layer(shipped.definition, parse_layer(_content(doc)))
    await _check_entity(engine, str(doc.get("entity_key") or ""))
    await check_paths(engine, str(doc["entity_key"]), definition)


async def _check_entity(engine: EngineHandle, entity_key: str) -> None:
    problem = None
    if entity_key.partition(".")[0] not in await enabled_modules(engine):
        problem = "unknown entity"
    else:
        try:
            compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
            )
        except errors.NotFound:
            problem = "unknown entity"
        else:
            if compiled.is_child:
                problem = "use the document the rows belong to"
    if problem:
        raise errors.ValidationError(
            f"{entity_key!r}: {problem}",
            field_errors=[{"field": "entity_key", "message": problem}],
        )


# -- Stock ----------------------------------------------------------------------


def _stock_of(document: Mapping[str, Any]) -> Stock:
    raw = {name: document[name] for name in _STOCK_FIELDS if document.get(name) is not None}
    # Decimals arrive as `Decimal` or, from the read path, as text.
    raw.update({name: float(value) for name, value in raw.items() if name.endswith("_mm")})
    return parse_stock(raw)


async def load_stock(
    engine: EngineHandle, stock_id: UUID, *, to_print: bool = False
) -> tuple[str, Stock]:
    """Title and measures of a stock the caller may read.

    ``to_print`` refuses a disabled one; its template can still be edited.
    """
    document = await read_document(engine, LABEL_STOCK, stock_id)
    if to_print and document.get("disabled"):
        raise errors.ValidationError(
            f"the label size {document['title']} is disabled",
            code="labels.error.stock_disabled",
            params={"title": str(document["title"])},
            field_errors=[{"field": "stock_id", "message": "disabled"}],
        )
    return str(document["title"]), _stock_of(document)


async def check_stock_document(doc: Any, ctx: Any) -> None:
    """``validate`` hook: the measures make sense and the grid fits the page."""
    del ctx
    _stock_of(doc)


_STOCK_TABLE: Final = Table("labels.label_stock", columns=("name", "title", *_STOCK_FIELDS))

#: Sizes most shops know. Titles carry the measures, so they need no translation.
COMMON_STOCK: Final[tuple[dict[str, Any], ...]] = (
    {"key": "roll-50x30", "title": "50 x 30 mm", "width_mm": 50, "height_mm": 30},
    {"key": "roll-58x40", "title": "58 x 40 mm", "width_mm": 58, "height_mm": 40},
    {"key": "roll-100x50", "title": "100 x 50 mm", "width_mm": 100, "height_mm": 50},
    {"key": "roll-100x150", "title": "100 x 150 mm", "width_mm": 100, "height_mm": 150},
    {
        "key": "roll-32x25x3",
        "title": "32 x 25 mm, 3x",
        "width_mm": 32,
        "height_mm": 25,
        "columns": 3,
        "gap_mm": 2,
    },
    {
        "key": "a4-65",
        "title": "A4, 65 x (38.1 x 21.2 mm)",
        "kind": "sheet",
        "width_mm": 38.1,
        "height_mm": 21.2,
        "columns": 5,
        "rows": 13,
        "margin_left_mm": 4.75,
        "margin_top_mm": 10.7,
        "pitch_x_mm": 40.6,
        "pitch_y_mm": 21.2,
    },
    {
        "key": "a4-24",
        "title": "A4, 24 x (70 x 37 mm)",
        "kind": "sheet",
        "width_mm": 70,
        "height_mm": 37,
        "columns": 3,
        "rows": 8,
        "margin_top_mm": 0.5,
        "pitch_x_mm": 70,
        "pitch_y_mm": 37,
    },
    {
        "key": "a4-21",
        "title": "A4, 21 x (63.5 x 38.1 mm)",
        "kind": "sheet",
        "width_mm": 63.5,
        "height_mm": 38.1,
        "columns": 3,
        "rows": 7,
        "margin_left_mm": 7.2,
        "margin_top_mm": 15.15,
        "pitch_x_mm": 66.04,
        "pitch_y_mm": 38.1,
    },
    {
        "key": "letter-30",
        "title": "Letter, 30 x (2 5/8 x 1 in)",
        "kind": "sheet",
        "page_size": "Letter",
        "width_mm": 66.7,
        "height_mm": 25.4,
        "columns": 3,
        "rows": 10,
        "margin_left_mm": 4.76,
        "margin_top_mm": 12.7,
        "pitch_x_mm": 69.85,
        "pitch_y_mm": 25.4,
    },
)


async def seed_stock(connection: Any, *, tenant_id: UUID) -> bool:
    """Give a tenant without any stock the common sizes; ``False`` when it has some.

    Installing the module again must not bring back a size somebody deleted.
    """
    if await connection.fetchval(
        "SELECT EXISTS (SELECT 1 FROM labels.label_stock WHERE tenant_id = $1)", tenant_id
    ):
        return False
    rows = []
    for size in COMMON_STOCK:
        measures = {key: value for key, value in size.items() if key in _STOCK_FIELDS}
        # 38.1 is stored as 38.1, not as the nearest binary fraction.
        stock = {
            key: Decimal(str(value)) if key.endswith("_mm") else value
            for key, value in parse_stock(measures).model_dump().items()
        }
        rows.append({"name": f"SYS-{size['key']}", "title": size["title"], **stock})
    await insert_many(connection, _STOCK_TABLE, rows, tenant_id=tenant_id)
    return True
