"""Distribution builds: ``erp build`` (ARCHITECTURE.md section 9.8, ADR 0001).

``erp build`` turns a ``justerp.deploy.yaml`` manifest into a reproducible
deployment: it fetches every module source, validates module manifests,
resolves dependencies and the platform range, statically checks metadata
patches, writes ``justerp.lock``, and generates Dockerfiles, a compose file,
and Helm values. With an up-to-date lockfile the build runs fully offline and
byte-identically; ``--frozen`` fails instead of fetching when the manifest
drifted or the lockfile is stale.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
import yaml
from erp_core.modules.api_prefixes import ApiPrefixCollisionError, validate_api_prefixes
from erp_core.modules.errors import DuplicateFeatureError, ModuleResolutionError
from erp_core.modules.features import (
    DegradationEntry,
    build_degradation,
    format_degradation,
    resolve_feature_providers,
)
from erp_core.modules.manifest import ModuleManifest, load_manifest, validate_against_schema
from erp_core.modules.resolver import resolve, resolve_auto_install
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from erp_cli.common import repo_root as default_repo_root

DEPLOY_SCHEMA_FILENAME = "justerp.deploy.schema.json"
PATCH_SCHEMA_FILENAME = "patch.schema.json"
LOCK_FILENAME = "justerp.lock"
SOURCE_KINDS = ("builtin", "path", "git", "package")

_DEFAULT_CACHE_DIR = Path.home() / ".cache" / "erp" / "build"

#: Local-dev demo anon key from `.env.example` (public by design). Baked as
#: the default `VITE_SUPABASE_ANON_KEY` build arg; deployments override it.
_DEMO_ANON_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6ImFub24iLCJleHAiOjE5ODM4MTI5OTZ9.CRXP1A7WOeoJeXxjNni43kdQwgnWNReilDMblYTn_I0"  # noqa: E501


class BuildError(Exception):
    """A distribution build failure with a message safe to show the user."""


@dataclass(frozen=True, slots=True)
class ModuleSource:
    """One entry of the distribution manifest's ``modules`` list."""

    name: str
    kind: Literal["builtin", "path", "git", "package"]
    path: str | None = None
    git: str | None = None
    ref: str | None = None
    package: str | None = None
    index: str | None = None


@dataclass(frozen=True, slots=True)
class Distribution:
    """A validated ``justerp.deploy.yaml`` manifest."""

    name: str
    version: str
    platform: str
    modules: tuple[ModuleSource, ...]
    remote_modules: tuple[str, ...]
    enabled_for_new_tenants: tuple[str, ...]
    registry: str
    image_name: str
    platforms: tuple[str, ...]
    extends: str | None = None


@dataclass(frozen=True, slots=True)
class FetchedModule:
    """A module source, fetched and validated, ready for code generation."""

    name: str
    version: str
    kind: str
    source_dir: Path
    pin: dict[str, str]
    frontend_package: str | None
    has_backend: bool


