"""What a label shows, read with the rights of the person who prints it.

Everything goes through the generic read path (``read_document`` and
``list_documents``), linked documents included, so grants, record rules and
field levels decide what appears. A value the caller may not read is empty
on the label and reported, never replaced by a look into the table.

:class:`Reader` also remembers what it read. The print job keeps that list
and the download checks it again (:func:`still_readable`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.countries import first_company_locale
from erp_core.expressions import ExpressionError, PathNode, evaluate, parse
from erp_core.i18n import format_date, format_datetime, format_number, module_translate
from erp_core.i18n.metadata_labels import label_catalogs, label_path_for_option, resolve_label
from erp_core.metadata.compiler import CompiledField, get_compiled_entity
from erp_core.permissions import PermissionBundle, can, readable_fields
from erp_core.sdk import (
    EngineHandle,
    field_levels,
    list_documents,
    permission_bundle,
    read_document,
)

from erp_labels.layout import MAX_CHARACTERS, Issue
from erp_labels.model import BarcodeElement, Definition, FieldElement, TextElement, localize

__all__ = [
    "MAX_COPIES",
    "STANDARD_FIELDS",
    "Reader",
    "RowValues",
    "check_paths",
    "enabled_modules",
    "expressions_of",
    "list_all",
    "may_print",
    "printable",
    "still_readable",
]

#: Labels of one row in one job.
MAX_COPIES: Final = 1000

_PAGE: Final = 200
_TITLE_TEXT: Final = 60
_NUMBERS: Final = frozenset({"int", "decimal", "currency", "percent", "quantity"})
#: Field types that have no sensible one-line text.
_NOT_PRINTABLE: Final = frozenset({"json", "table", "rich_text", "attachment", "binary"})

#: Columns every document has and a label may use, with their type.
STANDARD_FIELDS: Final[dict[str, str]] = {
    "id": "data",
    "name": "data",
    "docstatus": "int",
    "workflow_state": "data",
    "created_at": "datetime",
    "modified_at": "datetime",
}

#: Paths used below one record: ``{"qty": {}, "item": {"item_code": {}}}``.
Tree = dict[str, Any]


@dataclass(slots=True)
class _Entity:
    key: str
    fields: dict[str, CompiledField]
    readable: frozenset[str]
    title_field: str | None
    bundle: PermissionBundle

    def type_of(self, name: str) -> str | None:
        found = self.fields.get(name)
        return found.type if found is not None else STANDARD_FIELDS.get(name)

    def allows(self, name: str) -> bool:
        return name in self.readable or name in STANDARD_FIELDS


@dataclass(slots=True)
class _Linked:
    """A linked document: its title, and the values the label asked for."""

    title: str
    values: dict[str, Any]


@dataclass(slots=True)
class RowValues:
    """One row of a print: a document, or a line of it."""

    document_id: UUID
    row_id: UUID | None
    title: str
    quantity: int
    #: Text per element id, ready for the layout.
    values: dict[str, str]
    issues: list[Issue] = field(default_factory=list)


def _title(entity: _Entity, document: Mapping[str, Any]) -> str:
    title = document.get(entity.title_field) if entity.title_field else None
    return str(title or document.get("name") or "")


def may_print(
    engine: EngineHandle, bundle: PermissionBundle, entity_key: str, document: Mapping[str, Any]
) -> bool:
    """Whether the caller holds ``print`` on a document (``owner_id`` included)."""
    return can(
        bundle,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right="print",
        doc=document,
    )


async def enabled_modules(engine: EngineHandle) -> frozenset[str]:
    """The modules the tenant uses; the kernel counts as one."""
    rows = await engine.tx.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        engine.tenant_id,
    )
    return frozenset({str(row["module"]) for row in rows} | {"core"})


async def list_all(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None = None,
    names: Iterable[str] | None = None,
    order_by: str | None = None,
    limit: int,
) -> list[dict[str, Any]]:
    """Every matching document the caller may read, at most ``limit + 1``."""
    found: list[dict[str, Any]] = []
    cursor: str | None = None
    while len(found) <= limit:
        page = await list_documents(
            engine,
            entity_key,
            filters=filters,
            fields=",".join(names) if names is not None else None,
            order_by=order_by,
            limit=_PAGE,
            cursor=cursor,
        )
        found.extend(page["items"])
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return found[: limit + 1]


# -- Expressions ----------------------------------------------------------------


def _paths(node: Any) -> list[tuple[str, ...]]:
    """Every ``doc`` path in a parsed expression, without the ``doc``."""
    if isinstance(node, PathNode):
        if node.segments[0] not in ("doc", "user", "today"):
            raise errors.ValidationError(
                f"unknown name {node.segments[0]!r}: a value starts with doc., for example doc.name"
            )
        if len(node.segments) == 1 and node.segments[0] != "today":
            example = {"doc": "doc.name", "user": "user.id"}[node.segments[0]]
            raise errors.ValidationError(f"name a field: {example} instead of {node.segments[0]}")
        return [node.segments[1:]] if node.segments[0] == "doc" else []
    found: list[tuple[str, ...]] = []
    if is_dataclass(node) and not isinstance(node, type):
        for item in fields(node):
            found.extend(_paths(getattr(node, item.name)))
    elif isinstance(node, (tuple, list)):
        for part in node:
            found.extend(_paths(part))
    return found


def _tree(paths: Iterable[tuple[str, ...]]) -> Tree:
    tree: Tree = {}
    for path in paths:
        below = tree
        for segment in path:
            below = below.setdefault(segment, {})
    return tree


def expressions_of(definition: Definition) -> dict[str, str]:
    """Expression per element id (every size included); ``""`` is the quantity."""
    found = {
        element.id: element.value
        for element in definition.elements
        if isinstance(element, (FieldElement, BarcodeElement))
    }
    if definition.quantity:
        found[""] = definition.quantity
    return found


def printable(kind: str) -> bool:
    """Whether a field of this type has a sensible text."""
    return kind not in _NOT_PRINTABLE


async def _shape(engine: EngineHandle, entity_key: str) -> dict[str, CompiledField]:
    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
    )
    return {item.name: item for item in compiled.fields}


async def check_paths(engine: EngineHandle, entity_key: str, definition: Definition) -> None:
    """Refuse a template that names a field the entity does not have.

    Only the metadata counts here, not what the author may read.
    """
    document = await _shape(engine, entity_key)
    root = document
    if definition.rows:
        table = document.get(definition.rows)
        if table is None or table.type != "table" or not table.target:
            raise errors.ValidationError(
                f"{entity_key} has no rows called {definition.rows!r}",
                field_errors=[{"field": "rows", "message": "must be a table of the document"}],
            )
        root = await _shape(engine, table.target)
    for element_id, expression in expressions_of(definition).items():
        for path in _paths(parse(expression)):
            if definition.rows and path[0] == "parent":
                problem = await _path_problem(engine, document, path[1:])
            else:
                problem = await _path_problem(engine, root, path)
            if problem:
                message = f"doc.{'.'.join(path)}: {problem}"
                raise errors.ValidationError(
                    message, field_errors=[{"field": element_id or "quantity", "message": message}]
                )


async def _path_problem(
    engine: EngineHandle, level: dict[str, CompiledField], path: tuple[str, ...]
) -> str | None:
    """Why a path leads nowhere, or ``None``."""
    if not path:
        return "name a field after doc.parent"
    *links, last = path
    for name in links:
        found = level.get(name)
        if found is None or found.type != "link" or not found.target:
            return f"{name!r} is not a link"
        level = await _shape(engine, found.target)
    shape = level.get(last)
    kind = shape.type if shape is not None else STANDARD_FIELDS.get(last)
    if kind is None:
        return f"there is no field {last!r}"
    return None if printable(kind) else f"{last!r} cannot be printed"


# -- Reading --------------------------------------------------------------------


def _typed(kind: str | None, value: Any) -> Any:
    """A JSON value as the expression language wants it."""
    if value is None or value == "":
        return None
    if kind in _NUMBERS:
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    if kind == "date":
        return date.fromisoformat(str(value)[:10])
    return value


class Reader:
    """Reads documents, their lines and links as the caller, in few queries."""

    def __init__(self, engine: EngineHandle, *, modules: frozenset[str]) -> None:
        self._engine = engine
        self._modules = modules
        self._entities: dict[str, _Entity | None] = {}
        self._language: str | None = None
        #: ``Entity.field`` the caller may not read but the template uses.
        self.hidden: set[str] = set()
        #: What was read: entity -> document ids and field names.
        self.sources: dict[str, dict[str, set[str]]] = {}

    async def entity(self, key: str) -> _Entity | None:
        """The entity as the caller sees it; ``None`` when it does not exist here."""
        if key not in self._entities:
            self._entities[key] = await self._load(key)
        return self._entities[key]

    async def _load(self, key: str) -> _Entity | None:
        if key.partition(".")[0] not in self._modules:
            return None
        engine = self._engine
        try:
            compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=engine.tenant_id, entity_key=key
            )
        except errors.NotFound:
            return None
        bundle = await permission_bundle(engine, key)
        return _Entity(
            key=key,
            fields={item.name: item for item in compiled.fields},
            readable=frozenset(
                readable_fields(
                    bundle, roles=engine.roles, entity_key=key, fields=field_levels(compiled)
                )
            ),
            title_field=compiled.title_field,
            bundle=bundle,
        )

    def _remember(self, entity: _Entity, ids: Iterable[str], names: Iterable[str]) -> None:
        source = self.sources.setdefault(entity.key, {"ids": set(), "fields": set()})
        source["ids"].update(ids)
        source["fields"].update(name for name in names if name in entity.fields)

    def _wanted(self, entity: _Entity, tree: Tree) -> list[str]:
        """The fields to ask for; the unreadable ones are noted and left out."""
        names = []
        for name in tree:
            if entity.type_of(name) is None:
                continue
            if entity.allows(name):
                names.append(name)
            else:
                self.hidden.add(f"{entity.key}.{name}")
        return names

    def _title_fields(self, entity: _Entity) -> list[str]:
        title = entity.title_field
        return ["name", *([title] if title and title != "name" and entity.allows(title) else [])]

    async def fetch(
        self, key: str, ids: Sequence[str], tree: Tree, *, also: Sequence[str] = ()
    ) -> dict[str, dict[str, Any]]:
        """The documents by id, links resolved; unreadable ones are missing."""
        entity = await self.entity(key)
        if entity is None or not ids:
            return {}
        names = self._wanted(entity, tree)
        asked = list(dict.fromkeys(["id", *self._title_fields(entity), *names, *also]))
        found: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(ids))
        for start in range(0, len(unique), _PAGE):
            condition = {"field": "id", "op": "in", "value": unique[start : start + _PAGE]}
            try:
                page = await list_documents(
                    self._engine,
                    key,
                    filters=json.dumps(condition),
                    fields=",".join(asked),
                    limit=_PAGE,
                )
            except errors.PermissionDenied:
                return {}
            found.update({str(item["id"]): item for item in page["items"]})
        self._remember(entity, found, [*names, *self._title_fields(entity)])
        await self._resolve(entity, list(found.values()), tree)
        return found

    async def titles(self, key: str, ids: Sequence[str]) -> dict[str, str]:
        """Titles by id of the documents the caller may read."""
        entity = await self.entity(key)
        found = await self.fetch(key, ids, {})
        return {} if entity is None else {k: _title(entity, v) for k, v in found.items()}

    async def _resolve(
        self, entity: _Entity, documents: Sequence[dict[str, Any]], tree: Tree
    ) -> None:
        """Replace the links the template follows with what they point to."""
        for name, below in tree.items():
            shape = entity.fields.get(name)
            if shape is None or shape.type != "link" or not shape.target:
                continue
            ids = [str(item[name]) for item in documents if item.get(name)]
            linked = await self.fetch(shape.target, ids, below)
            target = await self.entity(shape.target)
            for item in documents:
                if not item.get(name):
                    continue
                values = linked.get(str(item[name]))
                if values is None or target is None:
                    self.hidden.add(f"{entity.key}.{name}")
                    item[name] = None
                else:
                    item[name] = _Linked(_title(target, values), values)

    async def language_of(self, document: Mapping[str, Any]) -> str:
        """Language of the texts: the document's own, else company, else tenant."""
        own = document.get("language")
        if isinstance(own, str) and own.strip():
            return own.strip()
        if self._language is None:
            connection = self._engine.tx.connection
            _, company = await first_company_locale(connection, tenant_id=self._engine.tenant_id)
            tenant = await connection.fetchval(
                "SELECT default_language FROM core.tenant WHERE id = $1", self._engine.tenant_id
            )
            self._language = str(company or tenant or "en")
        return self._language

    async def rows(
        self, entity_key: str, definition: Definition, ids: Sequence[UUID]
    ) -> list[RowValues]:
        """The labels of these documents, in the given order.

        ``NotFound`` when one of them is not there for the caller and
        ``PermissionDenied`` when one may be read but not printed.
        """
        entity = await self.entity(entity_key)
        if entity is None:
            raise errors.NotFound(f"Unknown entity {entity_key!r}")
        tree = _tree(p for e in expressions_of(definition).values() for p in _paths(parse(e)))
        above = tree.pop("parent", {}) if definition.rows else tree
        documents = await self._printable_documents(entity, ids, above)
        rows = [_Row(entity, document, entity, document) for document in documents]
        if definition.rows:
            rows = await self._lines(entity, documents, definition.rows, tree)
        missing = await self._missing(entity, definition)
        evaluator = _Evaluator(definition, self._entities, self._engine, missing)
        return [
            evaluator.values(row, language=await self.language_of(row.document)) for row in rows
        ]

    async def _missing(self, entity: _Entity, definition: Definition) -> dict[str, str]:
        """Fields the template uses that are gone, by element id."""
        table = entity.fields.get(definition.rows) if definition.rows else None
        root = await self.entity(table.target) if table is not None and table.target else entity
        missing = {}
        for element_id, expression in expressions_of(definition).items():
            for path in _paths(parse(expression)):
                level: _Entity | None = root
                if definition.rows and path[0] == "parent":
                    level, path = entity, path[1:]  # noqa: PLW2901
                for name in path:
                    if level is None:
                        break  # the module of the linked document is switched off
                    if level.type_of(name) is None:
                        missing[element_id] = name
                        break
                    shape = level.fields.get(name)
                    target = shape.target if shape is not None else None
                    level = await self.entity(target) if target else None
        return missing

    async def _printable_documents(
        self, entity: _Entity, ids: Sequence[UUID], tree: Tree
    ) -> list[dict[str, Any]]:
        also = ["owner_id"]
        if "language" in entity.fields and entity.allows("language"):
            also.append("language")
        found = await self.fetch(entity.key, [str(item) for item in ids], tree, also=also)
        if any(str(item) not in found for item in ids):
            raise errors.NotFound(f"{entity.key} document not found")
        documents = [found[str(item)] for item in ids]
        if not all(may_print(self._engine, entity.bundle, entity.key, item) for item in documents):
            raise errors.PermissionDenied(f"You may not print {entity.key} documents")
        return documents

    async def _lines(
        self, entity: _Entity, documents: Sequence[dict[str, Any]], table: str, tree: Tree
    ) -> list[_Row]:
        """The rows of a table of the documents, stripped to what the caller may read."""
        shape = entity.fields.get(table)
        child = await self.entity(shape.target) if shape is not None and shape.target else None
        if child is None:
            raise errors.ValidationError(f"{entity.key} has no rows called {table!r}")
        if not entity.allows(table):
            raise errors.PermissionDenied(f"You may not read the rows of {entity.key} documents")
        names = self._wanted(child, tree)
        rows = []
        for document in documents:
            full = await read_document(
                self._engine, entity.key, UUID(str(document["id"])), fields=table
            )
            for number, line in enumerate(full.get(table) or [], start=1):
                kept = {name: line.get(name) for name in ("id", *names)}
                rows.append(_Row(child, kept, entity, document, number))
        self._remember(entity, [], [table])
        self._remember(child, [], names)
        await self._resolve(child, [row.record for row in rows], tree)
        return rows


