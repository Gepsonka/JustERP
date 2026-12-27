"""From a definition back to Python (ADR 0015).

:func:`python_source` writes the file that a person would write: options that
say what is derived anyway are left out, and the layout is the one of ``ruff
format``, so the file needs no pass of a formatter. The converter of the YAML
files uses it, and so does the export of a definition made in the app.
"""

from __future__ import annotations

import json
import keyword
import re
import textwrap
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, get_type_hints

from erp_core.definitions.classes import attribute_name
from erp_core.definitions.column import COLUMN_TYPES
from erp_core.definitions.entity import Entity, EntityDefinition, derived_entity_label
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.fields import FIELD_TYPES, derived_label
from erp_core.definitions.loader import read_source
from erp_core.definitions.model import Definition
from erp_core.definitions.options import Ledger, LineOf, Naming, Stored, Tree
from erp_core.definitions.patch import EntityPatch, EntityPatchDefinition
from erp_core.definitions.table import Table, TableDefinition

__all__ = ["Note", "Notes", "python_source"]

_WIDTH: Final = 100
_INDENT: Final = "    "
#: What says the same when it is empty as when it is not there.
_MAY_BE_EMPTY: Final = frozenset({"options", "checks", "indexes", "internal_columns"})

#: The order of the options in a class body.
_ENTITY_OPTIONS: Final = (
    *("table", "module", "label", "description", "singleton", "is_child", "submittable"),
    *("people_only", "track_changes", "attachments", "naming", "title_field", "search_fields"),
    *("ledger", "tree"),
)
_TABLE_OPTIONS: Final = ("table", "description", "document", "primary_key")
#: The order of the keyword arguments of a field or column: what it is, how it
#: behaves, where it shows, how it is stored, and the longest texts last.
_ARGUMENTS: Final = (
    *("label", "required", "default", "unique", "read_only", "server_default", "allow_on_submit"),
    *("in_list_view", "in_filter", "in_grid", "width", "max_length", "currency_field"),
    *("company_currency", "unit_price", "entity_field", "on_delete", "line_of", "depends_on"),
    *("permlevel", "personal_data", "ignore_user_permissions", "storage", "column"),
    *("choices", "description", "help"),
)
#: A word of a Python string with the space before it. An escape is never cut, and
#: a line break ends the word.
_WORD: Final = re.compile(r" ?(?:\\[^n]|[^ \\])*(?:\\n)?")
#: The class that writes a block of options.
_BLOCKS: Final[dict[str, type]] = {
    "naming": Naming,
    "ledger": Ledger,
    "tree": Tree,
    "column": Stored,
    "line_of": LineOf,
}


@dataclass(frozen=True, slots=True)
class Note:
    """Comments on a part of a definition."""

    #: Whole lines above it.
    above: tuple[str, ...] = ()
    #: One that follows on the same line; it moves above where there is no room.
    after: str = ""


#: Comments by the place in the data they belong to: ``("fields", "status")``,
#: ``("checks", "ck_task_dates")`` or ``("indexes",)``. ``()`` is the definition itself.
type Notes = Mapping[tuple[str, ...], Note]


def python_source(definition: Definition, *, name: str = "", notes: Notes | None = None) -> str:
    """The Python file for ``definition``.

    ``name`` is the name of the class of a table or a patch, which their data
    does not have. The class of an entity is called like the entity.

    The file is read back before anybody gets it. Raises :class:`DefinitionError`
    when that does not give the same definition, and for a ``name`` that is none.
    """
    data = definition.to_json()
    if isinstance(definition, EntityDefinition):
        writer = _Writer(data["entity"], notes or {})
        lines = writer.entity(data)
    elif isinstance(definition, TableDefinition):
        writer = _Writer(_class_name(name, _camel(data["table"].partition(".")[2])), notes or {})
        lines = writer.table(data)
    elif isinstance(definition, EntityPatchDefinition):
        patch_name = _class_name(name, f"{data['target'].partition('.')[2]}Patch")
        writer = _Writer(patch_name, notes or {})
        lines = writer.patch(data)
    else:
        raise TypeError(f"no source for a {type(definition).__name__}")
    source = "\n".join([*_import_lines(writer.used), "", "", *lines, ""])
    if _without_empty(read_source(source).to_json()) != _without_empty(data):
        raise DefinitionError(f"{definition.key}: cannot be written as Python without a change")
    return source


