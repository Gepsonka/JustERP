"""Templates that modules ship: ``modules/<name>/metadata/labels/*.yaml``.

The files are data. A module that ships one does not depend on this module;
without it the files just lie there. They are read once per process, and a
file with a mistake is a mistake of the build: it raises instead of being
skipped, so the author sees it.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

import yaml
from erp_core import errors
from pydantic import Field, ValidationError

from erp_labels.model import Definition, LocalText, parse_definition

__all__ = ["ShippedTemplate", "discover", "json_schema", "shipped_templates"]


class ShippedTemplate(Definition):
    """One file: the definition of the label plus what it is for."""

    #: The file name; with the module in front it is the key of the template.
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,60}$")]
    title: LocalText
    entity: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*\.[A-Z][A-Za-z0-9]*$")]

    #: Set by the loader, not in the file.
    module: Annotated[str, Field(exclude=True)] = ""

    @property
    def key(self) -> str:
        """``inventory.item``."""
        return f"{self.module}.{self.name}"

    @property
    def definition(self) -> Definition:
        """The part a tenant can change."""
        return parse_definition(self.model_dump(include=set(Definition.model_fields)))


def json_schema() -> dict[str, Any]:
    """The schema editors use (``schemas/label.schema.json``)."""
    schema = ShippedTemplate.model_json_schema()
    schema["properties"].pop("module")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **schema,
        "title": "JustERP label template",
        "description": "A label shipped in modules/<name>/metadata/labels/*.yaml (issue #90).",
    }


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "modules").is_dir() and (parent / "pyproject.toml").is_file():
            return parent
    return Path(__file__).resolve().parents[4]


def discover(root: Path) -> dict[str, ShippedTemplate]:
    """Load and check every shipped template below ``root/modules``."""
    found: dict[str, ShippedTemplate] = {}
    for path in sorted(root.glob("modules/*/metadata/labels/*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        try:
            template = ShippedTemplate.model_validate(raw)
            _ = template.definition
        except (ValidationError, errors.ValidationError) as exc:
            raise errors.IntegrationError(f"{path}: {exc}") from exc
        if template.name != path.stem:
            raise errors.IntegrationError(f"{path}: 'name' must be {path.stem!r}, like the file")
        template.module = path.parents[2].name
        found[template.key] = template
    return found


@lru_cache(maxsize=1)
def shipped_templates() -> dict[str, ShippedTemplate]:
    """The templates of every module in this build."""
    return discover(_repo_root())
