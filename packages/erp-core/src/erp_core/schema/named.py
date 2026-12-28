"""Whether a module ships the entities that its ``module.yaml`` names (issue #621).

A package that was built or unpacked without its definitions looks like a module
that has none, and would be installed empty.
"""

from __future__ import annotations

from collections.abc import Container

from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.errors import SchemaError

__all__ = ["check_named_entities", "named_entities"]


def named_entities(manifest: ModuleManifest) -> list[str]:
    """The keys of the module's own entities in ``provides`` and ``navigation``."""
    names = [*manifest.provides_entities, *(entry.entity or "" for entry in manifest.navigation)]
    # `provides.entities` may leave out the module's name.
    keys = {name if "." in name else f"{manifest.name}.{name}" for name in names if name}
    return sorted(key for key in keys if key.partition(".")[0] == manifest.name)


def check_named_entities(manifest: ModuleManifest, definitions: Container[str]) -> None:
    """Refuse a module without an entity that its manifest names.

    ``definitions`` has the keys of the entities; other modules' are ignored.
    """
    missing = [key for key in named_entities(manifest) if key not in definitions]
    if missing:
        raise SchemaError(
            f"module {manifest.name!r}: its module.yaml names {', '.join(missing)}, but the"
            " module does not define them. If src/<package>/definitions/ is missing, the module"
            " was packaged without it; otherwise correct 'provides.entities' or 'navigation'"
        )