def _without_empty(data: Mapping[str, Any]) -> dict[str, Any]:
    """The data without lists and blocks that say nothing, which a person would not write."""
    lists = {"fields", "columns", "internal_columns", "add_fields", "modify_fields"}
    kept = {
        key: [_without_empty(part) for part in value] if key in lists else value
        for key, value in data.items()
    }
    return {key: value for key, value in kept.items() if key not in _MAY_BE_EMPTY or value}


def _class_name(given: str, derived: str) -> str:
    """The name of a class: the ``given`` one, or a valid one from ``derived``."""
    if given and (not given.isidentifier() or keyword.iskeyword(given) or given[0] == "_"):
        raise DefinitionError(f"{given!r} cannot be the name of a class")
    if derived.isidentifier() and not keyword.iskeyword(derived) and derived[0] != "_":
        return given or derived
    return given or f"Table{derived}"


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_"))


def _import_lines(names: Mapping[str, str]) -> list[str]:
    """The imports as isort orders them: classes, then functions and modules, then new names."""
    ordered = sorted(names, key=lambda name: (name[0].islower(), name))
    plain = [name for name in ordered if names[name] == name]
    renamed = [
        f"from erp_core.definitions import {name} as {names[name]}"
        for name in ordered
        if names[name] != name
    ]
    line = f"from erp_core.definitions import {', '.join(plain)}"
    if not plain:
        return renamed
    if len(line) <= _WIDTH:
        return [line, *renamed]
    listed = [f"{_INDENT}{name}," for name in plain]
    return ["from erp_core.definitions import (", *listed, ")", *renamed]


# -- Expressions ---------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Item:
    """One entry between brackets: ``key=value``, ``"key": value`` or a value."""

    value: _Expression
    key: str = ""
    note: Note = field(default_factory=Note)


@dataclass(frozen=True, slots=True)
class _Group:
    """Something in brackets."""

    opening: str
    items: tuple[_Item, ...]
    closing: str


type _Expression = str | _Group


def _call(name: str, items: Iterable[_Item]) -> _Group:
    return _Group(f"{name}(", tuple(items), ")")


def _literal(value: object) -> _Expression:
    """Plain data as Python."""
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, dict):
        entries = (_Item(_literal(entry), f"{_string(key)}: ") for key, entry in value.items())
        return _Group("{", tuple(entries), "}")
    if isinstance(value, list):
        return _Group("[", tuple(_Item(_literal(entry)) for entry in value), "]")
    return repr(value)


def _string(text: str) -> str:
    """A string in the quotes that need fewer escapes, double ones if equal."""
    quote = "'" if text.count('"') > text.count("'") else '"'
    # JSON escapes what Python would, except for the kind of quotes.
    body = json.dumps(text, ensure_ascii=False)[1:-1].replace('\\"', '"')
    return f"{quote}{body.replace(quote, chr(92) + quote)}{quote}"


def _flat(expression: _Expression) -> str | None:
    """The expression on one line; ``None`` when comments are in the way."""
    if isinstance(expression, str):
        return expression
    parts = []
    for item in expression.items:
        text = _flat(item.value)
        if text is None or item.note != Note():
            return None
        parts.append(f"{item.key}{text}")
    return f"{expression.opening}{', '.join(parts)}{expression.closing}"


def _layout(start: str, expression: _Expression, end: str, indent: str) -> list[str]:
    """``start``, the expression and ``end``, over as many lines as it takes."""
    flat = _flat(expression)
    if flat is not None and len(indent) + len(start) + len(flat) + len(end) <= _WIDTH:
        return [f"{indent}{start}{flat}{end}"]
    if isinstance(expression, str):
        return _long_string(start, expression, end, indent)
    if not expression.items:
        return [f"{indent}{start}{expression.opening}{expression.closing}{end}"]
    lines = [f"{indent}{start}{expression.opening}"]
    for item in expression.items:
        inner = _layout(item.key, item.value, ",", indent + _INDENT)
        lines += _with_note(item.note, inner, indent + _INDENT)
    return [*lines, f"{indent}{expression.closing}{end}"]


