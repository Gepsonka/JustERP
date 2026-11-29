"""Module dependency resolution for ``erp build`` (split from ``build.py``).

Third-party Python libraries live in each module's own ``pyproject.toml``;
``erp build`` installs the full locked closure of every selected module
into the backend image — pinned to ``uv.lock`` versions with hashes, so
versions cannot drift and unselected modules leave nothing behind. Every
failure names the module and requirement (run ``uv lock`` after adding a
dependency) instead of shipping without the library.
"""

from __future__ import annotations

import email
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.pydeps import (
    LockPackage,
    check_requirement_supported,
    parse_uv_lock,
    read_module_requirements,
    render_requirements_txt,
    resolve_closure,
    workspace_python_names,
)
from packaging.requirements import Requirement  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.specifiers import SpecifierSet  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.utils import canonicalize_name  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)


def _image_marker_env(machine: str) -> dict[str, str]:
    """Marker environment for one backend-image target architecture."""
    return {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": machine,
        "os_name": "posix",
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_version": "3.12",
        "python_full_version": "3.12.0",
    }


#: Marker environments for image builds: the backend image is Linux /
#: CPython / 3.12 (``PYTHON_VERSION`` in the generated Dockerfile) for both
#: target architectures (``linux/amd64`` and ``linux/arm64``). A dependency
#: is kept when it applies to ANY of them, so an arch-gated package is never
#: dropped, and the generated file never depends on the generating host.
#: Bumping the image's ``PYTHON_VERSION`` means bumping this tuple with it.
IMAGE_MARKER_ENVS: tuple[dict[str, str], ...] = (
    _image_marker_env("x86_64"),
    _image_marker_env("aarch64"),
)

__all__ = [
    "FetchedModuleLike",
    "collect_module_python_requirements",
    "collect_system_dependencies",
    "package_artifact_requirements",
    "render_backend_package_requirements",
    "render_backend_requirements",
    "render_backend_thirdparty_requirements",
]


class FetchedModuleLike(Protocol):
    """Structural shape of ``erp_cli.build.FetchedModule`` (avoids a circular import)."""

    @property
    def kind(self) -> str:
        """Where the module came from (``builtin``, ``path``, ``git`` or ``package``)."""

    @property
    def source_dir(self) -> Path:
        """Directory the module was fetched into."""

    @property
    def has_backend(self) -> bool:
        """Whether the module ships a Python backend."""

    @property
    def pin(self) -> dict[str, str]:
        """The resolved source pin of the module."""


def _direct_requirements(
    source_dir: Path, *, where: str, workspace: set[str]
) -> tuple[list[tuple[str, tuple[str, ...]]], dict[str, str]]:
    """Validated ``(name, extras)`` roots plus ``{name: specifier}`` for one module.

    Workspace siblings are provided by the platform and excluded. Raises
    ``ValueError`` naming the module and requirement for anything invalid.
    """
    roots: list[tuple[str, tuple[str, ...]]] = []
    specifiers: dict[str, str] = {}
    for req in read_module_requirements(source_dir):
        canonical = str(canonicalize_name(req.name))
        if canonical in workspace:
            continue
        extras = tuple(sorted({str(canonicalize_name(e)) for e in req.extras}))
        roots.append((canonical, extras))
        if str(req.specifier):
            specifiers[canonical] = str(req.specifier)
    return roots, specifiers


