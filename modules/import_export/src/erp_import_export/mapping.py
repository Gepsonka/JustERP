"""Column mapping and cell coercion for imports (issues #52, #223).

The preview suggests a mapping (header matched by the field's **label** in
the caller's language, its English label or its **name**, case-insensitively);
the user confirms it before the run. Every mapped cell is coerced from text to
the Python type the write path expects (:func:`python_type_for`), so the engine
sees exactly what an API call would carry — hooks and validation then run
unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from erp_core.i18n import module_translate
from erp_core.time_zones import read_moment

_TEXT_TYPES: frozenset[str] = frozenset(
    {"data", "text", "long_text", "rich_text", "attachment", "image"}
)
_DECIMAL_TYPES: frozenset[str] = frozenset({"decimal", "currency", "percent", "quantity"})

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
    return {column: known.get(_normalize(column)) for column in columns}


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


def coerce_value(column: Mapping[str, Any], text: str | None, reader: Reader) -> Any:
    """Coerce one cell of text to the write-path type, or raise ``ValueError``.

    ``None`` (an empty cell) stays ``None`` — required checks belong to
    the engine, which reports them exactly like an API call. Link fields
    accept UUID strings only; name-based link resolution is out of scope
    for v1 (see the module-author note in the docs). The error is a message
    for the reader, without the name of the field.
    """
    if text is None:
        return None
    kind = str(column.get("type", "data"))
    if kind in _TEXT_TYPES or kind in ("multi_select", "json"):
        return text
    if kind == "check":
        return _yes_or_no(text, reader)
    if kind == "select":
        return _choice(column, text, reader)
    read = _PARSERS.get(kind)
    if read is None:  # table, computed and future types are not importable cell-wise.
        raise ValueError(reader.say("import_export.cell.unsupported"))
    parse, message = read
    try:
        return parse(text.strip())
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(reader.say(message, value=text)) from exc


def _day(text: str) -> date:
    """A date, or the day of a point in time."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return datetime.fromisoformat(text).date()


def _number(text: str) -> Decimal:
    return Decimal(text.replace(" ", "").replace(",", ""))


#: Field type to what reads its text, and what is said about a text it can't read.
_PARSERS: Final[Mapping[str, tuple[Callable[[str], Any], str]]] = {
    "int": (lambda text: int(text.replace(" ", "")), "import_export.cell.int"),
    **dict.fromkeys(_DECIMAL_TYPES, (_number, "import_export.cell.decimal")),
    "date": (_day, "import_export.cell.date"),
    "datetime": (read_moment, "import_export.cell.datetime"),
    "time": (time.fromisoformat, "import_export.cell.time"),
    **dict.fromkeys(("link", "dynamic_link"), (UUID, "import_export.cell.link")),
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
    mapping: dict[str, str | None],
    columns: list[str],
    cells: list[str | None],
    fields_by_name: dict[str, dict[str, Any]],
    reader: Reader,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Apply the mapping to one row: coerced values plus cell errors.

    Unmapped columns are ignored (the wizard shows them, the run skips
    them). Coercion failures are collected per field, never raised, so
    one bad cell does not hide the next. They are messages for ``reader``.

    An empty cell is left out, so an update keeps the stored value: files are
    full of blank cells that nobody meant as "empty this field".
    """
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
