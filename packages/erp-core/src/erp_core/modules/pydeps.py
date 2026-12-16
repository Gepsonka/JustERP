"""Third-party Python requirement and lock helpers shared by build and runtime.

``erp build`` (``erp_cli.build_deps``) and the Platform API runtime install
(``erp_core.modules.runtime``) resolve a module's ``project.dependencies``
against the platform ``uv.lock`` the same way: parse with
:mod:`packaging`, reject anything that is not a plain index requirement
(URL, VCS, path, option lines), walk the lock's transitive closure, check
specifiers, and fail loudly naming the module and requirement instead of
shipping without the library. All distribution names use PEP 503
(:func:`packaging.utils.canonicalize_name`).
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.specifiers import SpecifierSet  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.utils import canonicalize_name  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.version import Version  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)

__all__ = [
    "RESERVED_ENTRY_POINT_GROUP",
    "LockPackage",
    "check_requirement_supported",
    "parse_requirement",
    "parse_uv_lock",
    "read_module_requirements",
    "render_requirements_txt",
    "resolve_closure",
    "workspace_python_names",
]


@dataclass(frozen=True, slots=True)
class LockPackage:
    """One ``[[package]]`` entry of ``uv.lock`` (registry packages only)."""

    name: str
    version: str
    hashes: tuple[str, ...] = ()
    #: ``(dependency, extras to activate on it, marker)`` from ``dependencies``.
    deps: tuple[tuple[str, tuple[str, ...], str | None], ...] = ()
    #: ``extra -> ((dependency, marker), ...)`` from
    #: ``[package.optional-dependencies]`` (fonttools' ``woff`` extra pulls
    #: brotli on CPython and brotlicffi on PyPy, each behind a marker).
    optional_deps: tuple[tuple[str, tuple[tuple[str, str | None], ...]], ...] = ()


def parse_requirement(raw: str, *, where: str) -> Requirement:
    """Parse one requirement string, failing loudly with ``where`` context.

    :raises ValueError: The string is not a requirement (option lines such
        as ``--index-url``, ``-r`` includes and paths fail here).
    """
    try:
        return Requirement(raw)
    except InvalidRequirement as exc:
        raise ValueError(f"{where}: unparsable Python requirement {raw!r}: {exc}") from exc


def check_requirement_supported(req: Requirement, *, where: str) -> None:
    """Reject requirements pip would fetch outside the package index.

    Direct URL references (``name @ https://...``), VCS (``@ git+https://``)
    and local paths (``@ file://``) run arbitrary code at install time, so
    runtime installs refuse them; builds resolve them against the lock
    instead (which cannot represent them, and fail there too).

    :raises ValueError: ``req`` names anything but a plain index requirement.
    """
    if req.url is not None:
        raise ValueError(
            f"{where}: Python requirement {str(req)!r} is not a plain index "
            "requirement (URL, VCS and path references are refused; publish "
            "the library to the package index instead)"
        )


#: Entry-point group only the engine may declare (the module SDK backend).
RESERVED_ENTRY_POINT_GROUP = "erp.sdk"


def read_module_requirements(source_dir: Path) -> list[Requirement]:
    """Validated ``project.dependencies`` for one module source directory.

    Reads ``backend/pyproject.toml`` then ``pyproject.toml``; returns [] when
    the module ships no Python package. Raises :class:`ValueError` naming
    the file for unparsable entries or unsupported (URL/VCS/path) ones, and
    for a module that declares the engine-only ``erp.sdk`` entry points —
    callers add their module context.
    """
    for candidate in (source_dir / "backend" / "pyproject.toml", source_dir / "pyproject.toml"):
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            return []
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"cannot parse {candidate}: {exc}") from exc
        project = data.get("project")
        if not isinstance(project, dict):
            return []
        entry_groups = project.get("entry-points")
        if isinstance(entry_groups, dict) and RESERVED_ENTRY_POINT_GROUP in entry_groups:
            raise ValueError(
                f"{candidate}: declares [project.entry-points.{RESERVED_ENTRY_POINT_GROUP!r}],"
                " which only the engine (erp-api) may provide; a module cannot replace the"
                " module SDK backend (issue #347)"
            )
        raw = project.get("dependencies", [])
        if not isinstance(raw, list):
            return []
        reqs: list[Requirement] = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            req = parse_requirement(item.strip(), where=str(candidate))
            check_requirement_supported(req, where=str(candidate))
            reqs.append(req)
        return reqs
    return []


def workspace_python_names(repo_root: Path) -> set[str]:
    """Canonical distribution names of every uv workspace member."""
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
        for rel in (f"{candidate}/pyproject.toml", f"{candidate}/backend/pyproject.toml"):
            path = repo_root / rel
            if not path.is_file():
                continue
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            project = data.get("project")
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                names.add(canonicalize_name(str(project["name"])))
    return names


def parse_uv_lock(lock_path: Path) -> dict[str, LockPackage]:
    """``uv.lock`` registry packages by canonical name (workspace entries skipped).

    Editable/workspace ``[[package]]`` entries have no hashes and are never
    installed from an index, so they are excluded: the closure only ever
    contains registry distributions.
    """
    try:
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    raw = data.get("package")
    if not isinstance(raw, list):
        return {}
    packages: dict[str, LockPackage] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        source = entry.get("source", {})
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        if not isinstance(source, dict) or "registry" not in source:
            continue  # editable/path/git: provided by the platform checkout, not the index.
        hashes: list[str] = []
        sdist = entry.get("sdist")
        if isinstance(sdist, dict) and isinstance(sdist.get("hash"), str):
            hashes.append(str(sdist["hash"]))
        wheels = entry.get("wheels")
        if isinstance(wheels, list):
            for wheel in wheels:
                if isinstance(wheel, dict) and isinstance(wheel.get("hash"), str):
                    hashes.append(str(wheel["hash"]))
        deps: list[tuple[str, tuple[str, ...], str | None]] = []
        for dep in entry.get("dependencies", []) or []:
            if isinstance(dep, dict) and isinstance(dep.get("name"), str):
                raw_extra = dep.get("extra", ())
                extras: tuple[str, ...]
                if isinstance(raw_extra, str):
                    extras = (raw_extra,)
                elif isinstance(raw_extra, list):
                    extras = tuple(str(e) for e in raw_extra if isinstance(e, str))
                else:
                    extras = ()
                marker = dep.get("marker")
                deps.append(
                    (
                        canonicalize_name(str(dep["name"])),
                        extras,
                        str(marker) if isinstance(marker, str) else None,
                    )
                )
        optional: list[tuple[str, tuple[tuple[str, str | None], ...]]] = []
        raw_optional = entry.get("optional-dependencies")
        if isinstance(raw_optional, dict):
            for extra_name, extra_deps in raw_optional.items():
                if not isinstance(extra_name, str) or not isinstance(extra_deps, list):
                    continue
                gated: list[tuple[str, str | None]] = []
                for dep in extra_deps:
                    if not isinstance(dep, dict) or not isinstance(dep.get("name"), str):
                        continue
                    dep_marker = dep.get("marker")
                    gated.append(
                        (
                            canonicalize_name(str(dep["name"])),
                            str(dep_marker) if isinstance(dep_marker, str) else None,
                        )
                    )
                optional.append((extra_name, tuple(gated)))
        canonical = str(canonicalize_name(name))
        packages[canonical] = LockPackage(
            name=name,
            version=version,
            hashes=tuple(hashes),
            deps=tuple(deps),
            optional_deps=tuple(optional),
        )
    return packages


def _marker_applies(marker: str | None, envs: Sequence[Mapping[str, str]] | None) -> bool:
    """Whether a lock dependency marker holds (unparsable markers fail open)."""
    if not marker:
        return True
    try:
        from packaging.markers import Marker  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)

        parsed = Marker(marker)
    except Exception:
        return True
    try:
        if envs is None:
            return bool(parsed.evaluate())
        # Any target that satisfies the marker keeps the dependency: the
        # backend image ships for every platform in the build.
        return any(bool(parsed.evaluate(environment=dict(env))) for env in envs)
    except Exception:
        return True


def resolve_closure(
    roots: Iterable[tuple[str, Iterable[str]]],
    locked: Mapping[str, LockPackage],
    *,
    where: str,
    specifiers: Mapping[str, SpecifierSet] | None = None,
    marker_envs: Sequence[Mapping[str, str]] | None = None,
) -> dict[str, LockPackage]:
    """Transitive locked closure for ``roots`` (``(canonical name, extras)``).

    Every node must exist in the lock and every given specifier must accept
    the locked version; anything else fails loudly naming the module and
    requirement (run ``uv lock`` after adding the dependency) instead of
    shipping without the library.

    :param specifiers: Optional ``{canonical name: SpecifierSet}`` checked
        against each locked version (direct requirements always checked by
        the caller through ``Requirement``).
    :param marker_envs: Target environments markers are evaluated against;
        a dependency is kept when it applies to ANY of them. ``None``
        evaluates in the current process (correct for a runtime install
        running in its own environment). Image builds pass every target
        architecture so an arm-only (or otherwise arch-gated) dependency
        is never dropped, and the result is identical no matter which host
        generated it.
    :raises ValueError: With the module context and the offending requirement.
    """
    specifiers = specifiers or {}
    closure: dict[str, LockPackage] = {}
    # Activated extras per package: a package reached again with a new
    # extra is re-processed so the extra's gated dependencies join the
    # closure no matter in which order roots were listed.
    activated: dict[str, set[str]] = {}
    # Work items are (package, extras to activate on it): ``uv.lock``
    # records extra-gated edges (``extra = ["woff"]``) with the optional
    # dependencies in ``[package.optional-dependencies]``.
    stack: list[tuple[str, tuple[str, ...]]] = [
        (str(canonicalize_name(name)), tuple(str(canonicalize_name(e)) for e in extras))
        for name, extras in roots
    ]
    while stack:
        name, want_extras = stack.pop()
        entry = locked.get(name)
        if entry is None:
            raise ValueError(
                f"{where}: Python requirement {name!r} is not in the platform lock "
                "(run `uv lock` after adding the dependency)"
            )
        try:
            locked_version = Version(entry.version)
        except Exception as exc:
            raise ValueError(
                f"{where}: locked version {entry.version!r} for {name!r} is not "
                f"a valid version: {exc}"
            ) from exc
        spec = specifiers.get(name)
        if spec is not None and locked_version not in spec:
            raise ValueError(
                f"{where}: locked version {entry.version!r} for {name!r} does not satisfy {spec}"
            )
        optional: dict[str, tuple[tuple[str, str | None], ...]] = dict(entry.optional_deps)
        for extra in want_extras:
            if extra not in optional:
                raise ValueError(
                    f"{where}: {name!r} has no recorded extra {extra!r} in the "
                    "platform lock (the lock does not provide it)"
                )
        new_extras = set(want_extras) - activated.setdefault(name, set())
        if name in closure and not new_extras:
            continue
        activated[name].update(want_extras)
        closure[name] = entry
        for dep_name, dep_extras, dep_marker in entry.deps:
            if not _marker_applies(dep_marker, marker_envs):
                continue
            if dep_name not in closure or set(dep_extras) - activated.setdefault(dep_name, set()):
                stack.append((dep_name, dep_extras))
        for extra in new_extras:
            for gated, gated_marker in optional.get(extra, ()):
                if not _marker_applies(gated_marker, marker_envs):
                    continue
                if gated not in closure:
                    stack.append((gated, ()))
    return closure


def render_requirements_txt(pinned: Mapping[str, LockPackage]) -> str:
    r"""``name==version`` + ``--hash=`` lines with valid ``\\`` continuations.

    Every line but the last ends with a backslash, so the file parses as
    one requirement per logical line under ``--require-hashes``.
    """
    if not pinned:
        return ""
    logical: list[list[str]] = []
    for canonical in sorted(pinned):
        entry = pinned[canonical]
        block = [f"{entry.name}=={entry.version}"]
        block.extend(f"    --hash={digest}" for digest in sorted(set(entry.hashes)))
        logical.append(block)
    # Continuations join lines *within* one requirement: the last line of
    # every block stands alone, so pip reads one requirement per block.
    out: list[str] = []
    for block in logical:
        for index, line in enumerate(block):
            out.append(f"{line} \\" if index < len(block) - 1 else line)
    return "".join(f"{line}\n" for line in out)
