"""Module manifests: ``module.yaml`` loaded and validated.

A manifest is the validated form of ``modules/<name>/module.yaml``
(``ARCHITECTURE.md`` sections 9.2 and 9.7): the module name, semver
version, ``depends`` / ``optional_depends`` requirement strings (parsed
with :mod:`packaging`, e.g. ``"inventory >=1.4,<2.0"``), and the Odoo-style
catalog fields (``application``, ``category``, ``summary``,
``auto_install``).

Validation is two layers: the manifest data is checked against
``schemas/module.schema.json`` when the schema file can be found (it lives
next to the manifests in a checkout, not inside the installed package, so
:func:`load_manifest` locates it by walking up from the manifest path),
and the structural conversion below always enforces required fields, field
types, and parsable versions and requirements. Both layers raise
:class:`ManifestError` with the file path and the offending value.
"""

from __future__ import annotations

import json
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import jsonschema  # pyright: ignore[reportMissingTypeStubs]  # no py.typed; see mypy override
import yaml  # pyright: ignore[reportMissingTypeStubs]  # no stubs; see mypy override
from packaging.requirements import InvalidRequirement, Requirement  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.version import InvalidVersion, Version  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)

from erp_core.custom_entities.names import NAMESPACE
from erp_core.modules.errors import ManifestError

__all__ = [
    "AvailableWhen",
    "AvailableWhenKind",
    "FeatureFallback",
    "FeatureUse",
    "ModuleManifest",
    "NavigationEntry",
    "find_repo_schema",
    "load_manifest",
    "validate_against_schema",
    "validate_feature_id",
]

Trust = Literal["first_party", "remote"]

#: Fallback contract for ``uses`` entries (``ARCHITECTURE.md`` §9.12).
FeatureFallback = Literal["skip", "log", "error"]

#: Feature ids are ``<owner>.<capability>`` (lowercase, dots, underscores).
#: The kernel's own flags (``comments``, ``themes``) are single-segment.
FEATURE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")

_FALLBACKS: tuple[str, ...] = ("skip", "log", "error")


def validate_feature_id(value: object, *, source: Path, where: str) -> str:
    """Check one feature id, returning it unchanged (raises ``ManifestError``)."""
    if not isinstance(value, str) or not FEATURE_ID_PATTERN.match(value):
        raise ManifestError(
            f"Manifest {source}: {where} {value!r} is not a valid feature id "
            "(expected '<owner>.<capability>', lowercase with dots and "
            "underscores, e.g. 'notifications.send')."
        )
    return value


@dataclass(frozen=True, slots=True)
class FeatureUse:
    """One ``uses:`` entry: a feature dependency with a fallback contract (§9.12)."""

    feature: str
    fallback: FeatureFallback = "skip"
    reason: str | None = None


#: Declarative availability-check kinds: a required environment variable,
#: a truthy tenant setting, an importable Python module (a real import is
#: attempted, since extension bindings can fail at import when their system
#: library is missing), or a shared library resolved via ``ctypes``.
AvailableWhenKind = Literal["config", "setting", "python_import", "system_library"]


@dataclass(frozen=True, slots=True)
class AvailableWhen:
    """One declarative availability check for a provided feature (§9.12).

    ``config`` names a deployment setting (an environment variable such as
    ``S3_ENDPOINT_URL``) that must be non-empty; ``setting`` names a tenant
    setting that must be truthy; ``python_import`` names a Python module
    that must import cleanly; ``system_library`` names a shared library
    that must resolve. Providers with richer needs register a Python check
    callable alongside these (see ``features.py``).
    """

    kind: AvailableWhenKind
    name: str


