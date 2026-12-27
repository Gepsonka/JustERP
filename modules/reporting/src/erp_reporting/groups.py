"""How the groups of a report are called and ordered, in the reader's language."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from erp_core.i18n import format_month, module_translate

__all__ = ["bucket_label", "in_order", "label", "report_text"]


def report_text(key: str, language: str, **values: str) -> str:
    """A text of this module."""
    return module_translate("reporting", key, language=language, args=values)


def label(field_type: str, key: str | None, names: Mapping[str, str], language: str) -> str:
    """What a group is called; ``names`` has the linked records or the choices.

    A linked record the reader may not see keeps its id.
    """
    if key is None:
        return report_text("reporting.groups.not_set", language)
    if field_type == "check" and key in ("true", "false"):
        return report_text(f"reporting.groups.{'yes' if key == 'true' else 'no'}", language)
    return names.get(key, key)


def bucket_label(start: datetime, bucket: str, language: str) -> str:
    """What the day, week, month or year that begins at ``start`` is called."""
    day = start.date().isoformat()
    if bucket == "week":
        return report_text("reporting.groups.week", language, start=day)
    if bucket == "month":
        return format_month(start.date(), locale=language)
    return day[:4] if bucket == "year" else day


def in_order(key: str | None, name: str) -> tuple[bool, str, str]:
    """The sort key of a group: by name, the one without a value at the end."""
    return key is None, name.casefold(), key or ""