# -- Evaluation -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Row:
    """What one label is about: a document, or a line and its document."""

    entity: _Entity
    record: dict[str, Any]
    parent: _Entity
    document: dict[str, Any]
    #: Which line of the document, from 1.
    number: int = 0

    @property
    def is_line(self) -> bool:
        return self.record is not self.document


class _Evaluator:
    """Turns the values that were read into the texts of a label."""

    def __init__(
        self,
        definition: Definition,
        entities: Mapping[str, _Entity | None],
        engine: EngineHandle,
        missing: Mapping[str, str],
    ) -> None:
        self._missing = missing
        self._definition = definition
        self._entities = entities
        self._user = {"id": str(engine.user_id), "roles": list(engine.roles)}

    def values(self, row: _Row, *, language: str) -> RowValues:
        """The texts of one label, ready for the layout."""
        issues: list[Issue] = []
        values: dict[str, str] = {}
        for element in self._definition.elements:
            if isinstance(element, TextElement):
                values[element.id] = localize(element.text, language)
            elif isinstance(element, (FieldElement, BarcodeElement)):
                try:
                    values[element.id] = self._text(element, row, language)
                except ExpressionError as exc:
                    issues.append(
                        Issue("expression_failed", "error", element.id, {"message": str(exc)})
                    )
            if element.id in self._missing:
                field_name = {"field": self._missing[element.id]}
                issues.append(Issue("field_missing", "warning", element.id, field_name))
        if "" in self._missing:
            issues.append(Issue("field_missing", "warning", "", {"field": self._missing[""]}))
        title = _title(row.parent, row.document)
        if row.is_line:
            # The first text of the label tells lines apart better than a number.
            texts = (values.get(e.id) for e in self._definition.elements if e.type == "field")
            text = next((text for text in texts if text), "")
            title = f"{title} / {row.number}" + (f": {text[:_TITLE_TEXT]}" if text else "")
        return RowValues(
            document_id=UUID(str(row.document["id"])),
            row_id=UUID(str(row.record["id"])) if row.is_line else None,
            title=title,
            quantity=self._quantity(row),
            values=values,
            issues=issues,
        )

    def _text(self, element: FieldElement | BarcodeElement, row: _Row, language: str) -> str:
        value = self._evaluate(element.value, row)
        if isinstance(element, BarcodeElement):
            return _plain_text(value)
        entity, name = self._field_of(element.value, row)
        # One character more than fits, so the layout sees that there was more.
        # Never done to a barcode: it would hold another value.
        text = _display_text(value, entity, name, language)[: MAX_CHARACTERS + 1]
        if not text:
            return ""
        return localize(element.prefix, language) + text + localize(element.suffix, language)

    def _quantity(self, row: _Row) -> int:
        """The suggested number of copies, rounded up and within the limit."""
        if not self._definition.quantity:
            return 1
        try:
            wanted = self._evaluate(self._definition.quantity, row)
        except ExpressionError:
            return 1
        if not isinstance(wanted, Decimal) or wanted <= 0:
            return 1
        return min(int(wanted.to_integral_value(rounding=ROUND_CEILING)), MAX_COPIES)

    def _evaluate(self, expression: str, row: _Row) -> Any:
        tree = _tree(_paths(parse(expression)))
        above = tree.pop("parent", None) if row.is_line else None
        context = self._context(row.entity, row.record, tree)
        if above is not None:
            context["parent"] = self._context(row.parent, row.document, above)
        return evaluate(expression, {"doc": context, "user": self._user})

    def _context(self, entity: _Entity, record: Mapping[str, Any], tree: Tree) -> dict[str, Any]:
        """The record as the expression sees it; a link shows its title."""
        out: dict[str, Any] = {}
        for name, below in tree.items():
            value = record.get(name)
            if isinstance(value, _Linked):
                target = self._target(entity, name)
                if below and target is not None:
                    out[name] = self._context(target, value.values, below)
                else:
                    out[name] = value.title
            else:
                out[name] = _typed(entity.type_of(name), value)
        return out

    def _target(self, entity: _Entity, link: str) -> _Entity | None:
        shape = entity.fields.get(link)
        return self._entities.get(shape.target) if shape is not None and shape.target else None

    def _field_of(self, expression: str, row: _Row) -> tuple[_Entity, str]:
        """The field a plain path ends at, whose type decides the format."""
        node = parse(expression)
        if not isinstance(node, PathNode) or node.segments[0] != "doc":
            return row.entity, ""
        path, entity = node.segments[1:], row.entity
        if row.is_line and path[0] == "parent":
            path, entity = path[1:], row.parent
        for name in path[:-1]:
            target = self._target(entity, name)
            if target is None:
                return entity, ""
            entity = target
        return entity, path[-1]


