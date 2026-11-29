"""Fail when a platform package depends on a library only a module imports.

``ARCHITECTURE.md`` §9.11: the kernel never carries a module's libraries.
Third-party Python dependencies live in the module's own ``pyproject.toml``;
platform packages (``erp-core``, ``erp-api``, ``erp-worker``, ``erp-mcp``,
``tools/*``) must only depend on what kernel/platform code actually imports.
A platform dependency whose import appears only under ``modules/*/src`` is a
leak: a kernel-only build would ship it, and a runtime-installed module could
not add what is missing.

Standard library plus ``importlib.metadata`` (which is stdlib): the import
to distribution map comes from installed package metadata
(``packages_distributions``), with a normalized-name fallback for
distributions that are not installed here.

The platform package and source lists are derived from the uv workspace
members minus ``modules/*`` (``modules/*/src`` counts as module usage),
so new platform packages are covered without editing this script.

Run it with the **project** environment (``uv run python
tools/ci/check_platform_deps.py --root .`` after ``uv sync``): the alias
detection needs the project's installed package metadata.

Exit codes: ``0`` clean, ``1`` at least one leak (printed as
``NOT ALLOWED``), ``2`` the project's package metadata is not visible to
this interpreter (the gate cannot be trusted, so it fails instead of
silently passing).
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import re
import sys
import tomllib
from pathlib import Path

#: ``modules/<name>`` workspace members never count as platform code.
_MODULES_PREFIX = "modules/"


def _normalize(name: str) -> str:
    """Lowercase with runs of ``-_.`` collapsed, PEP 503 style."""
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _dist_name(raw: str) -> str:
    """Distribution name from a PEP 508 requirement (stdlib-only)."""
    base = raw.strip().split(";")[0].strip().split()[0].split("[")[0]
    match = re.match(r"^[A-Za-z0-9_.-]+", base)
    return _normalize(match.group(0)) if match else ""


def _workspace_members(root: Path) -> list[str]:
    """Member paths from the uv workspace (``modules/*`` globs expanded)."""
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        members = data["tool"]["uv"]["workspace"]["members"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return []
    expanded: list[str] = []
    for member in members:
        if not isinstance(member, str):
            continue
        if member.endswith("/*"):
            for path in sorted((root / member[:-2]).glob("*")):
                if path.is_dir() and (path / "pyproject.toml").is_file():
                    expanded.append(str(path.relative_to(root)))
        else:
            expanded.append(member)
    return expanded


def _workspace_names(root: Path, members: list[str]) -> set[str]:
    """Canonical distribution names of every workspace member."""
    names: set[str] = set()
    for member in members:
        for rel in (f"{member}/pyproject.toml", f"{member}/backend/pyproject.toml"):
            path = root / rel
            if not path.is_file():
                continue
            try:
                project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
            except (OSError, tomllib.TOMLDecodeError):
                continue
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                names.add(_normalize(str(project["name"])))
    return names


def _platform_entries(root: Path) -> tuple[list[str], list[str]]:
    """``(pyproject relpaths, source roots)`` for non-module workspace members."""
    members = [m for m in _workspace_members(root) if not m.startswith(_MODULES_PREFIX)]
    pyprojects = [f"{member}/pyproject.toml" for member in members]
    sources = [
        f"{member}/src" if (root / member / "src").is_dir() else member for member in members
    ]
    return pyprojects, sources


def _platform_deps(root: Path) -> dict[str, list[str]]:
    """Third-party deps per platform package: ``{dist: [pyproject...]}``."""
    members = _workspace_members(root)
    workspace = _workspace_names(root, members)
    platform_pyprojects, _ = _platform_entries(root)
    deps: dict[str, list[str]] = {}
    for rel in platform_pyprojects:
        pyproject = root / rel
        if not pyproject.is_file():
            continue
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
        except (OSError, tomllib.TOMLDecodeError):
            continue
        raw = project.get("dependencies", []) if isinstance(project, dict) else []
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            normalized = _dist_name(item)
            if not normalized or normalized in workspace:
                continue
            deps.setdefault(normalized, []).append(rel)
    return deps


def _imports_in(path: Path) -> set[str]:
    """Top-level imported module names in one ``.py`` file (best-effort)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def _collect_imports(roots: list[Path]) -> set[str]:
    imports: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            # Tests import httpx as a client; only production imports count
            # for the leak check (dev groups are not platform dependencies).
            if "/tests/" in path.as_posix() or path.name.startswith("test_"):
                continue
            imports.update(_imports_in(path))
    return imports


def _import_to_dists() -> dict[str, set[str]]:
    """Import name to providing distributions from installed metadata."""
    mapping: dict[str, set[str]] = {}
    try:
        table = importlib.metadata.packages_distributions()
    except Exception:
        return mapping
    for import_name, dists in table.items():
        mapping.setdefault(_normalize(import_name), set()).update(
            _normalize(dist) for dist in dists
        )
    return mapping


def _provides(import_name: str, dist: str, import_map: dict[str, set[str]]) -> bool:
    """Whether ``import_name`` is provided by distribution ``dist``."""
    normalized_import = _normalize(import_name)
    if normalized_import == dist:
        return True
    return dist in import_map.get(normalized_import, set())


def run_check(root: Path, import_map: dict[str, set[str]] | None = None) -> list[str]:
    """Platform deps imported only by modules: violation strings (empty when clean)."""
    platform_deps = _platform_deps(root)
    _, platform_srcs = _platform_entries(root)
    platform_imports = _collect_imports([root / rel for rel in platform_srcs])
    modules_root = root / "modules"
    module_imports: set[str] = set()
    if modules_root.is_dir():
        for src in modules_root.glob("*/src"):
            module_imports.update(_collect_imports([src]))
    mapping = import_map if import_map is not None else _import_to_dists()
    violations: list[str] = []
    for dist, owners in sorted(platform_deps.items()):
        if any(_provides(name, dist, mapping) for name in platform_imports):
            continue
        if any(_provides(name, dist, mapping) for name in module_imports):
            violations.append(
                f"platform dependency {dist!r} (from {', '.join(sorted(set(owners)))}) "
                "is imported only by modules: move it to the importing module's "
                "pyproject.toml (ARCHITECTURE.md §9.11)"
            )
    return violations


#: Import names every project environment maps to a distribution (kernel
#: dependencies). A non-empty table without these is somebody else's
#: environment (for example the system interpreter).
_REQUIRED_IMPORTS = ("packaging", "httpx", "jsonschema")


def _metadata_available() -> bool:
    """Whether the PROJECT's package metadata is visible to this interpreter.

    The import-to-distribution map comes from ``importlib.metadata``. A
    non-empty table is not enough: under the system interpreter the table
    holds a handful of unrelated packages, so the alias detection would
    silently pass. Require the kernel's own dependencies to map back to
    distributions; callers fail loudly when they do not.
    """
    try:
        table = importlib.metadata.packages_distributions()
    except Exception:
        return False
    return all(table.get(name) for name in _REQUIRED_IMPORTS)


def main() -> int:
    """Check platform package dependencies; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Repository root")
    args = parser.parse_args()
    if not _metadata_available():
        print(
            "error: installed package metadata is not visible to this interpreter; "
            "run with the project environment (`uv run python ...` after `uv sync`)",
            file=sys.stderr,
        )
        return 2
    root = Path(args.root).resolve()
    platform_deps = _platform_deps(root)
    violations = run_check(root)
    for violation in violations:
        print(f"NOT ALLOWED  {violation}")
    print(f"{len(platform_deps)} platform dependencies checked, {len(violations)} violation(s).")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