def collect_module_python_requirements(
    order: list[str],
    fetched: Mapping[str, FetchedModuleLike],
    repo_root: Path | None,
) -> tuple[dict[str, dict[str, str]], dict[str, LockPackage]]:
    """Full locked closure per selected module plus the merged pin set.

    Returns ``(per_module, pinned)``: ``per_module[module]`` maps every
    distribution in that module's transitive closure to its locked version
    (recorded in ``justerp.lock``), ``pinned`` carries the ``LockPackage``
    entries for Dockerfile generation. Workspace siblings are excluded
    (provided by the platform). Raises ``ValueError`` naming the module
    and requirement when a dependency is missing from ``uv.lock``,
    unparsable, URL/VCS/path-based, or conflicts with the locked version.
    Package-kind modules resolve their artifact metadata the same way.

    ``fetched`` maps names to objects with ``kind`` and ``source_dir``
    attributes (``FetchedModule``).
    """
    if repo_root is None:
        return {}, {}
    workspace = workspace_python_names(repo_root)
    # Parsed lazily: modules without third-party dependencies never need it.
    lock: dict[str, LockPackage] = {}
    lock_loaded = False
    per_module: dict[str, dict[str, str]] = {}
    pinned: dict[str, LockPackage] = {}
    for name in order:
        fetched_module = fetched[name]
        kind = fetched_module.kind
        source_dir = Path(fetched_module.source_dir)
        where = f"Module '{name}'"
        if kind == "package":
            roots, specifiers = _package_roots(source_dir, workspace, where=where)
        else:
            raw_names, spec_strs = _direct_requirements(
                source_dir, where=f"{where} pyproject", workspace=workspace
            )
            roots = raw_names
            specifiers = spec_strs
        if not roots:
            continue
        if not lock_loaded:
            lock = parse_uv_lock(repo_root / "uv.lock")
            lock_loaded = True
            if not lock:
                raise ValueError(
                    f"cannot resolve module requirements: {repo_root / 'uv.lock'} is "
                    "missing or has no registry packages (run `uv lock`)"
                )
        spec_map = {str(canonicalize_name(k)): SpecifierSet(v) for k, v in specifiers.items()}
        closure = resolve_closure(
            roots, lock, where=where, specifiers=spec_map, marker_envs=IMAGE_MARKER_ENVS
        )
        if closure:
            per_module[name] = {canonical: entry.version for canonical, entry in closure.items()}
            for canonical, entry in closure.items():
                pinned.setdefault(canonical, entry)
    return per_module, pinned


def _package_roots(
    source_dir: Path, workspace: set[str], *, where: str
) -> tuple[list[tuple[str, tuple[str, ...]]], dict[str, str]]:
    """Dependency ``(name, extras)`` roots + specifiers from artifact metadata."""
    names: list[tuple[str, tuple[str, ...]]] = []
    specifiers: dict[str, str] = {}
    for req in package_artifact_requirements(source_dir, where=where):
        canonical = str(canonicalize_name(req.name))
        if canonical in workspace:
            continue
        extras = tuple(sorted({str(canonicalize_name(e)) for e in req.extras}))
        names.append((canonical, extras))
        if str(req.specifier):
            # First specifier wins; duplicates across artifacts are AND-ed by
            # resolve order (the lock is single-version, so any conflict fails).
            existing = specifiers.get(canonical)
            combined = f"{existing},{req.specifier}" if existing else str(req.specifier)
            try:
                SpecifierSet(combined)
            except Exception as exc:
                raise ValueError(
                    f"{where}: invalid specifier {combined!r} for {canonical!r}: {exc}"
                ) from exc
            specifiers[canonical] = combined
    return names, specifiers


def package_artifact_requirements(source_dir: Path, *, where: str) -> list[Requirement]:
    """``Requires-Dist`` entries from a fetched wheel/sdist/egg-info (best effort).

    Reads ``*.dist-info/METADATA``, ``PKG-INFO`` (sdists) and
    ``*.egg-info/requires.txt``. Returns [] when the artifact ships no
    readable metadata (ad-hoc test bundles); entries that are unparsable
    or URL/VCS/path-based raise ``ValueError`` naming the module.
    """
    dist_infos = sorted(source_dir.rglob("*.dist-info/METADATA"))
    pkg_infos = [] if dist_infos else sorted(source_dir.rglob("PKG-INFO"))
    reqs: list[Requirement] = []
    for meta_file in (*dist_infos, *pkg_infos):
        try:
            text = meta_file.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            message = email.message_from_string(text)
            raw_entries = message.get_all("Requires-Dist") or []
        except Exception as exc:
            raise ValueError(
                f"{where}: cannot parse dependency metadata in {meta_file.name}: {exc}"
            ) from exc
        for raw in raw_entries:
            try:
                req = Requirement(raw)
            except Exception as exc:
                raise ValueError(f"{where}: unparsable package dependency {raw!r}: {exc}") from exc
            check_requirement_supported(req, where=where)
            reqs.append(req)
    for egg_info in sorted(source_dir.rglob("*.egg-info/requires.txt")):
        try:
            text = egg_info.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith(("[", "#", "-")):
                continue
            try:
                req = Requirement(line)
            except Exception as exc:
                raise ValueError(f"{where}: unparsable package dependency {line!r}: {exc}") from exc
            check_requirement_supported(req, where=where)
            reqs.append(req)
    return reqs


