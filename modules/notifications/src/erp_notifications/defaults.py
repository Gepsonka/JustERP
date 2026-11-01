"""Module-shipped notification template defaults (issues #54, #225).

Each ``default_templates/*.yaml`` file is one template keyed by file
stem. A tenant overrides a default by storing a
``notifications.NotificationTemplate``
document with the same ``template_key`` — the tenant row always wins.
Defaults live in this package (``importlib.resources``) so they work in
every process without a modules-dir checkout.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from typing import Any, Final

import yaml  # pyright: ignore[reportMissingTypeStubs]  # no stubs; see mypy override

__all__ = ["default_template_keys", "get_default_template"]

#: Directory of the shipped ``*.yaml`` defaults inside this package.
_TEMPLATES_DIR: Final[str] = "default_templates"


def _read_default(key: str) -> dict[str, Any] | None:
    try:
        raw = (
            resources.files(__package__ or __name__)
            .joinpath(f"{_TEMPLATES_DIR}/{key}.yaml")
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError:
        return None
    return parsed if isinstance(parsed, dict) else None


@lru_cache(maxsize=64)
def get_default_template(key: str) -> dict[str, Any] | None:
    """Return the shipped default for ``key`` (cached, never tenant data)."""
    return _read_default(key)


def default_template_keys() -> tuple[str, ...]:
    """Keys of every shipped default (file stems of ``default_templates``)."""
    try:
        entries = resources.files(__package__ or __name__).joinpath(_TEMPLATES_DIR).iterdir()
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return ()
    keys = sorted(entry.name[: -len(".yaml")] for entry in entries if entry.name.endswith(".yaml"))
    return tuple(keys)
