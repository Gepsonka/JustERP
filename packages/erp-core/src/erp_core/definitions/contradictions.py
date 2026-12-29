"""Rules between the parts of one definition, for data whose parts are well-formed."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import date, datetime, time
from typing import Any, Final

from erp_core.definitions.model import Problem
from erp_core.definitions.plain import readable

__all__ = ["repeated_names", "unfit_defaults", "unknown_fields"]

#: Python also reads 20261231, 2026-W53-4 and 0800, which no form shows.
_DAY: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME: Final = re.compile(r"[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?")
_MOMENT: Final = re.compile(rf"{_DAY.pattern}T{_TIME.pattern}(Z|[+-][0-9]{{2}}:[0-9]{{2}})?")

#: The most choices that a message lists.
_SHOWN_CHOICES: Final = 20


#: How a value is written, what reads it, and the words for it.
_FROM_ISO: Final = {
    "date": (_DAY, date.fromisoformat, "a day (2026-12-31)"),
    "datetime": (_MOMENT, datetime.fromisoformat, "a moment (2026-12-31T08:00:00Z)"),
    "time": (_TIME, time.fromisoformat, "a time (08:00)"),
}


def repeated_names(data: Mapping[str, Any], *keys: str) -> Iterator[Problem]:
    """Names that are there twice in the lists under ``keys``, which share their names."""
    seen: set[str] = set()
    for key in keys:
        for index, part in enumerate(data.get(key, [])):
            if part["name"] in seen:
                yield Problem((key, index, "name"), f"{part['name']!r} is there twice")
            seen.add(part["name"])


def unfit_defaults(data: Mapping[str, Any], *keys: str) -> Iterator[Problem]:
    """Defaults that no form could save: not a date, not one of the choices, too long."""
    for key in keys:
        for index, part in enumerate(data.get(key, [])):
            if (default := part.get("default")) is None:
                continue
            if message := _unfit(part["type"], default, part.get("options", {})):
                yield Problem((key, index, "default"), f"{message}, got {readable(default)}")


def _unfit(kind: str, default: Any, options: Mapping[str, Any]) -> str | None:
    if kind in _FROM_ISO:
        form, parse, example = _FROM_ISO[kind]
        if form.fullmatch(default) is None:
            return f"must be {example}"
        try:
            parse(default)
        except ValueError:
            return f"must be {example}"
        return None
    chosen = default if isinstance(default, list) else [default]
    choices = options.get("choices")
    if choices is not None and not set(choices).issuperset(chosen):
        more = ", ..." if len(choices) > _SHOWN_CHOICES else ""
        shown = ", ".join(map(readable, choices[:_SHOWN_CHOICES]))
        return f"must be one of the choices {shown}{more}"
    longest = options.get("max_length")
    if longest is not None and len(default) > longest:
        return f"must have at most {longest} characters"
    return None


def unknown_fields(data: Mapping[str, Any]) -> Iterator[Problem]:
    """A title or a search over fields that the entity does not have."""
    known = {"name", *(part["name"] for part in data["fields"])}
    named = [(("title_field",), data.get("title_field"))] if "title_field" in data else []
    searched = [
        (("search_fields", index), name) for index, name in enumerate(data.get("search_fields", []))
    ]
    for path, name in [*named, *searched]:
        if name not in known:
            yield Problem(path, f"there is no field {readable(name)}")