@dataclass(frozen=True, slots=True)
class DeploymentSetting:
    """An environment variable of the module that a deployment passes on.

    ``erp build`` writes the settings of the selected modules into the
    Compose file; ``description`` stands at its top, for what an operator
    has to know before the first start.
    """

    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class NavigationEntry:
    """One menu entry from a module's ``navigation:`` list (§12).

    With both ``entity`` and ``path`` it opens the path, and the entity gets
    no automatic row: the module's page replaces the generic list.
    """

    label: str
    icon: str | None = None
    entity: str | None = None
    path: str | None = None
    section: str | None = None
    #: Only members holding one of these roles see the entry; empty is everybody.
    #: It filters the menu only: the module's routes check access themselves.
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModuleManifest:
    """Validated ``module.yaml`` manifest for one module.

    ``depends`` and ``optional_depends`` keep the raw requirement strings
    from the YAML; use :attr:`requirements` / :attr:`optional_requirements`
    for the parsed form. ``auto_install`` is ``False`` by default, ``True``
    when the module installs as soon as all its ``depends`` are enabled, or
    a tuple of trigger module names (``ARCHITECTURE.md`` section 9.7).
    """

    name: str
    version: str
    title: str | None = None
    license: str | None = None
    python_package: str | None = None
    frontend_package: str | None = None
    depends: tuple[str, ...] = ()
    optional_depends: tuple[str, ...] = ()
    application: bool = False
    category: str | None = None
    summary: str | None = None
    description: str | None = None
    icon: str | None = None
    author: str | None = None
    website: str | None = None
    auto_install: bool | tuple[str, ...] = False
    demo: tuple[str, ...] = ()
    provides_entities: tuple[str, ...] = ()
    provides_roles: tuple[str, ...] = ()
    #: Stable top-level API prefix (``ARCHITECTURE.md`` §9.11, issue #222).
    #: Provisional until ticket #221 formalizes it with build-time collision
    #: checks and per-module snapshots: ``None`` (the default) mounts only
    #: under ``/api/v1/m/<module>``; a value like ``"/api/v1/webhooks"``
    #: additionally mounts the module's routers there.
    api_prefix: str | None = None
    provides_features: tuple[str, ...] = ()
    uses: tuple[FeatureUse, ...] = ()
    available_when: tuple[AvailableWhen, ...] = ()
    #: Debian/Ubuntu system packages the module needs.
    #: Parsed from ``system_dependencies: {debian: [...]}``; installed by
    #: ``erp build`` for selected modules only, validated (not installed)
    #: by runtime installs. Empty when the module needs no system library.
    system_dependencies: tuple[str, ...] = ()
    #: Environment variables of the module that ``erp build`` passes on to the
    #: containers, for selected modules only.
    settings: tuple[DeploymentSetting, ...] = ()
    trust: Trust | None = None
    navigation: tuple[NavigationEntry, ...] = ()
    #: Languages with complete module catalogs beyond English (issue 254).
    #: ``erp i18n check`` requires ``i18n/<lang>.json`` for exactly these;
    #: translating the next module language is one catalog plus one entry.
    i18n_languages: tuple[str, ...] = ()

    @property
    def requirements(self) -> tuple[Requirement, ...]:
        """Parsed ``depends`` entries (``packaging.requirements.Requirement``)."""
        return tuple(_parse_requirement(raw, self.name, "depends") for raw in self.depends)

    @property
    def optional_requirements(self) -> tuple[Requirement, ...]:
        """Parsed ``optional_depends`` entries."""
        return tuple(
            _parse_requirement(raw, self.name, "optional_depends") for raw in self.optional_depends
        )

    @property
    def required_names(self) -> tuple[str, ...]:
        """Names of unconditionally required modules."""
        return tuple(req.name for req in self.requirements)

    def auto_install_triggers(self) -> tuple[str, ...]:
        """Module names whose enablement auto-enables this module.

        ``False`` never auto-installs; ``True`` triggers on every required
        dependency; a tuple triggers on exactly those modules.
        """
        if self.auto_install is True:
            return self.required_names
        if self.auto_install is False:
            return ()
        return self.auto_install