def _extra_frontends(order: list[str], fetched: dict[str, FetchedModule]) -> list[str]:
    """Npm specs wiring non-builtin module frontends into the web app.

    Builtin frontends are committed workspace dependencies of ``@justerp/web``
    (repo convention); fetched modules are added at image build time so the
    generated module index resolves.
    """
    specs = []
    for name in order:
        fetched_module = fetched[name]
        if fetched_module.kind == "builtin":
            continue
        if fetched_module.kind == "package":
            if fetched_module.frontend_package:
                specs.append(f"{fetched_module.frontend_package}@{fetched_module.version}")
            continue
        frontend = fetched_module.source_dir / "frontend"
        if not frontend.is_dir():
            if fetched_module.frontend_package:
                raise BuildError(
                    f"Module '{name}' declares frontend_package "
                    f"'{fetched_module.frontend_package}' but ships no frontend/ directory. "
                    "Ship the frontend sources or drop frontend_package from module.yaml."
                )
            continue
        package_file = frontend / "package.json"
        if not package_file.is_file():
            raise BuildError(
                f"Module '{name}' has a frontend/ directory but no frontend/package.json."
            )
        try:
            package_name = json.loads(package_file.read_text(encoding="utf-8"))["name"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BuildError(
                f"Module '{name}' has an unreadable frontend/package.json: {exc}."
            ) from exc
        specs.append(f"{package_name}@workspace:*")
    return specs


def find_schema(start: Path, filename: str) -> Path | None:
    """Walk up from ``start`` looking for ``schemas/<filename>``.

    Mirrors ``erp_core.modules.manifest.find_repo_schema`` so manifests kept
    outside a checkout still validate structurally when no schema is found.
    """
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        candidate = directory / "schemas" / filename
        if candidate.is_file():
            return candidate
    return None


def _read_yaml_mapping(path: Path, *, what: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BuildError(f"Cannot read {what} {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise BuildError(f"{what} {path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise BuildError(f"{what} {path} must be a mapping, got {type(data).__name__}.")
    return data


def _require_str(data: dict[str, Any], key: str, *, what: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise BuildError(f"{what} must set '{key}' to a non-empty string.")
    return value


def _parse_source(entry: dict[str, Any] | str, *, what: str) -> ModuleSource:
    # Named distributions (ARCH 9.13) allow short entries: a plain string
    # or ``{name: x}`` without ``source`` means a builtin module. Deploy
    # manifests keep the explicit form but accept the short one too.
    if isinstance(entry, str):
        if not entry or not entry.replace("_", "").isalnum():
            raise BuildError(f"{what}: invalid module name {entry!r}.")
        return ModuleSource(name=entry, kind="builtin")
    name = _require_str(entry, "name", what=what)
    raw = entry.get("source")
    if raw is None:
        return ModuleSource(name=name, kind="builtin")
    if raw == "builtin":
        return ModuleSource(name=name, kind="builtin")
    if isinstance(raw, dict):
        if set(raw) == {"path"} and isinstance(raw["path"], str) and raw["path"]:
            return ModuleSource(name=name, kind="path", path=raw["path"])
        if (
            set(raw) == {"git", "ref"}
            and isinstance(raw["git"], str)
            and raw["git"]
            and isinstance(raw["ref"], str)
            and raw["ref"]
        ):
            return ModuleSource(name=name, kind="git", git=raw["git"], ref=raw["ref"])
        keys = set(raw)
        if (
            keys in ({"package"}, {"package", "index"})
            and isinstance(raw["package"], str)
            and raw["package"]
            and isinstance(raw.get("index", ""), str)
        ):
            return ModuleSource(
                name=name,
                kind="package",
                package=raw["package"],
                index=raw.get("index"),
            )
    raise BuildError(
        f"{what} for module '{name}': 'source' must be 'builtin' or a mapping "
        "with exactly one of {path}, {git, ref}, {package, index} "
        "(ARCHITECTURE.md section 9.8)."
    )


def load_distribution(path: str | Path, *, schema_path: str | Path | None = None) -> Distribution:
    """Read and validate the ``justerp.deploy.yaml`` manifest at ``path``."""
    manifest_path = Path(path)
    data = _read_yaml_mapping(manifest_path, what="Distribution manifest")
    schema_file = (
        Path(schema_path)
        if schema_path is not None
        else find_schema(manifest_path, DEPLOY_SCHEMA_FILENAME)
    )
    if schema_file is not None and schema_file.is_file():
        try:
            schema = json.loads(schema_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BuildError(f"Cannot read schema {schema_file}: {exc}") from exc
        if not isinstance(schema, dict):
            raise BuildError(f"Schema {schema_file} must be a JSON object.")
        try:
            validate_against_schema(data, schema)
        except Exception as exc:
            raise BuildError(f"Distribution manifest {manifest_path}: {exc}") from exc

    what = f"Distribution manifest {manifest_path}"
    for key, const in (("apiVersion", "justerp/v1"), ("kind", "Distribution")):
        if data.get(key) != const:
            raise BuildError(f"{what} must set '{key}' to '{const}'.")
    name = _require_str(data, "name", what=what)
    version = _require_str(data, "version", what=what)
    platform = _require_str(data, "platform", what=what)
    _check_specifier(f"distribution '{name}' platform range", platform)
    extends = data.get("extends")
    if extends is not None and (not isinstance(extends, str) or not extends):
        raise BuildError(f"{what}: 'extends' must be a named distribution, e.g. 'standard'.")
    raw_modules = data.get("modules", [])
    if not isinstance(raw_modules, list):
        raise BuildError(f"{what} must set 'modules' to a list.")
    # An empty list means kernel-only (§9.11, issue #218): allowed for the
    # minimal distribution and example.
    sources: list[ModuleSource] = []
    seen: set[str] = set()
    for entry in raw_modules:
        if not isinstance(entry, (dict, str)):
            raise BuildError(f"{what}: every 'modules' entry must be a mapping or a name.")
        source = _parse_source(entry, what=what)
        if source.name == "core":
            raise BuildError(
                f"{what} lists module 'core': core is the kernel and is always"
                " present (§9.11, issue #218); remove it from 'modules'."
            )
        if source.name in seen:
            raise BuildError(f"{what} lists module '{source.name}' twice.")
        seen.add(source.name)
        sources.append(source)
    remote_modules = data.get("remote_modules", [])
    if not isinstance(remote_modules, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("url"), str) or not item["url"]
        for item in remote_modules
    ):
        raise BuildError(f"{what}: 'remote_modules' must be a list of {{url}} mappings.")
    defaults = data.get("defaults", {})
    if not isinstance(defaults, dict):
        raise BuildError(f"{what}: 'defaults' must be a mapping.")
    enabled = defaults.get("enabled_for_new_tenants", [])
    if not isinstance(enabled, list) or any(not isinstance(item, str) for item in enabled):
        raise BuildError(
            f"{what}: 'defaults.enabled_for_new_tenants' must be a list of module names."
        )
    for module_name in enabled:
        if module_name == "core":
            raise BuildError(
                f"{what} lists module 'core' in"
                " 'defaults.enabled_for_new_tenants': core is the kernel and is"
                " always present (§9.11, issue #218); remove it."
            )
        if module_name not in seen and extends is None:
            raise BuildError(
                f"{what}: 'defaults.enabled_for_new_tenants' names unknown "
                f"module '{module_name}' (not in 'modules')."
            )
    image = data.get("image")
    if not isinstance(image, dict):
        raise BuildError(f"{what} must set 'image' to a mapping.")
    registry = _require_str(image, "registry", what=f"{what} image")
    image_name = _require_str(image, "name", what=f"{what} image")
    platforms = image.get("platforms", ["linux/amd64", "linux/arm64"])
    if (
        not isinstance(platforms, list)
        or not platforms
        or any(not isinstance(item, str) for item in platforms)
    ):
        raise BuildError(f"{what}: 'image.platforms' must be a non-empty list.")
    return Distribution(
        name=name,
        version=version,
        platform=platform,
        modules=tuple(sources),
        remote_modules=tuple(item["url"] for item in remote_modules),
        enabled_for_new_tenants=tuple(enabled),
        registry=registry,
        image_name=image_name,
        platforms=tuple(platforms),
        extends=extends,
    )


def _check_specifier(what: str, specifier: str) -> SpecifierSet:
    try:
        return SpecifierSet(specifier)
    except Exception as exc:
        raise BuildError(
            f"{what} {specifier!r} is not a valid version range: {exc} "
            "(use PEP 440, e.g. '>=0.1,<0.2')."
        ) from exc


def platform_version() -> str:
    """Return the installed platform (erp-core) version."""
    try:
        return importlib_metadata.version("erp-core")
    except importlib_metadata.PackageNotFoundError as exc:
        raise BuildError(
            "Cannot determine the platform version: package 'erp-core' is not "
            "installed. Run `erp build` from the JustERP workspace."
        ) from exc


def check_platform(what: str, specifier: str, current: str, *, origin: Path | None = None) -> None:
    """Fail when ``current`` leaves the ``specifier`` range (ARCH 9.8)."""
    where = f" ({origin})" if origin is not None else ""
    parsed = _check_specifier(what, specifier)
    if Version(current) not in parsed:
        raise BuildError(
            f"{what} {specifier!r}{where} excludes platform version {current}. "
            "Upgrade the module or the platform."
        )


def _run(cmd: list[str], *, cwd: Path | None = None) -> str:
    try:
        completed = subprocess.run(cmd, check=True, capture_output=True, text=True, cwd=cwd)
    except FileNotFoundError as exc:
        raise BuildError(f"Cannot run '{cmd[0]}': executable not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        tail = (exc.stderr or exc.stdout or "").strip().splitlines()[-3:]
        raise BuildError(f"Command '{' '.join(cmd)}' failed: {' / '.join(tail)}") from exc
    return completed.stdout.strip()


def _git_commit(source_dir: Path) -> str:
    return _run(["git", "rev-parse", "HEAD"], cwd=source_dir)


def _remove_tree(path: Path, *, what: str) -> None:
    """Remove a directory tree, reporting failures as build errors."""
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise BuildError(f"Cannot remove {what} {path}: {exc}") from exc


def _fetch_git(
    source: ModuleSource, *, cache_dir: Path, locked_commit: str | None
) -> tuple[Path, str]:
    """Clone or reuse the cached clone; return (directory, commit)."""
    assert source.git is not None and source.ref is not None
    digest = hashlib.sha256(source.git.encode("utf-8")).hexdigest()[:16]
    dest = cache_dir / f"{source.name}-{digest}"
    if dest.is_dir() and locked_commit is not None:
        try:
            if _git_commit(dest) == locked_commit:
                return dest, locked_commit
        except BuildError:
            pass
    if dest.is_dir():
        _remove_tree(dest, what="stale git cache")
    cache_dir.mkdir(parents=True, exist_ok=True)
    _run(["git", "clone", "--depth", "1", "--branch", source.ref, source.git, str(dest)])
    try:
        commit = _git_commit(dest)
    except BuildError as exc:
        raise BuildError(
            f"Module '{source.name}': cloned {source.git} at ref '{source.ref}' "
            f"but cannot read its commit: {exc}"
        ) from exc
    return dest, commit


def _fetch_package(
    source: ModuleSource, *, cache_dir: Path, locked: dict[str, str] | None
) -> tuple[Path, dict[str, str]]:
    """Download a module package; return (extracted dir, pin entries)."""
    assert source.package is not None
    try:
        Requirement(source.package)
    except Exception as exc:
        raise BuildError(
            f"Module '{source.name}': invalid package specifier {source.package!r}: {exc}."
        ) from exc
    if locked is not None and locked.get("spec") == source.package and locked.get("sha256"):
        dest = cache_dir / f"{source.name}-{locked['sha256'][:16]}"
        if dest.is_dir():
            pin = {
                "version": locked.get("version", ""),
                "spec": source.package,
                "artifact": locked.get("artifact", ""),
                "sha256": locked["sha256"],
            }
            return dest, pin
    download_dir = cache_dir / f"{source.name}-download"
    if download_dir.is_dir():
        _remove_tree(download_dir, what="stale package download")
    download_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["pip", "download", "--no-deps", "--dest", str(download_dir), source.package]
    if source.index:
        cmd.extend(["--index-url", source.index])
    _run(cmd)
    artifacts = sorted(download_dir.iterdir())
    if not artifacts:
        raise BuildError(
            f"Module '{source.name}': download of {source.package!r} produced no artifact."
        )
    if len(artifacts) > 1:
        names = ", ".join(a.name for a in artifacts)
        raise BuildError(
            f"Module '{source.name}': download of {source.package!r} produced "
            f"several artifacts ({names}); pin an exact version with '=='."
        )
    artifact = artifacts[0]
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    dest = cache_dir / f"{source.name}-{digest[:16]}"
    if dest.is_dir():
        _remove_tree(dest, what="stale package cache")
    dest.mkdir(parents=True, exist_ok=True)
    if artifact.suffixes[-2:] == [".tar", ".gz"] or artifact.suffix == ".zip":
        try:
            shutil.unpack_archive(str(artifact), dest)
        except Exception as exc:
            raise BuildError(
                f"Module '{source.name}': cannot extract artifact {artifact.name}: {exc}"
            ) from exc
    else:
        raise BuildError(
            f"Module '{source.name}': unsupported artifact type {artifact.name} "
            "(want an sdist .tar.gz or a .zip)."
        )
    candidates = [dest / "module.yaml", *sorted(dest.glob("*/module.yaml"))]
    manifest_file = next((c for c in candidates if c.is_file()), None)
    if manifest_file is None:
        raise BuildError(
            f"Module '{source.name}': package artifact {artifact.name} does not "
            "ship module.yaml at its top level. Publish the module with "
            "module.yaml next to the packaged code (ADR 0001)."
        )
    if manifest_file.parent != dest:
        try:
            shutil.move(str(manifest_file), dest / "module.yaml")
        except Exception as exc:
            raise BuildError(
                f"Module '{source.name}': cannot stage module.yaml from {artifact.name}: {exc}"
            ) from exc
    pin = {"version": "", "spec": source.package, "artifact": artifact.name, "sha256": digest}
    return dest, pin


def fetch_modules(
    dist: Distribution,
    *,
    manifest_dir: Path,
    repo_root: Path,
    cache_dir: Path,
    lock: dict[str, Any] | None,
    frozen: bool,
) -> dict[str, FetchedModule]:
    """Fetch every declared source and validate its module manifest."""
    locked_modules: dict[str, dict[str, str]] = {}
    if lock is not None:
        raw_locked = lock.get("modules")
        if isinstance(raw_locked, dict):
            locked_modules = {
                name: pin for name, pin in raw_locked.items() if isinstance(pin, dict)
            }
    fetched: dict[str, FetchedModule] = {}
    current = platform_version()
    check_platform(f"distribution '{dist.name}' platform range", dist.platform, current)
    for source in dist.modules:
        locked = locked_modules.get(source.name)
        pin: dict[str, str]
        if source.kind == "builtin":
            source_dir = repo_root / "modules" / source.name
            pin = {}
        elif source.kind == "path":
            assert source.path is not None
            source_dir = (manifest_dir / source.path).resolve()
            pin = {"path": source.path}
        elif source.kind == "git":
            assert source.git is not None and source.ref is not None
            if frozen and locked is None:
                raise BuildError(
                    f"Module '{source.name}': --frozen needs a lockfile entry "
                    f"with the git commit for {source.git} at ref '{source.ref}'; "
                    "run `erp build` without --frozen first."
                )
            source_dir, commit = _fetch_git(
                source,
                cache_dir=cache_dir,
                locked_commit=locked.get("commit") if locked else None,
            )
            pin = {"git": source.git, "ref": source.ref, "commit": commit}
        else:
            if frozen and locked is None:
                raise BuildError(
                    f"Module '{source.name}': --frozen needs a lockfile entry "
                    f"for package {source.package!r}; run `erp build` without "
                    "--frozen first."
                )
            source_dir, pin = _fetch_package(source, cache_dir=cache_dir, locked=locked)
        manifest_file = source_dir / "module.yaml"
        if not manifest_file.is_file():
            raise BuildError(
                f"Module '{source.name}': no module.yaml in {source_dir} (source {source.kind})."
            )
        try:
            manifest = load_manifest(manifest_file)
        except Exception as exc:
            raise BuildError(f"Module '{source.name}': invalid module.yaml: {exc}") from exc
        if manifest.name != source.name:
            raise BuildError(
                f"Module '{source.name}': module.yaml declares name "
                f"'{manifest.name}'. Rename the manifest entry or the module."
            )
        module_data = _read_yaml_mapping(manifest_file, what="Module manifest")
        raw_platform = module_data.get("platform")
        if raw_platform is not None:
            if not isinstance(raw_platform, str) or not raw_platform:
                raise BuildError(
                    f"Module '{source.name}': 'platform' must be a non-empty version range string."
                )
            check_platform(
                f"module '{source.name}' platform range",
                raw_platform,
                current,
                origin=manifest_file,
            )
        pin = {"version": manifest.version, **pin}
        fetched[source.name] = FetchedModule(
            name=source.name,
            version=manifest.version,
            kind=source.kind,
            source_dir=source_dir,
            pin=pin,
            frontend_package=manifest.frontend_package,
            has_backend=(source_dir / "backend").is_dir() or manifest.python_package is not None,
        )
    return fetched


def resolve_distribution(fetched: dict[str, FetchedModule]) -> list[str]:
    """Resolve dependency order for the fetched modules (ARCH 9.2)."""
    manifests = _load_fetched_manifests(fetched)
    try:
        resolve_feature_providers(manifests)
    except DuplicateFeatureError as exc:
        raise BuildError(f"distribution build failed: {exc}") from exc
    try:
        return list(resolve(manifests).order)
    except ModuleResolutionError as exc:
        raise BuildError(
            f"distribution build failed: cannot resolve module dependencies: {exc}"
        ) from exc


def check_feature_degradation(
    selected: dict[str, FetchedModule],
    catalog: dict[str, FetchedModule],
    *,
    strict: bool = False,
) -> tuple[DegradationEntry, ...]:
    """Print the §9.12 degradation report for one build; fail when ``strict``.

    ``selected`` is the resolved module set, ``catalog`` the wider
    distribution the report suggests additions from. Every ``uses`` entry
    with no provider in ``selected`` is reported with its fallback and
    which module would provide it; ``strict`` (``--strict-features``)
    turns any unmet ``uses`` into a build error.
    """
    selected_manifests = _load_fetched_manifests(selected)
    catalog_manifests = _load_fetched_manifests(catalog)
    entries = build_degradation(selected_manifests, catalog=catalog_manifests)
    typer.echo(format_degradation(entries))
    if strict and entries:
        missing = ", ".join(sorted({f"{entry.module} needs {entry.feature}" for entry in entries}))
        raise BuildError(
            f"--strict-features: unmet feature dependencies: {missing}. "
            "Add the providing modules or relax the check."
        )
    return entries


def parse_module_csv(value: str) -> list[str]:
    """Split a ``--modules/--without`` CSV value into clean module names."""
    return [item.strip() for item in value.split(",") if item.strip()]


def _load_fetched_manifests(fetched: dict[str, FetchedModule]) -> dict[str, ModuleManifest]:
    """Load ``module.yaml`` for every fetched module or raise ``BuildError``."""
    manifests: dict[str, ModuleManifest] = {}
    for name, fetched_module in fetched.items():
        try:
            manifests[name] = load_manifest(fetched_module.source_dir / "module.yaml")
        except Exception as exc:
            raise BuildError(f"Module '{name}': invalid module.yaml: {exc}") from exc
    return manifests


def _dependency_chain(
    manifests: dict[str, ModuleManifest], start: str, goal: str
) -> list[str] | None:
    """One dependency path ``start -> ... -> goal`` (required + present optional)."""
    queue: list[tuple[str, list[str]]] = [(start, [start])]
    visited = {start}
    while queue:
        current, path = queue.pop(0)
        manifest = manifests.get(current)
        if manifest is None:
            continue
        deps = [req.name for req in manifest.requirements]
        deps += [req.name for req in manifest.optional_requirements if req.name in manifests]
        for dep in deps:
            if dep == goal:
                return [*path, dep]
            if dep not in visited and dep in manifests:
                visited.add(dep)
                queue.append((dep, [*path, dep]))
    return None


DISTRIBUTIONS_DIRNAME = "distributions"
DISTRIBUTION_SCHEMA_FILENAME = "distribution.schema.json"


def distributions_dir(repo_root: Path) -> Path:
    """Directory holding ``distributions/<name>.yaml`` (ARCH 9.13)."""
    return Path(repo_root) / DISTRIBUTIONS_DIRNAME


def list_named_distributions(repo_root: Path) -> list[str]:
    """Sorted named distributions present in the checkout."""
    directory = distributions_dir(repo_root)
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.yaml") if p.is_file())


def _parse_named_file(
    path: Path, *, what: str
) -> tuple[str | None, list[ModuleSource], str | None]:
    """Parse a named distribution file (short entries allowed)."""
    data = _read_yaml_mapping(path, what=what)
    for key, const in (("apiVersion", "justerp/v1"), ("kind", "Distribution")):
        if data.get(key) != const:
            raise BuildError(f"{what} must set '{key}' to '{const}'.")
    _require_str(data, "name", what=what)
    extends = data.get("extends")
    if extends is not None and (not isinstance(extends, str) or not extends):
        raise BuildError(f"{what}: 'extends' must be a named distribution, e.g. 'standard'.")
    platform = data.get("platform")
    if platform is not None:
        if not isinstance(platform, str) or not platform:
            raise BuildError(f"{what}: 'platform' must be a non-empty version range string.")
        _check_specifier(f"named distribution '{path.stem}' platform range", platform)
    raw_modules = data.get("modules", [])
    if not isinstance(raw_modules, list):
        raise BuildError(f"{what} must set 'modules' to a list.")
    sources: list[ModuleSource] = []
    seen: set[str] = set()
    for entry in raw_modules:
        if not isinstance(entry, (dict, str)):
            raise BuildError(f"{what}: every 'modules' entry must be a mapping or a name.")
        source = _parse_source(entry, what=what)
        if source.name == "core":
            raise BuildError(
                f"{what} lists module 'core': core is the kernel and is always"
                " present (§9.11, issue #218); remove it from 'modules'."
            )
        if source.name in seen:
            raise BuildError(f"{what} lists module '{source.name}' twice.")
        seen.add(source.name)
        sources.append(source)
    return extends, sources, platform


def resolve_named_chain(
    name: str, repo_root: Path, *, strict: bool = False
) -> tuple[list[ModuleSource], dict[str, str], list[str]]:
    """Resolve ``extends:`` chain for a named distribution (ARCH 9.13).

    Returns ``(sources, origins, chain)`` where ``sources`` merges base-first
    and ``origins`` maps module to ``named distribution '<name>'``. A module
    listed as ``builtin`` but absent from ``modules/`` warns and is skipped
    (``--strict`` fails) so distributions can land before extractions.
    Cycles and unknown bases are errors naming the chain.
    """
    repo_root = Path(repo_root)
    chain: list[str] = []
    visiting: list[str] = []
    merged: dict[str, ModuleSource] = {}
    origins: dict[str, str] = {}
    current: str | None = name
    schema_file = distributions_dir(repo_root).parent / "schemas" / DISTRIBUTION_SCHEMA_FILENAME
    # Walk from the requested distribution down to its bases, then merge base-first.
    stack: list[str] = []
    seen_chain: set[str] = set()
    while current is not None:
        if current in seen_chain:
            cycle = [*visiting, current]
            raise BuildError(
                f"extends cycle detected: {' -> '.join(cycle)}. "
                "Break the chain by removing an 'extends' entry."
            )
        seen_chain.add(current)
        visiting.append(current)
        stack.append(current)
        path = distributions_dir(repo_root) / f"{current}.yaml"
        if not path.is_file():
            raise BuildError(
                f"unknown distribution '{current}': "
                f"no distributions/{current}.yaml "
                f"(known: {', '.join(list_named_distributions(repo_root)) or '(none)'})."
            )
        if schema_file.is_file():
            try:
                schema = json.loads(schema_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise BuildError(f"Cannot read schema {schema_file}: {exc}") from exc
            data = _read_yaml_mapping(path, what=f"Named distribution '{current}'")
            try:
                validate_against_schema(data, schema)
            except Exception as exc:
                raise BuildError(f"Named distribution {path}: {exc}") from exc
        extends, _sources, platform = _parse_named_file(
            path, what=f"Named distribution '{current}'"
        )
        if platform is not None:
            check_platform(
                f"named distribution '{current}' platform range",
                platform,
                platform_version(),
                origin=path,
            )
        current = extends
    chain = list(reversed(stack))
    for dist_name in chain:
        path = distributions_dir(repo_root) / f"{dist_name}.yaml"
        _extends, sources, _platform = _parse_named_file(
            path, what=f"Named distribution '{dist_name}'"
        )
        for source in sources:
            if source.kind == "builtin" and not (repo_root / "modules" / source.name).is_dir():
                message = (
                    f"named distribution '{dist_name}' lists missing module "
                    f"'{source.name}': no modules/{source.name}/ in this checkout."
                )
                if strict:
                    raise BuildError(message + " (--strict fails on missing named entries).")
                typer.echo(f"warning: {message} Skipping.")
                continue
            if source.name in merged and merged[source.name] != source:
                raise BuildError(
                    f"named distribution '{dist_name}' lists module '{source.name}' "
                    "with a different source than its base: "
                    "give one source for each module."
                )
            if source.name not in merged:
                merged[source.name] = source
                origins[source.name] = f"named distribution '{dist_name}'"
    return list(merged.values()), origins, chain


def flatten_module_args(values: list[str] | str | None) -> list[str]:
    """Flatten repeatable ``--modules``/``--without`` args (comma lists)."""
    if values is None:
        return []
    items: list[str] = values if isinstance(values, list) else [values]
    flattened: list[str] = []
    for value in items:
        flattened.extend(parse_module_csv(value))
    # Preserve order, drop duplicates.
    seen: set[str] = set()
    ordered: list[str] = []
    for name in flattened:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def collect_explicit_sources(
    deploy_dist: Distribution,
    named_sources: list[ModuleSource],
    named_origins: dict[str, str],
    *,
    modules_flags: list[str],
    repo_root: Path,
) -> tuple[list[ModuleSource], dict[str, str]]:
    """Merge named + deploy + ``--modules`` sources with origins (ARCH 9.13).

    Order: named distribution, then deploy ``modules:``, then ``--flags``.
    Same-name different-source entries are errors. ``--modules`` names absent
    from both become ``builtin`` entries when ``modules/<name>/`` exists.
    ``core`` is the kernel and is never listed (§9.11): naming it anywhere
    is an error.
    """
    for source in (*named_sources, *deploy_dist.modules):
        if source.name == "core":
            raise BuildError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from 'modules'."
            )
    for mod_name in modules_flags:
        if mod_name == "core":
            raise BuildError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from '--modules'."
            )
    combined: dict[str, ModuleSource] = {}
    origins: dict[str, str] = {}
    for source in named_sources:
        combined[source.name] = source
        origins[source.name] = named_origins.get(source.name, "named distribution")
    for source in deploy_dist.modules:
        if source.name in combined and combined[source.name] != source:
            raise BuildError(
                f"deploy manifest lists module '{source.name}' with a different "
                f"source than {origins[source.name]}: give one source for each module."
            )
        if source.name not in combined:
            combined[source.name] = source
            origins[source.name] = "deploy manifest"
    if modules_flags:
        repo_modules = {p.name for p in (Path(repo_root) / "modules").glob("*") if p.is_dir()}
        known = sorted(set(combined) | repo_modules)
        for mod_name in modules_flags:
            if mod_name in combined:
                origins[mod_name] = "--modules flag"
                continue
            if (Path(repo_root) / "modules" / mod_name).is_dir():
                combined[mod_name] = ModuleSource(name=mod_name, kind="builtin")
                origins[mod_name] = "--modules flag"
            else:
                raise BuildError(
                    f"unknown module '{mod_name}': known modules are "
                    f"{', '.join(known) or '(none)'}."
                )
    if "core" in combined:
        raise BuildError(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); remove it from 'modules'."
        )
    # Deploy defaults may name modules from the named base: validate now.
    for mod_name in deploy_dist.enabled_for_new_tenants:
        if mod_name == "core":
            raise BuildError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from"
                " 'defaults.enabled_for_new_tenants'."
            )
        if mod_name not in combined:
            raise BuildError(
                f"Distribution manifest {deploy_dist.name}: "
                f"'defaults.enabled_for_new_tenants' names unknown module "
                f"'{mod_name}' (not in 'modules' or its base distribution)."
            )
    return list(combined.values()), origins


def apply_module_selection(
    dist: Distribution,
    fetched: dict[str, FetchedModule],
    *,
    modules: list[str] | None = None,
    without: list[str] | None = None,
    origins: dict[str, str] | None = None,
    repo_root: Path | None = None,
) -> tuple[Distribution, list[str], dict[str, FetchedModule]]:
    """Filter a fetched distribution to ``--modules``/``--without`` (ARCH 9.11, 9.13).

    Resolution order: named distribution, then deploy ``modules:``, then
    ``--modules``, then ``--without``; dependencies and auto-install bridges
    are added last. ``core`` is the kernel and is never listed (§9.11):
    naming it in ``--modules`` or ``--without`` is an error.
    Excluding a module another kept module hard-depends on fails naming both;
    naming the same module in ``--modules`` and ``--without`` fails.
    ``origins`` (when given) is updated with the reason each module is kept.
    Returns the filtered distribution, dependency order, and fetched modules.
    """
    wanted = list(modules) if modules else []
    excluded = list(without) if without else []
    for name in (*wanted, *excluded):
        if name == "core":
            raise BuildError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from '--modules'/'--without'."
            )
    local_origins: dict[str, str] = origins if origins is not None else {}
    overlap = set(wanted) & set(excluded)
    if overlap:
        name = sorted(overlap)[0]
        raise BuildError(
            f"module '{name}' is both included (--modules) and excluded (--without): remove one."
        )
    if not wanted and not excluded:
        order = resolve_distribution(fetched)
        if origins is not None:
            for mod_name in order:
                local_origins.setdefault(mod_name, "deploy manifest")
        return dist, order, fetched
    repo_modules: set[str] = set()
    if repo_root is not None:
        modules_dir = Path(repo_root) / "modules"
        if modules_dir.is_dir():
            repo_modules = {p.name for p in modules_dir.iterdir() if p.is_dir()}
    known = sorted(set(fetched) | repo_modules) if repo_root is not None else sorted(fetched)
    for name in wanted:
        if name not in fetched and name not in repo_modules:
            raise BuildError(
                f"unknown module '{name}': known modules are {', '.join(known) or '(none)'}."
            )
    # Excluding an absent module is a no-op (ARCH 9.13): warn and ignore so
    # `--without webhooks` works before the webhooks extraction lands and
    # after it is removed. `--modules` unknown still fails above.
    filtered_excluded: list[str] = []
    for name in excluded:
        if name not in fetched and name not in repo_modules:
            typer.echo(f"warning: --without '{name}' matches no known module; ignoring.")
            continue
        filtered_excluded.append(name)
    excluded = filtered_excluded
    # Auto-fetch explicit ``--modules`` names that live in the repo but were
    # not listed (ARCH 9.13: explicit list combinable with any base).
    if repo_root is not None:
        for name in wanted:
            if name not in fetched and name in repo_modules:
                source_dir = Path(repo_root) / "modules" / name
                try:
                    auto_manifest = load_manifest(source_dir / "module.yaml")
                except Exception as exc:
                    raise BuildError(f"Module '{name}': invalid module.yaml: {exc}") from exc
                fetched[name] = FetchedModule(
                    name=name,
                    version=auto_manifest.version,
                    kind="builtin",
                    source_dir=source_dir,
                    pin={},
                    frontend_package=auto_manifest.frontend_package,
                    has_backend=(source_dir / "backend").is_dir()
                    or auto_manifest.python_package is not None,
                )
                local_origins[name] = "--modules flag"
    # The kernel is never fetched (§9.11): no implicit entry, no legacy path.
    selected: set[str] = set(wanted) if wanted else set(fetched)
    # When only --without is given, `selected` starts as every fetched module.
    # Explicit --modules names already auto-fetched above, so they are in fetched.
    selected -= set(excluded)
    manifests = _load_fetched_manifests(fetched)
    # Transitive closure over required + present-optional dependencies.
    # Missing builtin deps are auto-fetched when the repo has them (ARCH 9.13:
    # dependencies are added last); otherwise the missing-module error names
    # the manifest to fix. Origins record the first parent that pulled them.
    closure = set(selected)
    stack = list(selected)
    while stack:
        current = stack.pop()
        manifest: ModuleManifest | None = manifests.get(current)
        if manifest is None:
            continue
        for req in (*manifest.requirements, *manifest.optional_requirements):
            dep = req.name
            if dep == "core":
                continue  # implicit kernel dependency (§9.11).
            is_required = any(dep == r.name for r in manifest.requirements)
            if dep not in fetched:
                if repo_root is not None and (Path(repo_root) / "modules" / dep).is_dir():
                    source_dir = Path(repo_root) / "modules" / dep
                    try:
                        dep_manifest = load_manifest(source_dir / "module.yaml")
                    except Exception as exc:
                        raise BuildError(f"Module '{dep}': invalid module.yaml: {exc}") from exc
                    fetched[dep] = FetchedModule(
                        name=dep,
                        version=dep_manifest.version,
                        kind="builtin",
                        source_dir=source_dir,
                        pin={},
                        frontend_package=dep_manifest.frontend_package,
                        has_backend=(source_dir / "backend").is_dir()
                        or dep_manifest.python_package is not None,
                    )
                    manifests[dep] = dep_manifest
                    local_origins.setdefault(dep, f"dependency of '{current}'")
                elif is_required:
                    raise BuildError(
                        f"module '{current}' needs missing module '{dep}': "
                        f"add it to 'modules' in the distribution manifest."
                    )
                else:
                    continue
            if dep not in closure:
                closure.add(dep)
                local_origins.setdefault(dep, f"dependency of '{current}'")
                stack.append(dep)
    # Auto-install bridges among the fetched set (ARCH 9.11): a bridge whose
    # triggers are all selected joins the build even when not listed.
    try:
        bridges = resolve_auto_install(closure, manifests)
    except Exception:
        bridges = set()
    for bridge in sorted(bridges):
        if bridge in closure or bridge in excluded:
            continue
        if bridge in fetched:
            closure.add(bridge)
            triggers = manifests[bridge].auto_install_triggers()
            detail = f" (triggers: {', '.join(triggers)})" if triggers else ""
            local_origins.setdefault(bridge, f"bridge{detail}")
    # Bridges that live in the repo but were never fetched join too.
    if repo_root is not None:
        changed = True
        while changed:
            changed = False
            try:
                pending = resolve_auto_install(closure, manifests)
            except Exception:
                pending = set()
            # Also scan repo modules not yet fetched: load their manifests
            # cheaply to find bridges whose triggers are met.
            for candidate in sorted(repo_modules - set(fetched)):
                if candidate in closure or candidate in excluded:
                    continue
                candidate_dir = Path(repo_root) / "modules" / candidate
                try:
                    candidate_manifest = load_manifest(candidate_dir / "module.yaml")
                except Exception:
                    continue
                triggers = candidate_manifest.auto_install_triggers()
                if not triggers:
                    continue
                required = set(candidate_manifest.required_names) | {
                    req.name
                    for req in candidate_manifest.optional_requirements
                    if req.name in manifests or req.name in repo_modules
                }
                if all(t in closure for t in triggers) and all(d in closure for d in required):
                    fetched[candidate] = FetchedModule(
                        name=candidate,
                        version=candidate_manifest.version,
                        kind="builtin",
                        source_dir=candidate_dir,
                        pin={},
                        frontend_package=candidate_manifest.frontend_package,
                        has_backend=(candidate_dir / "backend").is_dir()
                        or candidate_manifest.python_package is not None,
                    )
                    manifests[candidate] = candidate_manifest
                    closure.add(candidate)
                    detail = f" (triggers: {', '.join(triggers)})" if triggers else ""
                    local_origins.setdefault(candidate, f"bridge{detail}")
                    changed = True
            for bridge in sorted(pending):
                if bridge in closure or bridge in excluded or bridge not in fetched:
                    continue
                closure.add(bridge)
                triggers = manifests[bridge].auto_install_triggers()
                detail = f" (triggers: {', '.join(triggers)})" if triggers else ""
                local_origins.setdefault(bridge, f"bridge{detail}")
                changed = True
    pulled_back = closure & set(excluded)
    if pulled_back:
        missing = sorted(pulled_back)[0]
        chain: list[str] | None = None
        # Name both sides: the kept module that needs it and the excluded one.
        keeper: str | None = None
        for start in sorted(selected):
            chain = _dependency_chain(manifests, start, missing)
            if chain is not None:
                keeper = start
                break
        detail = f" (chain: {' -> '.join(chain)})" if chain else ""
        if keeper is not None:
            raise BuildError(f"cannot exclude '{missing}': module '{keeper}' needs it{detail}.")
        raise BuildError(f"cannot exclude '{missing}': another selected module needs it{detail}.")
    selected = closure
    filtered_fetched = {name: fetched[name] for name in selected}
    order = resolve_distribution(filtered_fetched)
    # Keep every selected module in the filtered manifest, synthesising a
    # builtin source for deps/bridges auto-fetched from the repo (ARCH 9.13:
    # dependencies are added last and may not have been listed).
    by_name = {source.name: source for source in dist.modules}
    filtered_sources_list: list[ModuleSource] = []
    for mod_name in order:
        if mod_name in by_name:
            filtered_sources_list.append(by_name[mod_name])
        elif mod_name in fetched:
            filtered_sources_list.append(ModuleSource(name=mod_name, kind="builtin"))
    filtered_sources = tuple(filtered_sources_list)
    filtered_enabled = tuple(name for name in dist.enabled_for_new_tenants if name in selected)
    filtered = Distribution(
        name=dist.name,
        version=dist.version,
        platform=dist.platform,
        modules=filtered_sources,
        remote_modules=dist.remote_modules,
        enabled_for_new_tenants=filtered_enabled,
        registry=dist.registry,
        image_name=dist.image_name,
        platforms=dist.platforms,
        extends=dist.extends,
    )
    return filtered, order, filtered_fetched


def kernel_route_paths_best_effort() -> tuple[set[str] | None, str | None]:
    """Kernel route paths via the API app, or ``(None, reason)`` when unavailable.

    ``erp build`` runs offline without a database, and the API app builds
    without one too (``create_app`` only pools on serve), so the kernel
    shadow rule (§9.11) is checked whenever ``erp_api`` is importable.
    When it is not, module-module collisions and the reserved namespace
    still fail the build; only the kernel overlap is skipped, with a
    warning naming why.
    """
    try:
        from erp_api.main import create_app
    except ImportError as exc:
        return None, f"erp_api is not importable ({exc})"
    try:
        from fastapi.routing import APIRoute

        app = create_app(module_routers=())
        paths = {route.path for route in app.routes if isinstance(route, APIRoute) and route.path}
    except Exception as exc:
        return None, f"cannot build the kernel app ({exc})"
    return paths, None


def check_api_prefix_collisions(order: list[str], fetched: dict[str, FetchedModule]) -> None:
    """Fail the build on any ``api_prefix`` collision (issue #221, §9.11).

    Validates the final selected set (after ``--without`` exclusions), so
    excluding a colliding module un-breaks the build. A collision names
    both owners. The kernel shadow rule needs the kernel routes: they come
    from a module-free app build when ``erp_api`` is importable, otherwise
    the check degrades to module-module collisions with a warning.
    """
    manifests = _load_fetched_manifests(fetched)
    selected = {name: manifests[name] for name in order if name in manifests}
    kernel_paths, reason = kernel_route_paths_best_effort()
    if kernel_paths is None:
        typer.echo(
            f"warning: skipping the api_prefix kernel-shadow check ({reason}); "
            "module-module collisions are still enforced."
        )
        kernel_paths = set()
    try:
        validate_api_prefixes(selected, kernel_paths)
    except ApiPrefixCollisionError as exc:
        raise BuildError(f"distribution build failed: {exc}") from exc


def check_metadata(fetched: dict[str, FetchedModule]) -> None:
    """Statically check metadata: entities parse, patch targets resolve.

    This is the offline half of ``metadata compile --check``: it catches
    unknown patch targets and unparsable files without a database. The full
    compile still runs in the ``migrate`` job and CI.
    """
    entities: dict[str, Path] = {}
    views: dict[str, Path] = {}
    for name in sorted(fetched):
        source_dir = fetched[name].source_dir
        for entity_file in sorted((source_dir / "metadata" / "entities").glob("*.yaml")):
            data = _read_yaml_mapping(entity_file, what="Entity metadata")
            entity = data.get("entity")
            module = data.get("module")
            if not isinstance(entity, str) or not entity:
                raise BuildError(
                    f"Entity metadata {entity_file} must set 'entity' to a non-empty string."
                )
            if not isinstance(module, str) or not module:
                raise BuildError(
                    f"Entity metadata {entity_file} must set 'module' to a non-empty string."
                )
            key = f"{module}.{entity}"
            if key in entities:
                raise BuildError(
                    f"Entity {key} is defined twice ({entities[key]} and {entity_file})."
                )
            entities[key] = entity_file
        for view_file in sorted((source_dir / "metadata" / "views").glob("*.yaml")):
            data = _read_yaml_mapping(view_file, what="View metadata")
            view = data.get("view")
            if not isinstance(view, str) or not view:
                raise BuildError(
                    f"View metadata {view_file} must set 'view' to a non-empty string."
                )
            owner = data.get("module")
            if owner is not None and owner != name:
                raise BuildError(
                    f"View metadata {view_file} declares module '{owner}' "
                    f"but lives in module '{name}'."
                )
            key = f"{name}.{view}"
            if key in views:
                raise BuildError(f"View {key} is defined twice ({views[key]} and {view_file}).")
            views[key] = view_file
    for name in sorted(fetched):
        source_dir = fetched[name].source_dir
        schema_file = find_schema(source_dir, PATCH_SCHEMA_FILENAME)
        for patch_file in sorted((source_dir / "metadata" / "patches").glob("*.yaml")):
            data = _read_yaml_mapping(patch_file, what="Metadata patch")
            target = data.get("target")
            if not isinstance(target, str) or not target:
                raise BuildError(
                    f"Metadata patch {patch_file} must set 'target' to a non-empty "
                    "string like 'crm.Customer'."
                )
            if schema_file is not None:
                try:
                    schema = json.loads(schema_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise BuildError(f"Cannot read schema {schema_file}: {exc}") from exc
                try:
                    validate_against_schema(data, schema)
                except Exception as exc:
                    raise BuildError(f"Metadata patch {patch_file} is invalid: {exc}") from exc
            if "operations" in data:
                if target not in views:
                    known = ", ".join(sorted(views)) or "<none>"
                    raise BuildError(
                        f"Metadata patch {patch_file} targets unknown view '{target}'. "
                        f"Known views in this distribution: {known}."
                    )
            elif target not in entities:
                known = ", ".join(sorted(entities)) or "<none>"
                raise BuildError(
                    f"Metadata patch {patch_file} targets unknown entity '{target}'. "
                    f"Known entities in this distribution: {known}."
                )


def manifest_sha256(manifest_path: Path) -> str:
    """Content hash of the manifest file, stored in the lockfile."""
    return hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def write_lock(
    lock_path: Path,
    *,
    manifest_path: Path,
    dist: Distribution,
    order: list[str],
    fetched: dict[str, FetchedModule],
    origins: dict[str, str] | None = None,
    base_distribution: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Write ``justerp.lock`` and return the lock data (issue #253 records deps)."""
    per_module, _ = (
        collect_module_python_requirements(order, fetched, repo_root)
        if repo_root is not None
        else ({}, {})
    )
    manifests = _load_fetched_manifests(fetched)
    modules: dict[str, dict[str, Any]] = {}
    for name in order:
        entry: dict[str, Any] = {"kind": fetched[name].kind, **fetched[name].pin}
        if name in per_module:
            entry["python_requirements"] = per_module[name]
        manifest = manifests.get(name)
        if manifest is not None and manifest.system_dependencies:
            entry["system_dependencies"] = {"debian": list(manifest.system_dependencies)}
        modules[name] = entry
    data: dict[str, Any] = {
        "lockVersion": 1,
        "manifest": manifest_path.name,
        "manifest_sha256": manifest_sha256(manifest_path),
        "distribution": dist.name,
        "distribution_version": dist.version,
        "platform": platform_version(),
        "modules": modules,
    }
    if base_distribution is not None:
        data["base_distribution"] = base_distribution
    if origins is not None:
        data["origins"] = {name: origins.get(name, "deploy manifest") for name in order}
    lock_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return data


def load_lock(lock_path: Path) -> dict[str, Any] | None:
    """Read the lockfile, or return ``None`` when it does not exist."""
    if not lock_path.is_file():
        return None
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"Cannot read lockfile {lock_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise BuildError(f"Lockfile {lock_path} must be a JSON object.")
    return data


def check_lock_fresh(
    lock: dict[str, Any] | None,
    *,
    lock_path: Path,
    manifest_path: Path,
    dist: Distribution,
    fetched: dict[str, FetchedModule],
) -> None:
    """Fail when the lockfile is missing or no longer matches the manifest."""
    if lock is None:
        raise BuildError(
            f"--frozen needs {lock_path}, which does not exist. "
            "Run `erp build` without --frozen first."
        )
    _ = dist
    problems: list[str] = []
    if lock.get("manifest_sha256") != manifest_sha256(manifest_path):
        problems.append("the manifest changed")
    if lock.get("platform") != platform_version():
        problems.append(f"the platform moved ({lock.get('platform')} != {platform_version()})")
    raw_locked = lock.get("modules")
    locked = raw_locked if isinstance(raw_locked, dict) else {}
    if set(locked) != set(fetched):
        problems.append("the module set changed")
    else:
        for name, fetched_module in fetched.items():
            want = {"kind": fetched_module.kind, **fetched_module.pin}
            have = locked[name]
            # Locks written by old releases store exactly kind+pin; new locks
            # add an `origins` top-level map (and never per-module `origin`), plus
            # informational `python_requirements`/`system_dependencies` (issue #253),
            # so strip informational keys before comparing for freshness.
            if isinstance(have, dict):
                have = {
                    k: v
                    for k, v in have.items()
                    if k not in ("origin", "python_requirements", "system_dependencies")
                }
            if have != want:
                problems.append(f"module '{name}' changed")
                break
    if problems:
        raise BuildError(
            f"Lockfile {lock_path} is stale ({'; '.join(problems)}). "
            "Run `erp build` without --frozen to refresh it."
        )


def backend_tag(dist: Distribution) -> str:
    """Image tag for the api/worker/migrate image."""
    return f"{dist.registry}/{dist.image_name}-backend:{dist.version}"


def web_tag(dist: Distribution) -> str:
    """Image tag for the web image."""
    return f"{dist.registry}/{dist.image_name}-web:{dist.version}"


def _header(dist: Distribution) -> str:
    return (
        f"Generated by `erp build` for distribution '{dist.name}' — do not edit. "
        "Regenerate with `erp build`."
    )


def _ctx_path(prefix: str, *parts: str) -> str:
    """Join a repo-context-relative path (empty prefix = context root)."""
    return "/".join([prefix, *parts]) if prefix else "/".join(parts)


def _copy_lines(
    order: list[str], fetched: dict[str, FetchedModule], staging_prefix: str
) -> list[str]:
    """Docker COPY lines staging non-builtin modules under the staging dir."""
    return [
        f"COPY {staging_prefix}/modules/{name} ./modules/{name}"
        for name in order
        if fetched[name].kind != "builtin"
    ]


def _normalize_python_name(name: str) -> str:
    """Normalize a Python distribution name (PEP 503)."""
    return name.strip().lower().replace("_", "-").replace(".", "-")


def _module_pyproject_dependencies(source_dir: Path) -> list[str]:
    """Third-party ``project.dependencies`` from a module's pyproject (issue #253).

    Looks for ``backend/pyproject.toml`` then ``pyproject.toml``; returns []
    when the module ships no Python package. Workspace siblings (``erp-core``
    and friends, provided by the platform) are filtered by the caller.
    """
    for candidate in (source_dir / "backend" / "pyproject.toml", source_dir / "pyproject.toml"):
        if not candidate.is_file():
            continue
        try:
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return []
        project = data.get("project")
        if not isinstance(project, dict):
            return []
        raw = project.get("dependencies", [])
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if isinstance(item, str) and str(item).strip()]
    return []


def _workspace_python_names(repo_root: Path) -> set[str]:
    """Distribution names of every workspace member (provided by the platform)."""
    names: set[str] = set()
    try:
        root = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
        members = root["tool"]["uv"]["workspace"]["members"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return names
    candidates: list[str] = []
    for member in members:
        if not isinstance(member, str):
            continue
        if member.endswith("/*"):
            for path in sorted((repo_root / member[:-2]).glob("*")):
                if path.is_dir() and (path / "pyproject.toml").is_file():
                    candidates.append(str(path.relative_to(repo_root)))
        else:
            candidates.append(member)
    for candidate in candidates:
        pyproject = repo_root / candidate / "pyproject.toml"
        # ``backend/pyproject.toml`` layout (custom modules) holds the name one level down.
        backend_pyproject = repo_root / candidate / "backend" / "pyproject.toml"
        for path in (pyproject, backend_pyproject):
            if not path.is_file():
                continue
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            project = data.get("project")
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                names.add(_normalize_python_name(str(project["name"])))
    return names


def _uv_lock_packages(repo_root: Path) -> dict[str, dict[str, Any]]:
    """``uv.lock`` packages by normalized name: ``{version, hashes}`` (issue #253)."""
    lock = repo_root / "uv.lock"
    try:
        text = lock.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        import tomllib as _tomllib

        data = _tomllib.loads(text)
    except Exception:
        return {}
    packages: dict[str, dict[str, Any]] = {}
    raw = data.get("package")
    if not isinstance(raw, list):
        return {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        hashes: list[str] = []
        sdist = entry.get("sdist")
        if isinstance(sdist, dict) and isinstance(sdist.get("hash"), str):
            hashes.append(str(sdist["hash"]))
        wheels = entry.get("wheels")
        if isinstance(wheels, list):
            for wheel in wheels:
                if isinstance(wheel, dict) and isinstance(wheel.get("hash"), str):
                    hashes.append(str(wheel["hash"]))
        packages[_normalize_python_name(name)] = {"version": version, "hashes": hashes}
    return packages


def collect_module_python_requirements(
    order: list[str],
    fetched: dict[str, FetchedModule],
    repo_root: Path | None,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
    """Per-module pinned third-party requirements, resolved against ``uv.lock``.

    Returns ``(per_module, pinned)``: ``per_module[module]`` maps distribution
    name to the locked version, ``pinned[name]`` carries ``version`` + ``hashes``
    for Dockerfile generation. Workspace siblings are excluded (provided by
    the platform); modules without a pyproject contribute nothing. Package-kind
    modules (fetched wheels) are installed as artifacts with their own hash
    (see ``render_backend_requirements``) and contribute no third-party pins here.
    """
    if repo_root is None:
        return {}, {}
    provided = _workspace_python_names(repo_root)
    locked = _uv_lock_packages(repo_root)
    per_module: dict[str, dict[str, str]] = {}
    pinned: dict[str, dict[str, Any]] = {}
    for name in order:
        fetched_module = fetched[name]
        if fetched_module.kind == "package":
            continue
        raw_deps = _module_pyproject_dependencies(fetched_module.source_dir)
        resolved: dict[str, str] = {}
        for raw in raw_deps:
            try:
                req = Requirement(raw)
            except Exception:
                continue
            normalized = _normalize_python_name(req.name)
            if normalized in provided:
                continue
            entry = locked.get(normalized)
            if entry is None:
                continue
            resolved[req.name] = str(entry["version"])
            if normalized not in pinned:
                pinned[normalized] = {
                    "name": req.name,
                    "version": str(entry["version"]),
                    "hashes": list(entry["hashes"]),
                }
        if resolved:
            per_module[name] = resolved
    return per_module, pinned


def render_backend_thirdparty_requirements(
    order: list[str],
    fetched: dict[str, FetchedModule],
    repo_root: Path | None,
) -> str | None:
    """Pinned third-party requirements for selected modules (issue #253).

    Every line is ``name==locked-version`` with the ``uv.lock`` hashes, so
    ``erp build`` installs exactly what the platform lock resolved — versions
    cannot drift, and an unselected module's libraries never appear. Returns
    ``None`` when no selected module needs a third-party library.
    """
    _, pinned = collect_module_python_requirements(order, fetched, repo_root)
    if not pinned:
        return None
    lines: list[str] = []
    for normalized in sorted(pinned):
        entry = pinned[normalized]
        lines.append(f"{entry['name']}=={entry['version']} \\")
        for digest in sorted(set(entry["hashes"])):
            lines.append(f"    --hash={digest}")
    if not lines:
        return None
    return "".join(f"{line}\n" for line in lines)


def collect_system_dependencies(
    order: list[str],
    fetched: dict[str, FetchedModule],
) -> list[str]:
    """Sorted Debian packages for the selected modules (issue #253)."""
    manifests = _load_fetched_manifests(fetched)
    seen: dict[str, None] = {}
    for name in order:
        manifest = manifests.get(name)
        if manifest is None:
            continue
        for package in manifest.system_dependencies:
            seen.setdefault(package)
    return sorted(seen)


def render_backend_requirements(
    order: list[str], fetched: dict[str, FetchedModule], staging_prefix: str
) -> str | None:
    """Pip requirements for module backends the image sync does not install.

    ``uv sync --package erp-api ...`` installs only the platform packages
    and their dependencies, so a listed module that ships its own Python
    package is installed here from the module path (a wheel is built from
    that path during the image build, exactly like ``path`` sources).
    Builtins without a ``pyproject.toml`` need nothing: their code is the
    platform itself.
    """
    lines: list[str] = []
    for name in order:
        fetched_module = fetched[name]
        if not fetched_module.has_backend:
            continue
        if fetched_module.kind == "builtin":
            source_dir = fetched_module.source_dir
            if (source_dir / "backend" / "pyproject.toml").is_file():
                lines.append(f"./modules/{name}/backend")
            elif (source_dir / "pyproject.toml").is_file():
                lines.append(f"./modules/{name}")
            # else: platform-provided backend.
            continue
        if fetched_module.kind == "package":
            artifact = fetched_module.pin.get("artifact", "")
            sha256 = fetched_module.pin.get("sha256", "")
            if artifact and sha256:
                lines.append(f"./{staging_prefix}/artifacts/{artifact} \\")
                lines.append(f"    --hash=sha256:{sha256}")
            else:
                lines.append(fetched_module.pin.get("spec", name))
        else:
            lines.append(f"./modules/{name}/backend")
    if not lines:
        return None
    return "".join(f"{line}\n" for line in lines)


def _covered(candidate: str, prefixes: tuple[str, ...]) -> bool:
    """Whether a workspace member is copied by the main builder COPY lines."""
    return any(
        candidate == prefix.rstrip("/") or candidate.startswith(prefix) for prefix in prefixes
    )


def _workspace_builder_copies(repo_root: Path) -> tuple[list[str], list[str]]:
    """Builder-only COPY lines completing the uv/pnpm workspaces (ARCH 9.11).

    Returns ``(uv_copies, pnpm_copies)``. ``uv sync --locked`` and ``pnpm
    install --frozen-lockfile`` verify the lockfile against the whole
    workspace, so every workspace member must exist in the build context —
    even members the distribution does not ship. These copies land in the
    discarded builder stage only; the runtime stage copies exactly the
    selected modules. Members whose source is copied anyway (platform
    packages, apps, ``modules/``) are skipped. Only manifests are copied
    for pnpm extras: their source is never built with the web filter.
    """
    uv_copies: list[str] = []
    try:
        root = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
        members = root["tool"]["uv"]["workspace"]["members"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        members = []
    covered = ("apps/api", "apps/mcp", "apps/worker", "packages/", "tools/erp-cli", "modules/")
    for member in members:
        if not isinstance(member, str):
            continue
        if member.endswith("/*"):
            candidates = sorted(
                str(p.relative_to(repo_root))
                for p in (repo_root / member[:-2]).glob("*")
                if p.is_dir() and (p / "pyproject.toml").is_file()
            )
        else:
            candidates = [member]
        for candidate in candidates:
            if _covered(candidate, covered):
                continue
            if (repo_root / candidate).is_dir():
                uv_copies.append(f"COPY {candidate} ./{candidate}")
    pnpm_copies: list[str] = []
    try:
        import yaml as _yaml

        workspace = _yaml.safe_load((repo_root / "pnpm-workspace.yaml").read_text(encoding="utf-8"))
        patterns = workspace.get("packages", []) if isinstance(workspace, dict) else []
    except OSError:
        patterns = []
    pnpm_covered = ("packages/", "apps/web", "modules/")
    for pattern in patterns:
        if not isinstance(pattern, str):
            continue
        for path in sorted(repo_root.glob(pattern)):
            if not path.is_dir() or not (path / "package.json").is_file():
                continue
            candidate = str(path.relative_to(repo_root))
            if _covered(candidate, pnpm_covered):
                continue
            pnpm_copies.append(f"COPY {candidate}/package.json ./{candidate}/package.json")
    return uv_copies, pnpm_copies


def _builder_modules_copy() -> str:
    """Wholesale modules COPY for the builder stage only (ARCH 9.11).

    ``uv sync --locked`` and ``pnpm install --frozen-lockfile`` verify the
    lockfile against the whole workspace, so the builder needs every module
    source present for dependency resolution. The builder stage is discarded:
    the runtime stage copies exactly the selected modules (see
    ``runtime_modules``), so the shipped image contains no other module.
    """
    return (
        "# Builder-only: the full workspace is required for lockfile\n"
        "# resolution (uv/pnpm verify the whole workspace). The runtime\n"
        "# stage below copies exactly the selected modules.\n"
        "COPY modules ./modules\n"
    )


def render_backend_dockerfile(
    dist: Distribution,
    order: list[str],
    fetched: dict[str, FetchedModule],
    out_prefix: str,
    staging_prefix: str,
    repo_root: Path | None = None,
) -> str:
    """Multi-stage Dockerfile: one image for api, worker, and migrate (issue #253)."""
    staged = "".join(f"{line}\n" for line in _copy_lines(order, fetched, staging_prefix))
    extra_uv, _ = _workspace_builder_copies(repo_root) if repo_root is not None else ([], [])
    builtins = _builder_modules_copy() + "".join(f"{line}\n" for line in extra_uv)
    runtime_modules = "".join(
        f"COPY --from=builder /src/modules/{name} ./modules/{name}\n" for name in order
    )
    # Issue #253: third-party Python deps live in each module's own pyproject
    # and are pinned against uv.lock (no drift, none of an unselected module's).
    # They install first with hashes; the module backends themselves install
    # afterwards without --require-hashes (local paths carry no hash, and their
    # deps are already pinned above so pip reuses them instead of resolving fresh).
    thirdparty_block = ""
    if render_backend_thirdparty_requirements(order, fetched, repo_root) is not None:
        third_req = _ctx_path(out_prefix, "backend-thirdparty-requirements.txt")
        thirdparty_block = (
            f"COPY {third_req} ./{third_req}\n"
            "RUN --mount=type=cache,target=/root/.cache/uv \\\n"
            f"  uv pip install --system --require-hashes -r {third_req}\n"
        )
    requirements_block = ""
    if render_backend_requirements(order, fetched, staging_prefix) is not None:
        req = _ctx_path(out_prefix, "backend-requirements.txt")
        requirements_block = (
            f"COPY {req} ./{req}\n"
            "RUN --mount=type=cache,target=/root/.cache/uv \\\n"
            f"  uv pip install --system -r {req}\n"
        )
    # Issue #253: system libraries from selected modules' manifests only.
    system_packages = collect_system_dependencies(order, fetched)
    apt_block = ""
    if system_packages:
        joined = " ".join(system_packages)
        apt_block = (
            "RUN apt-get update && apt-get install -y --no-install-recommends "
            f"{joined} && rm -rf /var/lib/apt/lists/*\n"
        )
    return f"""# {_header(dist)}
# Context: repo root; build with `docker build -f {_ctx_path(out_prefix, "Dockerfile.backend")} .`.
ARG PYTHON_VERSION=3.12
ARG UV_VERSION=0.11.29
FROM ghcr.io/astral-sh/uv:${{UV_VERSION}} AS uv
FROM python:${{PYTHON_VERSION}}-slim-bookworm AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock .python-version ./
COPY packages ./packages
COPY apps/api ./apps/api
COPY apps/mcp ./apps/mcp
COPY apps/worker ./apps/worker
COPY tools/erp-cli ./tools/erp-cli
{builtins}
{staged}RUN --mount=type=cache,target=/root/.cache/uv \\
  uv sync --locked --no-dev --no-editable --package erp-api --package erp-worker --package erp-cli
{thirdparty_block}{requirements_block}FROM python:${{PYTHON_VERSION}}-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
{apt_block}RUN useradd --uid 10000 --create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=builder /app/.venv ./.venv
COPY --from=builder /src/packages ./packages
COPY --from=builder /src/apps ./apps
{runtime_modules}
COPY --from=builder /src/tools/erp-cli ./tools/erp-cli
COPY --from=builder /src/pyproject.toml /src/uv.lock ./
COPY {_ctx_path(out_prefix, "entrypoint.sh")} ./entrypoint.sh
USER app
ENTRYPOINT ["/app/entrypoint.sh"]
"""


def render_entrypoint_sh(dist: Distribution, order: list[str]) -> str:
    """Role switch for the backend image (``$ERP_ROLE``)."""
    _ = order
    return f"""#!/bin/sh
# {_header(dist)}
set -eu
case "${{ERP_ROLE:-api}}" in
  api) exec uvicorn erp_api.main:app --host 0.0.0.0 --port "${{PORT:-8000}}" ;;
  worker) exec python -m erp_worker.main ;;
  migrate) exec erp modules upgrade --all "$@" ;;
  *) echo "unknown ERP_ROLE: $ERP_ROLE (want api|worker|migrate)" >&2; exit 1 ;;
esac
"""


def _frontend_var(name: str) -> str:
    return f"{name.replace('_', ' ').title().replace(' ', '')}Module"


def render_frontend_index(
    dist: Distribution, order: list[str], fetched: dict[str, FetchedModule]
) -> str:
    """Build-time module list for the web app (ARCH 17.5, Phase 1)."""
    _ = dist
    lines = [
        "// GENERATED by `erp build` — do not edit.",
        'import type { FrontendModule } from "@justerp/engine";',
    ]
    variables: list[str] = []
    for name in order:
        package = fetched[name].frontend_package
        if package is None:
            continue
        variable = _frontend_var(name)
        variables.append(variable)
        lines.append(f'import {variable} from "{package}";')
    lines.append("")
    lines.append("/** Every installed frontend module, in module dependency order. */")
    lines.append("export const frontendModules: FrontendModule[] = [")
    lines.extend(f"  {variable}," for variable in variables)
    lines.append("];")
    lines.append("")
    return "\n".join(lines)


def render_web_dockerfile(
    dist: Distribution,
    order: list[str],
    fetched: dict[str, FetchedModule],
    out_prefix: str,
    staging_prefix: str,
    repo_root: Path | None = None,
) -> str:
    """Dockerfile building the React app with the generated module list."""
    staged = "".join(f"{line}\n" for line in _copy_lines(order, fetched, staging_prefix))
    _, extra_pnpm = _workspace_builder_copies(repo_root) if repo_root is not None else ([], [])
    builtins = _builder_modules_copy() + "".join(f"{line}\n" for line in extra_pnpm)
    specs = _extra_frontends(order, fetched)
    wire = (
        "RUN pnpm --filter @justerp/web add " + " ".join(specs) + " --lockfile-only\n"
        if specs
        else ""
    )
    index_src = _ctx_path(out_prefix, "frontend-modules/index.ts")
    return f"""# {_header(dist)}
# Context: repo root. Run `docker build -f {_ctx_path(out_prefix, "Dockerfile.web")} `.
ARG NODE_VERSION=22
# Browser settings baked into the SPA at build time (Vite only exposes
# VITE_*). Defaults are the local-dev values from `.env.example` (the anon
# key is public by design); deployments override with --build-arg. The API
# base URL needs no setting: the app uses a relative baseUrl and the
# bundled nginx proxies /api/ to the compose `api` service.
ARG VITE_SUPABASE_URL=http://127.0.0.1:54321
ARG VITE_SUPABASE_ANON_KEY={_DEMO_ANON_KEY}
FROM node:${{NODE_VERSION}}-bookworm-slim AS builder
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc tsconfig.base.json ./
COPY packages ./packages
COPY apps/web ./apps/web
{builtins}{staged}{wire}COPY {index_src} ./apps/web/src/modules/index.ts
RUN --mount=type=cache,target=/root/.cache/pnpm \\
  pnpm install --frozen-lockfile --filter @justerp/web...
RUN pnpm --filter @justerp/web build

FROM nginx:alpine AS runtime
COPY --from=builder /src/apps/web/dist /usr/share/nginx/html
COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
"""


def render_compose(
    dist: Distribution,
    order: list[str],
    fetched: dict[str, FetchedModule],
    out_prefix: str,
    build_context: str | None,
) -> str:
    """Compose stack running the distribution against local Supabase.

    Environment variables match the settings classes exactly: the api reads
    ``ENGINE_DATABASE_URL`` (``erp_core.db.EngineSettings``) plus the
    ``JWT_*`` JWKS settings (``erp_core.auth.JwtSettings``); the worker
    reads ``WORKER_*`` (``erp_worker.dispatcher.DispatcherSettings``) plus
    the engine DB its job handlers use; ``migrate`` takes the admin
    ``DATABASE_URL`` (``erp modules upgrade --database-url``). Every name is
    covered by ``test_generated_compose_uses_known_variables``.
    """
    _ = fetched
    engine_default = "postgresql://erp_engine:postgres@host.docker.internal:54322/postgres"
    worker_default = "postgresql://erp_worker:postgres@host.docker.internal:54322/postgres"
    admin_default = "postgresql://postgres:postgres@host.docker.internal:54322/postgres"
    supabase_default = "http://host.docker.internal:54321"
    jwks_default = "http://host.docker.internal:54321/auth/v1/.well-known/jwks.json"
    backend_dockerfile = _ctx_path(out_prefix, "Dockerfile.backend")
    web_dockerfile = _ctx_path(out_prefix, "Dockerfile.web")
    # `docker compose up --build` works out of the box when the out dir is
    # inside the build context; otherwise the compose file is deploy-only
    # (images come from the registry after `erp build --push`).
    api_build = (
        f"    build:\n      context: {build_context}\n      dockerfile: {backend_dockerfile}\n"
        if build_context is not None
        else ""
    )
    web_build = (
        f"    build:\n      context: {build_context}\n      dockerfile: {web_dockerfile}\n"
        if build_context is not None
        else ""
    )
    modules_comment = ", ".join(order)
    return f"""# {_header(dist)}
# Modules: {modules_comment}.
# Starts a working stack against a local `supabase start` (Postgres 54322,
# API 54321 on the host, reached from containers via host.docker.internal).
# JWT_ISS must equal the `iss` claim the local stack mints
# (GOTRUE_JWT_ISSUER=http://127.0.0.1:54321/auth/v1); JWT_JWKS_URL only needs
# to be reachable from inside the container. Passwords below are the
# `.env.example` local-dev defaults; deployments override every variable
# from their secrets manager. Run the database upgrade once with
# `docker compose run --rm migrate` (never against a shared database).
name: {dist.name}
services:
  api:
    image: {backend_tag(dist)}
{api_build}    environment:
      ERP_ROLE: api
      ENGINE_DATABASE_URL: ${{ENGINE_DATABASE_URL:-{engine_default}}}
      SUPABASE_URL: ${{SUPABASE_URL:-{supabase_default}}}
      JWT_JWKS_URL: ${{JWT_JWKS_URL:-{jwks_default}}}
      JWT_AUD: ${{JWT_AUD:-authenticated}}
      JWT_ISS: ${{JWT_ISS:-http://127.0.0.1:54321/auth/v1}}
    ports:
      - "8000:8000"
    depends_on:
      - rustfs
  worker:
    image: {backend_tag(dist)}
    environment:
      ERP_ROLE: worker
      WORKER_DATABASE_URL: ${{WORKER_DATABASE_URL:-{worker_default}}}
      ENGINE_DATABASE_URL: ${{ENGINE_DATABASE_URL:-{engine_default}}}
    depends_on:
      - api
  web:
    image: {web_tag(dist)}
{web_build}    ports:
      - "8080:80"
    depends_on:
      - api
  migrate:
    image: {backend_tag(dist)}
    environment:
      ERP_ROLE: migrate
      DATABASE_URL: ${{DATABASE_URL:-{admin_default}}}
    restart: "no"
  rustfs:
    image: rustfs/rustfs:1.0.4
    command: ["--console-address", ":9001"]
    ports:
      - "9000:9000"
    volumes:
      - rustfs-data:/data
volumes:
  rustfs-data:
"""


def render_helm_values(
    dist: Distribution,
    order: list[str],
    fetched: dict[str, FetchedModule],
    lock: dict[str, Any],
) -> str:
    """Values for the ``deploy/helm/justerp`` chart (ARCH 21)."""
    locked_modules = lock.get("modules", {})
    module_entries = []
    for name in order:
        pin = locked_modules.get(name, {"kind": fetched[name].kind})
        module_entries.append({"name": name, **pin})
    values: dict[str, Any] = {
        "distribution": {
            "name": dist.name,
            "version": dist.version,
            "platform": platform_version(),
        },
        "backend": {
            "repository": f"{dist.registry}/{dist.image_name}-backend",
            "tag": dist.version,
        },
        "web": {"repository": f"{dist.registry}/{dist.image_name}-web", "tag": dist.version},
        "modules": module_entries,
        "enabledForNewTenants": list(dist.enabled_for_new_tenants),
        "remoteModules": [{"url": url} for url in dist.remote_modules],
        "supabase": {"url": "", "jwtSecretRef": "supabase-jwt"},
        "rustfs": {"enabled": False},
    }
    header = f"# {_header(dist)}\n"
    dumped: str = yaml.safe_dump(values, sort_keys=True)
    return header + dumped + "\n"


def _stage_sources(order: list[str], fetched: dict[str, FetchedModule], *, staging: Path) -> None:
    """Copy non-builtin sources and package artifacts under the out dir."""
    if staging.is_dir():
        _remove_tree(staging, what="stale staging dir")
    for name in order:
        fetched_module = fetched[name]
        if fetched_module.kind in ("path", "git"):
            dest = staging / "modules" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copytree(fetched_module.source_dir, dest)
            except Exception as exc:
                raise BuildError(
                    f"Module '{name}': cannot stage source {fetched_module.source_dir}: {exc}"
                ) from exc
        elif fetched_module.kind == "package":
            artifact = fetched_module.pin.get("artifact")
            if artifact:
                download_dir = fetched_module.source_dir.parent
                candidates = sorted(download_dir.glob(f"{name}-download/*"))
                src = candidates[0] if candidates else download_dir / artifact
                if src.is_file():
                    artifacts_dir = staging / "artifacts"
                    artifacts_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.copy2(src, artifacts_dir / artifact)
                    except OSError as exc:
                        raise BuildError(
                            f"Module '{name}': cannot stage artifact {src}: {exc}"
                        ) from exc


def _docker_build(
    *,
    context: Path,
    dockerfile: Path,
    tag: str,
    platforms: tuple[str, ...],
    push: bool,
) -> None:
    cmd = [
        "docker",
        "buildx",
        "build",
        "--platform",
        ",".join(platforms),
        "-f",
        str(dockerfile),
        "-t",
        tag,
    ]
    cmd.append("--push" if push else "--load")
    cmd.append(str(context))
    try:
        subprocess.run(cmd, check=True, cwd=context)
    except FileNotFoundError as exc:
        raise BuildError("Cannot run 'docker': executable not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        raise BuildError(
            f"docker buildx for {tag} failed with exit code {exc.returncode}."
        ) from exc


def run_build(
    *,
    manifest: Path,
    out: Path | None,
    lock_path: Path | None,
    frozen: bool,
    push: bool,
    repo_root: Path,
    cache_dir: Path,
    modules: list[str] | None = None,
    without: list[str] | None = None,
    distribution: str | None = None,
    strict: bool = False,
    strict_features: bool = False,
) -> dict[str, Path]:
    """Run the full ``erp build`` pipeline; return written file paths.

    Resolution order (ARCH 9.13): named distribution (``extends:`` in the
    deploy file, or ``--distribution``), then deploy ``modules:``, then
    ``--modules``, then ``--without``; dependencies and auto-install bridges
    are added last. The lock file records the resolved set and the origin
    of each entry.
    """
    manifest = manifest.resolve()
    manifest_dir = manifest.parent
    if out is None:
        out = manifest_dir / "build"
    repo_root = repo_root.resolve() if str(repo_root) not in ("", ".") else default_repo_root()
    resolved_lock = lock_path.resolve() if lock_path is not None else manifest_dir / LOCK_FILENAME
    dist = load_distribution(manifest)
    lock = load_lock(resolved_lock)
    # Named distribution base: --distribution overrides extends:, and naming
    # both differently is an error (the operator must pick one base).
    base_name = distribution or dist.extends
    if distribution is not None and dist.extends is not None and distribution != dist.extends:
        raise BuildError(
            f"--distribution '{distribution}' conflicts with deploy manifest "
            f"'extends: {dist.extends}': pass one base distribution."
        )
    named_sources: list[ModuleSource] = []
    named_origins: dict[str, str] = {}
    if base_name is not None:
        named_sources, named_origins, _chain = resolve_named_chain(
            base_name, repo_root, strict=strict
        )
    modules_flags = flatten_module_args(modules)
    without_flags = flatten_module_args(without)
    combined_sources, explicit_origins = collect_explicit_sources(
        dist,
        named_sources,
        named_origins,
        modules_flags=modules_flags,
        repo_root=repo_root,
    )
    merged = Distribution(
        name=dist.name,
        version=dist.version,
        platform=dist.platform,
        modules=tuple(combined_sources),
        remote_modules=dist.remote_modules,
        enabled_for_new_tenants=dist.enabled_for_new_tenants,
        registry=dist.registry,
        image_name=dist.image_name,
        platforms=dist.platforms,
        extends=dist.extends,
    )
    fetched = fetch_modules(
        merged,
        manifest_dir=manifest_dir,
        repo_root=repo_root,
        cache_dir=cache_dir,
        lock=lock,
        frozen=frozen,
    )
    catalog = fetched
    origins: dict[str, str] = dict(explicit_origins)
    merged, order, fetched = apply_module_selection(
        merged,
        fetched,
        modules=modules_flags or None,
        without=without_flags or None,
        origins=origins,
        repo_root=repo_root,
    )
    # Every kept module gets an origin: explicit entries already have one,
    # deps/bridges were added by apply; anything still missing (the no-flag
    # fast path) defaults to the deploy manifest or its named base.
    for mod_name in order:
        if mod_name not in origins:
            origins[mod_name] = explicit_origins.get(mod_name, "deploy manifest")
    check_metadata(fetched)
    check_api_prefix_collisions(order, fetched)
    check_feature_degradation(
        {name: fetched[name] for name in order}, catalog, strict=strict_features
    )
    if frozen:
        check_lock_fresh(
            lock,
            lock_path=resolved_lock,
            manifest_path=manifest,
            dist=merged,
            fetched=fetched,
        )
    else:
        lock = write_lock(
            resolved_lock,
            manifest_path=manifest,
            dist=merged,
            order=order,
            fetched=fetched,
            origins=origins,
            base_distribution=base_name,
            repo_root=repo_root,
        )
    assert lock is not None
    out.mkdir(parents=True, exist_ok=True)
    try:
        out_rel = out.resolve().relative_to(repo_root.resolve())
        out_prefix = "" if out_rel == Path(".") else out_rel.as_posix()
        build_context: str | None = (
            "." if out_rel == Path(".") else "/".join([".."] * len(out_rel.parts))
        )
    except ValueError:
        typer.echo(
            "warning: --out is outside the repository, so the generated Dockerfiles "
            "assume `<repo>/build` layout; build with the out directory inside the context."
        )
        out_prefix = "build"
        build_context = None
    staging_prefix = _ctx_path(out_prefix, "staging")
    staging = out / "staging"
    _stage_sources(order, fetched, staging=staging)
    written = {
        "backend_dockerfile": out / "Dockerfile.backend",
        "web_dockerfile": out / "Dockerfile.web",
        "entrypoint": out / "entrypoint.sh",
        "frontend_index": out / "frontend-modules" / "index.ts",
        "compose": out / "docker-compose.yml",
        "helm_values": out / "helm-values.yaml",
    }
    contents = {
        "backend_dockerfile": render_backend_dockerfile(
            merged, order, fetched, out_prefix, staging_prefix, repo_root
        ),
        "web_dockerfile": render_web_dockerfile(
            merged, order, fetched, out_prefix, staging_prefix, repo_root
        ),
        "entrypoint": render_entrypoint_sh(merged, order),
        "frontend_index": render_frontend_index(merged, order, fetched),
        "compose": render_compose(merged, order, fetched, out_prefix, build_context),
        "helm_values": render_helm_values(merged, order, fetched, lock),
    }
    requirements = render_backend_requirements(order, fetched, staging_prefix)
    if requirements is not None:
        written["backend_requirements"] = out / "backend-requirements.txt"
        contents["backend_requirements"] = requirements
    thirdparty = render_backend_thirdparty_requirements(order, fetched, repo_root)
    if thirdparty is not None:
        written["backend_thirdparty_requirements"] = out / "backend-thirdparty-requirements.txt"
        contents["backend_thirdparty_requirements"] = thirdparty
    for key, target in written.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents[key], encoding="utf-8", newline="\n")
    os.chmod(written["entrypoint"], 0o755)
    if push:
        _docker_build(
            context=repo_root,
            dockerfile=written["backend_dockerfile"],
            tag=backend_tag(merged),
            platforms=merged.platforms,
            push=True,
        )
        _docker_build(
            context=repo_root,
            dockerfile=written["web_dockerfile"],
            tag=web_tag(merged),
            platforms=merged.platforms,
            push=True,
        )
    return written


def build(
    manifest: str = typer.Option(
        "justerp.deploy.yaml", "--manifest", help="Distribution manifest."
    ),
    out: str = typer.Option(
        "", "--out", help="Directory for generated files (default: <manifest-dir>/build)."
    ),
    lockfile: str | None = typer.Option(
        None, "--lock", help="Lockfile path (default: <manifest-dir>/justerp.lock)."
    ),
    frozen: bool = typer.Option(
        False,
        "--frozen",
        help="Fail instead of fetching when the manifest drifted or the lock is stale.",
    ),
    push: bool = typer.Option(
        False, "--push", help="Build and push multi-arch images with docker buildx."
    ),
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        help="Repository root for builtin modules (default: auto-detected).",
    ),
    cache_dir: str = typer.Option(
        "",
        "--cache-dir",
        help="Cache for fetched git/package sources (default: ~/.cache/erp/build).",
    ),
    modules_opt: Annotated[
        list[str] | None,
        typer.Option(
            "--modules",
            help=(
                "Comma-separated modules to include (repeatable). Added after the "
                "named distribution and the deploy manifest; dependencies and "
                "auto-install bridges are added last. The kernel is never listed."
            ),
        ),
    ] = None,
    without_opt: Annotated[
        list[str] | None,
        typer.Option(
            "--without",
            help=(
                "Comma-separated modules to exclude (repeatable). Fails when another "
                "kept module hard-depends on one, naming both and the chain; naming "
                "the same module in --modules and --without fails."
            ),
        ),
    ] = None,
    distribution: str | None = typer.Option(
        None,
        "--distribution",
        help=(
            "Named distribution from distributions/<name>.yaml (minimal, standard, "
            "crm). Combined with the deploy manifest's extends: (one base only) "
            "and --modules/--without."
        ),
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help=(
            "Fail when a named distribution lists a module missing from this "
            "checkout (default warns and skips so distributions can land before "
            "extractions)."
        ),
    ),
    strict_features: bool = typer.Option(
        False,
        "--strict-features",
        help="Fail when any selected module uses a feature nobody in the build provides.",
    ),
) -> None:
    """Build a deployment from justerp.deploy.yaml (ARCH 9.8, 9.13, ADR 0001).

    Resolution order: named distribution (``extends:`` or ``--distribution``),
    then deploy ``modules:``, then ``--modules``, then ``--without``;
    dependencies and auto-install bridges are added last. The kernel is never
    listed: naming ``core`` anywhere is an error (§9.11).
    """
    try:
        written = run_build(
            manifest=Path(manifest),
            out=Path(out) if out else None,
            lock_path=Path(lockfile) if lockfile else None,
            frozen=frozen,
            push=push,
            repo_root=Path(repo_root_opt),
            cache_dir=Path(cache_dir) if cache_dir else _DEFAULT_CACHE_DIR,
            modules=flatten_module_args(modules_opt) or None,
            without=flatten_module_args(without_opt) or None,
            distribution=distribution,
            strict=strict,
            strict_features=strict_features,
        )
    except BuildError as exc:
        typer.echo(f"error: {exc}")
        raise typer.Exit(code=1) from exc
    for key in (
        "backend_dockerfile",
        "web_dockerfile",
        "entrypoint",
        "frontend_index",
        "compose",
        "helm_values",
        "backend_requirements",
        "backend_thirdparty_requirements",
    ):
        if key in written:
            typer.echo(f"wrote {written[key]}")