def render_backend_thirdparty_requirements(
    order: list[str],
    fetched: Mapping[str, FetchedModuleLike],
    repo_root: Path | None,
) -> str | None:
    """Full locked closure for selected modules, installable with ``--require-hashes``.

    Every transitive dependency of every selected module is pinned
    (``name==version`` plus every ``uv.lock`` hash), so ``uv pip install
    --require-hashes`` resolves nothing from the index and an unselected
    module's libraries never appear. Returns ``None`` when no selected
    module needs a third-party library.
    """
    _, pinned = collect_module_python_requirements(order, fetched, repo_root)
    if not pinned:
        return None
    return render_requirements_txt(pinned)


def render_backend_requirements(
    order: list[str], fetched: Mapping[str, FetchedModuleLike]
) -> str | None:
    """Module backends installed from source paths (builtins, path/git kinds).

    Local paths carry no hash, so they install with ``--no-deps`` after
    the third-party closure above (their dependencies are already pinned
    there, and pip reuses them instead of resolving fresh).
    """
    lines: list[str] = []
    for name in order:
        fetched_module = fetched[name]
        has_backend = fetched_module.has_backend
        if not has_backend:
            continue
        if fetched_module.kind == "package":
            continue
        source_dir = Path(fetched_module.source_dir)
        if (source_dir / "backend" / "pyproject.toml").is_file():
            lines.append(f"./modules/{name}/backend")
        elif (source_dir / "pyproject.toml").is_file():
            lines.append(f"./modules/{name}")
        # else: platform-provided backend.
    if not lines:
        return None
    return "".join(f"{line}\n" for line in lines)


def render_backend_package_requirements(
    order: list[str],
    fetched: Mapping[str, FetchedModuleLike],
    staging_prefix: str,
) -> str | None:
    """Package-kind module artifacts with their content hashes.

    Artifacts install with ``--no-deps --require-hashes`` after the
    third-party closure (their dependencies resolve from the pinned
    closure, never fresh from the index).
    """
    lines: list[str] = []
    for name in order:
        fetched_module = fetched[name]
        if fetched_module.kind != "package":
            continue
        if not fetched_module.has_backend:
            continue
        pin = fetched_module.pin
        artifact = pin.get("artifact", "") if isinstance(pin, dict) else ""
        sha256 = pin.get("sha256", "") if isinstance(pin, dict) else ""
        if artifact and sha256:
            lines.append(f"./{staging_prefix}/artifacts/{artifact} \\")
            lines.append(f"    --hash=sha256:{sha256}")
        else:
            spec = pin.get("spec", name) if isinstance(pin, dict) else name
            lines.append(spec)
    if not lines:
        return None
    return "".join(f"{line}\n" for line in lines)


def collect_system_dependencies(
    order: list[str],
    manifests: Mapping[str, ModuleManifest],
) -> list[str]:
    """Sorted Debian packages for the selected modules."""
    seen: dict[str, None] = {}
    for name in order:
        manifest = manifests.get(name)
        if manifest is None:
            continue
        for package in manifest.system_dependencies:
            seen.setdefault(package)
    return sorted(seen)