# -- Text -----------------------------------------------------------------------


def _number_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _plain_text(value: Any) -> str:
    """A value for a machine: ISO dates, point as decimal separator."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Decimal):
        return _number_text(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return ", ".join(_plain_text(item) for item in value)
    return str(value)


def _display_text(value: Any, entity: _Entity, name: str, language: str) -> str:
    """A value for a person, in the language of the label."""
    kind = entity.type_of(name)
    if isinstance(value, bool):
        key = "labels.value.yes" if value else "labels.value.no"
        return module_translate("labels", key, language=language, default="Yes" if value else "No")
    if isinstance(value, Decimal):
        separator = format_number(Decimal("0.5"), locale=language)[1]
        return _number_text(value).replace(".", separator)
    if isinstance(value, date):
        return format_date(value, locale=language)
    if kind == "datetime" and isinstance(value, str):
        return format_datetime(value, locale=language)
    if kind in ("select", "multi_select") and value:
        catalogs = label_catalogs(entity.key, language)
        choices = value if isinstance(value, list) else [value]
        return ", ".join(
            resolve_label(
                label_path_for_option(entity.key, name, str(choice)),
                str(choice),
                language=language,
                catalogs=catalogs,
            )
            for choice in choices
        )
    return _plain_text(value)


# -- Download check -------------------------------------------------------------


async def still_readable(
    engine: EngineHandle,
    *,
    modules: frozenset[str],
    entity_key: str,
    sources: Mapping[str, Mapping[str, Sequence[str]]],
) -> bool:
    """Whether the caller may still read everything a finished file shows.

    Checks the fields and every document again, and ``print`` on the printed
    documents: a right taken away after printing also closes the file.
    """
    reader = Reader(engine, modules=modules)
    for key, source in sources.items():
        entity = await reader.entity(key)
        if entity is None:
            return False
        if any(not entity.allows(name) for name in source["fields"]):
            return False
        ids = list(source["ids"])
        found = await reader.fetch(key, ids, {}, also=["owner_id"])
        if len(found) < len(set(ids)):
            return False
        if key == entity_key and not all(
            may_print(engine, entity.bundle, key, document) for document in found.values()
        ):
            return False
    return True
