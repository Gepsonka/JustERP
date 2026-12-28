"""Column mapping and cell coercion for imports (issues #52, #223).

The preview suggests a mapping (header matched by the field's **label** in
the caller's language, its English label or its **name**, case-insensitively);
the user confirms it before the run. Every mapped cell is coerced to
the Python type the write path expects (:func:`python_type_for`), so the engine
sees exactly what an API call would carry — hooks and validation then run
unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from erp_core.i18n import module_translate
from erp_core.sdk.written import orders_of, signs_of
from erp_core.time_zones import localize

from erp_import_export.cells import (
    DATE_TYPES,
    NUMBER_TYPES,
    Cell,
    Doubtful,
    Writing,
    as_text,
    read_as_date,
    read_as_datetime,
    read_as_number,
    read_as_time,
)

_TEXT_TYPES: frozenset[str] = frozenset(
    {"data", "text", "long_text", "rich_text", "attachment", "image"}
)

_TRUE_WORDS: frozenset[str] = frozenset({"true", "1", "yes", "y", "x"})
_FALSE_WORDS: frozenset[str] = frozenset({"false", "0", "no", "n", ""})


def _normalize(header: str) -> str:
    """Lowercase, strip, and drop spaces/underscores/hyphens for matching."""
    return "".join(char for char in header.strip().lower() if char not in (" ", "_", "-"))


def suggest_mapping(columns: list[str], fields: list[dict[str, Any]]) -> dict[str, str | None]:
    """Suggest ``{column: field_name}`` by label, then ``source_label``, then name.

    Matching is case-insensitive and ignores spaces, underscores and
    hyphens, so ``"Phone Number"`` finds a field labelled ``Phone number``
    and ``"widget_name"`` finds the ``widget_name`` field. A column that
    matches nothing maps to ``None`` (the wizard shows it as unmapped).
    Labels win over names: a label match is the author's human wording. The
    English ``source_label`` counts too, for files made in another language.
    """
    known: dict[str, str] = {}
    for key in ("name", "source_label", "label"):
        known.update({_normalize(str(field.get(key, ""))): field["name"] for field in fields})
    # An export has the names as its headings. One of them can be the label of another field.
    names = {field["name"] for field in fields}
    exact = names.intersection(columns)
    return {
        column: column
        if column in exact
        else (found if (found := known.get(_normalize(column))) not in exact else None)
        for column in columns
    }


def _select_choices(options: Any) -> list[str] | None:
    if not isinstance(options, dict):
        return None
    choices = options.get("choices", options.get("options"))
    if isinstance(choices, list) and choices and all(isinstance(item, str) for item in choices):
        return [item for item in choices if isinstance(item, str)]
    return None


@dataclass(frozen=True, slots=True)
class Reader:
    """Whose file it is: what their screens call things, and the language of the messages."""

    language: str = "en"
    #: Field name to label.
    labels: Mapping[str, str] = field(default_factory=dict)
    #: Select field to ``{stored value: label}``.
    choices: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: How they write numbers and dates.
    writing: Writing = field(default_factory=Writing)
    #: Whether commas stand between the cells, so that a value with a comma needs quotes.
    comma_separated: bool = False

    def say(self, key: str, **values: str) -> str:
        """A text of this module."""
        return module_translate("import_export", key, language=self.language, args=values)

    def words(self, key: str) -> frozenset[str]:
        """The words of a text with a comma between them."""
        return frozenset(word.strip() for word in self.say(key).split(","))

    def named(self, problem: Mapping[str, str]) -> dict[str, str]:
        """``problem`` with the field's label in front: a message is often shown alone."""
        name = problem.get("field", "")
        message = problem["message"]
        return {
            "field": name,
            "message": f"{self.labels.get(name, name)}: {message}" if name else message,
        }


def coerce_value(column: Mapping[str, Any], cell: Cell | None, reader: Reader) -> Any:
    """Coerce one cell to the write-path type, or raise ``ValueError``.

    ``None`` (an empty cell) stays ``None`` — required checks belong to
    the engine, which reports them exactly like an API call. Link fields
    accept UUID strings only; name-based link resolution is out of scope
    for v1 (see the module-author note in the docs). The error is a message
    for the reader, without the name of the field.
    """
    if cell is None:
        return None
    text = as_text(cell)
    if isinstance(cell, Doubtful):
        message = reader.say("import_export.cell.doubtful", value=text)
        raise ValueError(message)  # noqa: TRY004 a refusal of the cell, as below
    kind = str(column.get("type", "data"))
    if kind in _TEXT_TYPES:
        return text
    if kind == "check":
        return _yes_or_no(text, reader)
    if kind == "select":
        return _choice(column, text, reader)
    read = _READERS.get(kind)
    if read is None:  # table, computed and future types are not importable cell-wise.
        raise ValueError(reader.say("import_export.cell.unsupported"))
    try:
        return read(cell, reader.writing)
    except ValueError as exc:
        raise ValueError(_refusal(kind, cell, text, reader)) from exc


def _json(cell: Cell, *, only_texts: bool) -> list[Any] | dict[str, Any]:
    """A list or an object, as exports write it."""
    found = json.loads(as_text(cell))
    if not isinstance(found, list if only_texts else list | dict):
        raise ValueError("not a list")  # noqa: TRY004 the caller has one kind of refusal
    if only_texts and not all(isinstance(item, str) for item in found):
        raise ValueError("not a list of texts")
    return found