def _parse_requirement(raw: str, module: str, field: str) -> Requirement:
    try:
        return Requirement(raw)
    except InvalidRequirement as exc:
        raise ManifestError(
            f"Module '{module}' declares an unparsable {field} entry {raw!r}: {exc} "
            f"(expected '<name>' or '<name> <specifier>', e.g. 'inventory >=1.4,<2.0')."
        ) from exc


def find_repo_schema(manifest_path: Path) -> Path | None:
    """Locate ``schemas/module.schema.json`` above ``manifest_path``, if any.

    Returns ``None`` for manifests that do not live in a checkout (for
    example package data of an installed third-party module); callers then
    rely on the structural checks in :func:`load_manifest` alone.
    """
    for parent in manifest_path.resolve().parents:
        candidate = parent / "schemas" / "module.schema.json"
        if candidate.is_file():
            return candidate
    return None


def validate_against_schema(data: dict[str, Any], schema: dict[str, Any]) -> None:
    """Validate raw manifest data against the JSON schema (raises ManifestError)."""
    validator = jsonschema.Draft7Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        details = "; ".join(
            f"{'/'.join(str(p) for p in error.path) or '<root>'}: {error.message}"
            for error in errors
        )
        raise ManifestError(f"Manifest fails schema validation: {details}")


def load_manifest(path: str | Path, *, schema_path: str | Path | None = None) -> ModuleManifest:
    """Read and validate ``module.yaml`` at ``path``.

    :param schema_path: Explicit schema file. When ``None`` (the default),
        the schema is located with :func:`find_repo_schema` and applied when
        found; manifests outside a checkout skip schema validation but keep
        every structural check.
    :raises ManifestError: On unreadable files, YAML errors, non-mapping
        documents, schema violations, or unparsable versions/requirements.
    """
    manifest_path = Path(path)
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"Cannot read manifest {manifest_path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestError(f"Manifest {manifest_path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(
            f"Manifest {manifest_path} must be a mapping, got "
            f"{type(data).__name__} (every module.yaml starts with 'name:' and 'version:')."
        )
    schema_file: Path | None = (
        Path(schema_path) if schema_path is not None else find_repo_schema(manifest_path)
    )
    if schema_path is not None and schema_file is not None and not schema_file.is_file():
        raise ManifestError(f"Schema file {schema_file} does not exist.")
    if schema_file is not None and schema_file.is_file():
        try:
            schema = json.loads(schema_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ManifestError(f"Cannot read schema {schema_file}: {exc}") from exc
        if not isinstance(schema, dict):
            raise ManifestError(f"Schema {schema_file} must be a JSON object.")
        validate_against_schema(data, schema)
    manifest = _manifest_from_dict(data, manifest_path)
    # The kernel (§9.11) is implicit: legacy ``depends: [core]`` entries
    # still load, with a deprecation warning, until every first-party
    # manifest drops them.
    _warn_legacy_kernel_dependency(manifest, manifest_path)
    # Fail fast: an unparsable version or requirement is a packaging bug,
    # not something resolution should trip over later.
    try:
        Version(manifest.version)
    except InvalidVersion as exc:
        raise ManifestError(
            f"Module '{manifest.name}' declares an invalid version "
            f"{manifest.version!r}: {exc} (use semantic versioning, e.g. '1.4.0')."
        ) from exc
    _requirements = manifest.requirements
    _optional_requirements = manifest.optional_requirements
    return manifest


def _manifest_from_dict(data: dict[str, object], source: Path) -> ModuleManifest:
    name = _require_string(data, "name", source)
    if name == NAMESPACE:
        raise ManifestError(
            f"Manifest {source}: no module can be called {name!r}, because entities that"
            " companies make in the app have that name in front."
        )
    version = _require_string(data, "version", source)
    provides = data.get("provides", {})
    if provides is None:
        provides = {}
    if not isinstance(provides, dict):
        raise ManifestError(f"Manifest {source}: 'provides' must be a mapping.")
    return ModuleManifest(
        name=name,
        version=version,
        title=_optional_string(data, "title", source),
        license=_optional_string(data, "license", source),
        python_package=_optional_string(data, "python_package", source),
        frontend_package=_optional_string(data, "frontend_package", source),
        depends=_string_tuple(data, "depends", source),
        optional_depends=_string_tuple(data, "optional_depends", source),
        application=_boolean(data, "application", source),
        category=_optional_string(data, "category", source),
        summary=_optional_string(data, "summary", source),
        description=_optional_string(data, "description", source),
        icon=_optional_string(data, "icon", source),
        author=_optional_string(data, "author", source),
        website=_optional_string(data, "website", source),
        auto_install=_auto_install(data.get("auto_install"), source),
        demo=_string_tuple(data, "demo", source),
        provides_entities=_string_tuple(provides, "entities", source),
        provides_roles=_string_tuple(provides, "roles", source),
        provides_features=_provides_features(provides.get("features"), source),
        uses=_feature_uses(data.get("uses"), source),
        available_when=_available_when(data.get("available_when"), source),
        system_dependencies=_system_dependencies(data.get("system_dependencies"), source),
        settings=_settings(data.get("settings"), source),
        trust=_trust(data.get("trust"), source),
        navigation=_navigation(data.get("navigation"), source),
        api_prefix=_api_prefix(data.get("api_prefix"), source),
        i18n_languages=_i18n_languages(data.get("i18n"), source),
    )


def _provides_features(value: object, source: Path) -> tuple[str, ...]:
    """Parse ``provides.features``: validated ``<owner>.<capability>`` ids (§9.12)."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        raise ManifestError(f"Manifest {source}: 'provides.features' must be a list of strings.")
    seen: set[str] = set()
    for item in value:
        assert isinstance(item, str)
        validate_feature_id(item, source=source, where="'provides.features' entry")
        if item in seen:
            raise ManifestError(f"Manifest {source}: 'provides.features' lists {item!r} twice.")
        seen.add(item)
    return tuple(value)


def _feature_uses(value: object, source: Path) -> tuple[FeatureUse, ...]:
    """Parse ``uses:``: ``{feature, fallback: skip|log|error, reason?}`` (§9.12)."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ManifestError(f"Manifest {source}: 'uses' must be a list of entries.")
    entries: list[FeatureUse] = []
    for index, raw in enumerate(value):
        where = f"Manifest {source}: 'uses[{index}]'"
        if not isinstance(raw, dict):
            raise ManifestError(f"{where} must be a mapping.")
        feature = raw.get("feature")
        validate_feature_id(feature, source=source, where=f"{where} 'feature'")
        assert isinstance(feature, str)
        fallback = raw.get("fallback")
        if fallback not in _FALLBACKS:
            raise ManifestError(
                f"{where} 'fallback' must be one of 'skip', 'log' or 'error', got {fallback!r}."
            )
        reason = raw.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ManifestError(f"{where} 'reason' must be a string.")
        for key in raw:
            if key not in ("feature", "fallback", "reason"):
                raise ManifestError(f"{where} has an unknown key {key!r}.")
        entries.append(FeatureUse(feature=feature, fallback=fallback, reason=reason))
    return tuple(entries)


def _available_when(value: object, source: Path) -> tuple[AvailableWhen, ...]:
    """Parse ``available_when:`` (``python_import``/``system_library`` included)."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ManifestError(f"Manifest {source}: 'available_when' must be a list of entries.")
    checks: list[AvailableWhen] = []
    for index, raw in enumerate(value):
        where = f"Manifest {source}: 'available_when[{index}]'"
        if not isinstance(raw, dict) or set(raw) not in (
            {"config"},
            {"setting"},
            {"python_import"},
            {"system_library"},
        ):
            raise ManifestError(
                f"{where} must be exactly one of '{{config: NAME}}', "
                f"'{{setting: NAME}}', '{{python_import: MODULE}}' or "
                f"'{{system_library: LIB}}', got {raw!r}."
            )
        kind, name = next(iter(raw.items()))
        if not isinstance(name, str) or not name:
            raise ManifestError(f"{where} '{kind}' must be a non-empty string.")
        # `set(raw)` above already proved `kind` is one of the four keys.
        checks.append(AvailableWhen(kind=cast("AvailableWhenKind", kind), name=name))
    return tuple(checks)


def _system_dependencies(value: object, source: Path) -> tuple[str, ...]:
    """Parse ``system_dependencies: {debian: [...]}``."""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ManifestError(
            f"Manifest {source}: 'system_dependencies' must be a mapping like "
            f"'{{debian: [libpango-1.0-0]}}', got {value!r}."
        )
    for key in value:
        if key != "debian":
            raise ManifestError(
                f"Manifest {source}: 'system_dependencies' only supports the "
                f"'debian' key (got {key!r}); other distros are future work."
            )
    raw = value.get("debian", [])
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ManifestError(
            f"Manifest {source}: 'system_dependencies.debian' must be a list of "
            f"non-empty package names."
        )
    # Debian package names are lowercase alphanumerics plus + - . : _ ~.
    pattern = re.compile(r"[a-z0-9][a-z0-9+\-.~:]*")
    for item in raw:
        assert isinstance(item, str)
        if pattern.fullmatch(item) is None:
            raise ManifestError(
                f"Manifest {source}: 'system_dependencies.debian' has an invalid "
                f"Debian package name {item!r}."
            )
    seen: dict[str, None] = {}
    for item in raw:
        assert isinstance(item, str)
        seen.setdefault(item)
    return tuple(seen)


def _settings(value: object, source: Path) -> tuple[DeploymentSetting, ...]:
    """Parse ``settings:``: a list of ``{name, description?}``."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ManifestError(f"Manifest {source}: 'settings' must be a list of entries.")
    settings: dict[str, DeploymentSetting] = {}
    for index, raw in enumerate(value):
        where = f"Manifest {source}: 'settings[{index}]'"
        if not isinstance(raw, dict) or not {"name"} <= set(raw) <= {"name", "description"}:
            raise ManifestError(f"{where} must be '{{name: VARIABLE, description?: text}}'.")
        name = raw["name"]
        if not isinstance(name, str) or re.fullmatch(r"[A-Z][A-Z0-9_]*", name) is None:
            raise ManifestError(
                f"{where} 'name' must be an environment variable in capitals, got {name!r}."
            )
        if name in settings:
            raise ManifestError(f"Manifest {source}: 'settings' lists {name!r} twice.")
        description = _optional_string(raw, "description", source)
        settings[name] = DeploymentSetting(name=name, description=description)
    return tuple(settings.values())


def _i18n_languages(value: object, source: Path) -> tuple[str, ...]:
    """Parse the optional ``i18n: {languages:}`` catalog list (issue 254)."""
    from erp_core.i18n.registry import find_language

    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ManifestError(f"Manifest {source}: 'i18n' must be a mapping.")
    languages = value.get("languages", [])
    if not isinstance(languages, list) or not all(isinstance(item, str) for item in languages):
        raise ManifestError(f"Manifest {source}: 'i18n.languages' must be a list of strings.")
    for code in languages:
        entry = find_language(str(code))
        if entry is None or entry.pseudo:
            raise ManifestError(
                f"Manifest {source}: 'i18n.languages' has unsupported language {code!r}."
            )
    return tuple(dict.fromkeys(languages))


def _navigation(value: object, source: Path) -> tuple[NavigationEntry, ...]:
    """Parse the optional ``navigation:`` menu list (§12)."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ManifestError(f"Manifest {source}: 'navigation' must be a list of entries.")
    entries: list[NavigationEntry] = []
    for index, raw in enumerate(value):
        where = f"Manifest {source}: 'navigation[{index}]'"
        if not isinstance(raw, dict):
            raise ManifestError(f"{where} must be a mapping.")
        label = raw.get("label")
        if not isinstance(label, str) or not label:
            raise ManifestError(f"{where} needs a non-empty 'label' string.")
        icon = raw.get("icon")
        if icon is not None and not isinstance(icon, str):
            raise ManifestError(f"{where} 'icon' must be a string.")
        entity = raw.get("entity")
        if entity is not None and not isinstance(entity, str):
            raise ManifestError(f"{where} 'entity' must be a string.")
        path = raw.get("path")
        if path is not None and not isinstance(path, str):
            raise ManifestError(f"{where} 'path' must be a string.")
        if not entity and not path:
            raise ManifestError(f"{where} needs either 'entity' or 'path'.")
        section = raw.get("section")
        if section is not None and not isinstance(section, str):
            raise ManifestError(f"{where} 'section' must be a string.")
        roles = raw.get("roles", [])
        if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in roles):
            raise ManifestError(f"{where} 'roles' must be a list of role names.")
        entries.append(
            NavigationEntry(
                label=label,
                icon=icon,
                entity=entity,
                path=path,
                section=section,
                roles=tuple(roles),
            )
        )
    return tuple(entries)


def _api_prefix(value: object, source: Path) -> str | None:
    """Parse the optional stable ``api_prefix:`` mount (issue #222, §9.11)."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith("/api/v1/"):
        raise ManifestError(
            f"Manifest {source}: 'api_prefix' must be a path under '/api/v1/',"
            f" got {value!r} (e.g. '/api/v1/webhooks')."
        )
    if value != "/api/v1" and value.endswith("/"):
        raise ManifestError(
            f"Manifest {source}: 'api_prefix' must not end with a slash, got {value!r}."
        )
    return value


def _require_string(data: dict[str, object], field_name: str, source: Path) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value:
        raise ManifestError(
            f"Manifest {source}: '{field_name}' is required and must be a non-empty string."
        )
    return value


def _optional_string(data: dict[str, object], field_name: str, source: Path) -> str | None:
    value = data.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ManifestError(f"Manifest {source}: '{field_name}' must be a string.")
    return value


def _string_tuple(data: dict[str, object], field_name: str, source: Path) -> tuple[str, ...]:
    value = data.get(field_name)
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        raise ManifestError(f"Manifest {source}: '{field_name}' must be a list of strings.")
    return tuple(value)


def _warn_legacy_kernel_dependency(manifest: ModuleManifest, source: Path) -> None:
    """Deprecation warning for legacy ``depends: [core]`` entries (§9.11).

    The kernel is implicit since #218: manifests keep loading, resolution
    ignores the edge, but authors should drop the entry.
    """
    from erp_core.kernel import KERNEL_NAME

    legacy = [
        dep
        for dep in (*manifest.depends, *manifest.optional_depends)
        if dep == KERNEL_NAME or dep.split()[0] == KERNEL_NAME
    ]
    if legacy:
        warnings.warn(
            f"Manifest {source}: 'depends on core' is deprecated: the kernel is"
            f" always present (§9.11, issue #218); remove the 'core' entry from"
            f" modules/{manifest.name}/module.yaml.",
            DeprecationWarning,
            stacklevel=3,
        )


def _boolean(data: dict[str, object], field_name: str, source: Path) -> bool:
    value = data.get(field_name, False)
    if not isinstance(value, bool):
        raise ManifestError(f"Manifest {source}: '{field_name}' must be a boolean.")
    return value


def _auto_install(value: object, source: Path) -> bool | tuple[str, ...]:
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    raise ManifestError(
        f"Manifest {source}: 'auto_install' must be a boolean or a list of "
        "trigger module names (ARCHITECTURE.md section 9.7)."
    )


def _trust(value: object, source: Path) -> Trust | None:
    if value is None:
        return None
    if value == "first_party":
        return "first_party"
    if value == "remote":
        return "remote"
    raise ManifestError(
        f"Manifest {source}: 'trust' must be 'first_party' or 'remote', got {value!r}."
    )