def _long_string(start: str, text: str, end: str, indent: str) -> list[str]:
    """A string that is too long for its line, cut after its line breaks and between words."""
    quote, body = text[0], text[1:-1]
    if quote not in "\"'" or " " not in body:
        return [f"{indent}{start}{text}{end}"]
    room = _WIDTH - len(indent) - len(_INDENT) - 2
    pieces = [""]
    for word in filter(None, re.findall(_WORD, body)):
        if pieces[-1] and (pieces[-1].endswith("\\n") or len(pieces[-1]) + len(word) > room):
            pieces.append("")
        pieces[-1] += word
    if len(pieces) == 1:
        return [f"{indent}{start}(", f"{indent}{_INDENT}{text}", f"{indent}){end}"]
    inner = [f"{indent}{_INDENT}{quote}{piece}{quote}" for piece in pieces]
    return [f"{indent}{start}(", *inner, f"{indent}){end}"]


def _with_note(note: Note, lines: list[str], indent: str) -> list[str]:
    above = list(note.above)
    if note.after:
        if (
            len(lines) == 1
            and len(note.after.splitlines()) == 1
            and len(lines[0]) + len(note.after) + 4 <= _WIDTH
        ):
            lines = [f"{lines[0]}  # {note.after}"]
        else:
            above.append(note.after)
    return [*_comment(above, indent), *lines]


def _comment(texts: Sequence[str], indent: str) -> list[str]:
    room = _WIDTH - len(indent) - 2
    # A line break would end the comment, and what follows would be code.
    texts = [line for text in texts for line in text.splitlines() or [""]]
    if any(len(text) > room for text in texts):
        texts = textwrap.wrap(" ".join(texts), room, break_long_words=False)
    return [f"{indent}# {text}".rstrip() for text in texts]


