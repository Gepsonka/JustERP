"""Column mapping and cell coercion for imports (issues #52, #223).

The preview suggests a mapping (header matched by the field's **label** in
the caller's language, its English label or its **name**, case-insensitively);
the user confirms it before the run. Every mapped cell is coerced from text to
the Python type the write path expects (:func:`python_type_for`), so the engine
sees exactly what an API call would carry — hooks and validation then run
unchanged.
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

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


def coerce_value(field: dict[str, Any], text: str | None) -> Any:
    """Coerce one cell of text to the write-path type, or raise ``ValueError``.

    ``None`` (an empty cell) stays ``None`` — required checks belong to
    the engine, which reports them exactly like an API call. Link fields
    accept UUID strings only; name-based link resolution is out of scope
    for v1 (see the module-author note in the docs).
    """
    if text is None:
        return None
    kind = str(field.get("type", "data"))
    name = str(field.get("name", "value"))
    if kind in _TEXT_TYPES or kind in ("multi_select", "json"):
        return text
    if kind == "int":
        try:
            return int(text.strip().replace(" ", ""))
        except ValueError as exc:
            raise ValueError(f"{name!r} must be a whole number, got {text!r}") from exc
    if kind in _DECIMAL_TYPES:
        try:
            return Decimal(text.strip().replace(" ", "").replace(",", ""))
        except InvalidOperation as exc:
            raise ValueError(f"{name!r} must be a number, got {text!r}") from exc
    if kind == "check":
        word = text.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
        raise ValueError(f"{name!r} must be a yes/no value (true/false, yes/no, 1/0), got {text!r}")
    if kind == "date":
        try:
            return date.fromisoformat(text.strip())
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.strip()).date()
        except ValueError as exc:
            raise ValueError(f"{name!r} must be a date (YYYY-MM-DD), got {text!r}") from exc
    if kind == "datetime":
        try:
            return read_moment(text)
        except ValueError as exc:
            raise ValueError(
                f"{name!r} must be a datetime (YYYY-MM-DD HH:MM:SS), got {text!r}"
            ) from exc
    if kind == "time":
        try:
            return time.fromisoformat(text.strip())
        except ValueError as exc:
            raise ValueError(f"{name!r} must be a time (HH:MM:SS), got {text!r}") from exc
    if kind == "select":
        choices = _select_choices(field.get("options"))
        if choices is None:
            return text
        for choice in choices:
            if choice.lower() == text.strip().lower():
                return choice
        raise ValueError(f"{name!r} must be one of {', '.join(choices)}, got {text!r}")
    if kind in ("link", "dynamic_link"):
        try:
            return UUID(text.strip())
        except ValueError as exc:
            raise ValueError(f"{name!r} must be a document UUID, got {text!r}") from exc
    # table, attachment, computed and future types are not importable cell-wise.
    raise ValueError(f"{name!r} (type {kind}) cannot be imported from a spreadsheet cell")


def build_values(
    mapping: dict[str, str | None],
    columns: list[str],
    cells: list[str | None],
    fields_by_name: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Apply the mapping to one row: coerced values plus cell errors.

    Unmapped columns are ignored (the wizard shows them, the run skips
    them). Coercion failures are collected per field, never raised, so
    one bad cell does not hide the next.

    An empty cell is left out, so an update keeps the stored value: files are
    full of blank cells that nobody meant as "empty this field".
    """
    values: dict[str, Any] = {}
    errors: list[dict[str, str]] = []
    for index, column in enumerate(columns):
        target = mapping.get(column)
        if not target:
            continue
        field = fields_by_name.get(target)
        if field is None:  # pragma: no cover - routes validate the mapping
            errors.append({"field": column, "message": f"unknown field {target!r}"})
            continue
        cell = cells[index] if index < len(cells) else None
        try:
            coerced = coerce_value(field, cell)
        except ValueError as exc:
            errors.append({"field": target, "message": str(exc)})
            continue
        if coerced is not None:
            values[target] = coerced
    return values, errors