def _number_as(kind: str) -> Callable[[Cell, Writing], Any]:
    return lambda cell, writing: read_as_number(kind, cell, writing.decimal_sign)


#: Field type to what reads a cell for it, by the way the file is written.
_READERS: Final[Mapping[str, Callable[[Cell, Writing], Any]]] = {
    **{kind: _number_as(kind) for kind in NUMBER_TYPES},
    "date": lambda cell, writing: read_as_date(cell, writing.date_order),
    # Without an offset it is a time of whoever imports.
    "datetime": lambda cell, writing: localize(read_as_datetime(cell, writing.date_order)),
    "time": lambda cell, _: read_as_time(cell),
    **dict.fromkeys(("link", "dynamic_link"), lambda cell, _: UUID(as_text(cell).strip())),
    "multi_select": lambda cell, _: _json(cell, only_texts=True),
    "json": lambda cell, _: _json(cell, only_texts=False),
}

_NUMBER_EXAMPLES: Final = {",": "1234,56", ".": "1234.56", None: "1234.56"}
_PERCENT_EXAMPLES: Final = {",": "27,5", ".": "27.5", None: "27.5"}
_DATE_EXAMPLES: Final = {
    "ymd": "2026-01-31",
    "dmy": "31.01.2026",
    "mdy": "01/31/2026",
    None: "2026-01-31",
}


def _refusal(kind: str, cell: Cell, text: str, reader: Reader) -> str:
    """What is wrong with a cell that can't be read for a field of type ``kind``."""
    sign, order = reader.writing.decimal_sign, reader.writing.date_order
    if isinstance(cell, str) and (
        (kind in NUMBER_TYPES and sign is None and signs_of(text))
        or (kind in DATE_TYPES and order is None and orders_of(text))
    ):
        what = "number" if kind in NUMBER_TYPES else "date"
        return reader.say(f"import_export.cell.unsaid_{what}", value=text)
    message = _MESSAGES.get(kind, kind)
    numbers = _PERCENT_EXAMPLES if kind == "percent" else _NUMBER_EXAMPLES
    example = _DATE_EXAMPLES[order] if kind in DATE_TYPES else numbers[sign]
    return reader.say(f"import_export.cell.{message}", value=text, example=example)


#: The types that share the message of another one.
_MESSAGES: Final = {
    **dict.fromkeys(("currency", "quantity"), "decimal"),
    "dynamic_link": "link",
}


def _yes_or_no(text: str, reader: Reader) -> bool:
    """The English words, which exports have, and the ones of the reader's language."""
    word = text.strip().lower()
    if word in _TRUE_WORDS or word in reader.words("import_export.cell.yes"):
        return True
    if word in _FALSE_WORDS or word in reader.words("import_export.cell.no"):
        return False
    raise ValueError(reader.say("import_export.cell.check", value=text))


def _choice(column: Mapping[str, Any], text: str, reader: Reader) -> str:
    """The stored value for ``text``: that value itself, as in an export, or its label."""
    choices = _select_choices(column.get("options"))
    if choices is None:
        return text
    labels = reader.choices.get(str(column.get("name", "")), {})
    word = text.strip().casefold()
    for named in (choices, [labels.get(choice, choice) for choice in choices]):
        for choice, name in zip(choices, named, strict=True):
            if name.casefold() == word:
                return choice
    offered = ", ".join(labels.get(choice, choice) for choice in choices)
    raise ValueError(reader.say("import_export.cell.select", choices=offered, value=text))


def build_values(
    mapping: Mapping[str, str | None],
    columns: Sequence[str],
    cells: Sequence[Cell | None],
    fields_by_name: Mapping[str, dict[str, Any]],
    reader: Reader,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Apply the mapping to one row: coerced values plus cell errors.

    Unmapped columns are ignored (the wizard shows them, the run skips
    them). Coercion failures are collected per field, never raised, so
    one bad cell does not hide the next. They are messages for ``reader``.
    A row with more cells than the heading is not read at all: nobody knows
    which of its cells belong together.

    An empty cell is left out, so an update keeps the stored value: files are
    full of blank cells that nobody meant as "empty this field".
    """
    if len(cells) > len(columns):  # An unquoted 1,5 in a CSV with commas is two cells.
        key = "too_many_commas" if reader.comma_separated else "too_many"
        too_many = reader.say(
            f"import_export.cell.{key}", count=str(len(cells)), columns=str(len(columns))
        )
        return {}, [{"field": "", "message": too_many}]
    values: dict[str, Any] = {}
    errors: list[dict[str, str]] = []
    for index, column in enumerate(columns):
        target = mapping.get(column)
        if not target:
            continue
        known = fields_by_name.get(target)
        if known is None:  # pragma: no cover - routes validate the mapping
            errors.append({"field": column, "message": f"unknown field {target!r}"})
            continue
        cell = cells[index] if index < len(cells) else None
        try:
            coerced = coerce_value(known, cell, reader)
        except ValueError as exc:
            errors.append(reader.named({"field": target, "message": str(exc)}))
            continue
        if coerced is not None:
            values[target] = coerced
    return values, errors