# -- Classes -------------------------------------------------------------------
class _Writer:
    """Writes one class and remembers what it has to import."""

    def __init__(self, name: str, notes: Notes) -> None:
        #: Imported names, and what the file calls them.
        self.used: dict[str, str] = {}
        self._name = name
        self._notes = notes

    def _use(self, name: str) -> str:
        """Import ``name``; another one stands for it where the class itself is called so."""
        self.used[name] = f"{name}Type" if name == self._name else name
        return self.used[name]

    def entity(self, data: Mapping[str, Any]) -> list[str]:
        derived = {
            "label": derived_entity_label(data["entity"]),
            "module": data["table"].partition(".")[0],
        }
        options = {key: value for key, value in data.items() if derived.get(key) != value}
        return self._class(
            "Entity",
            _docstring(self._note(()).above),
            [
                self._options(options, _ENTITY_OPTIONS),
                self._parts("fields", data, Entity),
                self._parts("internal_columns", data, Entity),
                *self._constraints(data),
            ],
        )

    def table(self, data: Mapping[str, Any]) -> list[str]:
        # The first paragraph of the docstring says the same as `description`.
        summary = _summary(data["description"])
        options = {key: value for key, value in data.items() if key != "description" or not summary}
        lines = self._class(
            "Table",
            summary,
            [
                self._options(options, _TABLE_OPTIONS),
                self._parts("columns", data, Table),
                *self._constraints(data),
            ],
        )
        return [*_comment(self._note(()).above, ""), *lines]

    def patch(self, data: Mapping[str, Any]) -> list[str]:
        return self._class(
            "EntityPatch",
            _docstring(self._note(()).above),
            [
                self._options(data, ("target",)),
                self._parts("add_fields", data, EntityPatch),
                self._parts("modify_fields", data, EntityPatch),
            ],
        )

    def _class(self, base: str, docstring: list[str], blocks: Iterable[list[str]]) -> list[str]:
        lines = [f"class {self._name}({self._use(base)}):"]
        for block in (docstring, *blocks):
            if block:
                lines += [*([""] if len(lines) > 1 else []), *block]
        return lines

    def _note(self, path: tuple[str, ...]) -> Note:
        return self._notes.get(path, Note())

    def _statement(self, name: str, value: _Expression, note: Note) -> list[str]:
        return _with_note(note, _layout(f"{name} = ", value, "", _INDENT), _INDENT)

    def _options(self, data: Mapping[str, Any], order: Sequence[str]) -> list[str]:
        """One assignment for each option that the data has."""
        lines: list[str] = []
        for key in order:
            if key in data:
                lines += self._statement(key, self._value(key, data[key]), self._note((key,)))
        return lines

    def _value(self, key: str, value: Any) -> _Expression:
        """The value of an option: a block has a name, everything else is plain."""
        if key not in _BLOCKS:
            return _literal(value)
        block = _BLOCKS[key]
        name = self._use(block.__name__)
        given = [part for part in get_type_hints(block) if part in value]
        return _call(name, (_Item(_literal(value[part]), f"{part}=") for part in given))

    def _parts(self, key: str, data: Mapping[str, Any], owner: type) -> list[str]:
        """The fields or columns under ``key``, with a blank line before the commented ones."""
        lines = _comment(self._note((key,)).above, _INDENT)
        for index, part in enumerate(data.get(key, [])):
            note = self._note((key, part["name"]))
            statement = self._statement(
                attribute_name(part["name"], owner), self._part(key, part), note
            )
            if index and note.above:
                lines.append("")
            lines += statement
        return lines

    def _part(self, key: str, data: Mapping[str, Any]) -> _Expression:
        """A field, a column or a change."""
        values = {name: value for name, value in data.items() if name not in {"name", "type"}}
        values |= values.pop("options", {})
        if key == "modify_fields":
            return _call(self._use("Change"), self._arguments(values))
        is_field = key in {"fields", "add_fields"}
        kind = (FIELD_TYPES if is_field else COLUMN_TYPES)[data["type"]].__name__
        name = self._use(kind) if is_field else f"{self._use('column')}.{kind}"
        if is_field:
            if "label" not in values:
                values["label"] = None
            elif values["label"] == derived_label(data["name"]):
                del values["label"]
        given = [values.pop("target")] if "target" in values else values.pop("choices", [])
        positional = [_Item(_literal(value)) for value in given]
        return _call(name, [*positional, *self._arguments(values)])

    def _arguments(self, values: Mapping[str, Any]) -> Iterator[_Item]:
        for name in sorted(values, key=_ARGUMENTS.index):
            yield _Item(self._value(name, values[name]), f"{name}=")

    def _constraints(self, data: Mapping[str, Any]) -> Iterator[list[str]]:
        if checks := data.get("checks"):
            entries = (
                _Item(
                    _string(check["expression"]),
                    f"{_string(check['name'])}: ",
                    self._note(("checks", check["name"])),
                )
                for check in checks
            )
            yield self._block("checks", _Group("{", tuple(entries), "}"))
        if indexes := data.get("indexes"):
            items = (
                _Item(self._index(index), note=self._note(("indexes", index["name"])))
                for index in indexes
            )
            yield self._block("indexes", _Group("[", tuple(items), "]"))

    def _block(self, key: str, value: _Group) -> list[str]:
        return self._statement(key, value, self._note((key,)))

    def _index(self, data: Mapping[str, Any]) -> _Expression:
        options = (
            _Item(_literal(data[key]), f"{key}=") for key in ("unique", "where") if key in data
        )
        columns = (_Item(self._index_part(part)) for part in data["columns"])
        return _call(self._use("Index"), [_Item(_string(data["name"])), *columns, *options])

    def _index_part(self, part: str | dict[str, Any]) -> _Expression:
        """A column by name, or one of the two helpers when they say all of it."""
        if isinstance(part, dict):
            for helper, key, rest in (
                ("descending", "column", {"descending": True}),
                ("expression", "expression", {}),
            ):
                if key in part and {**part} == {key: part[key], **rest}:
                    return _call(self._use(helper), [_Item(_string(part[key]))])
        return _literal(part)


def _docstring(lines: Sequence[str]) -> list[str]:
    """The docstring with these lines."""
    if not lines:
        return []
    whole = "\n".join(lines).replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    text = whole.splitlines()
    if len(text) == 1 and len(text[0]) + 10 <= _WIDTH and not text[0].endswith('"'):
        return [f'{_INDENT}"""{text[0]}"""']
    body = [f"{_INDENT}{line}".rstrip() for line in text[1:]]
    return [f'{_INDENT}"""{text[0]}', *body, f'{_INDENT}"""']


def _summary(description: str) -> list[str]:
    """The docstring that reads as ``description``; empty when none does."""
    plain = " ".join(description.split()) == description and not description.endswith(".")
    if not plain:
        return []
    if len(description) + 11 <= _WIDTH:
        return _docstring([f"{description}."])
    room = _WIDTH - 7
    return _docstring(
        textwrap.wrap(f"{description}.", room, break_on_hyphens=False, break_long_words=False)
    )
