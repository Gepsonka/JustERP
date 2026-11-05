"""Fail when a platform package depends on a library only a module imports (issue #253).

``ARCHITECTURE.md`` §9.11: the kernel never carries a module's libraries.
Third-party Python dependencies live in the module's own ``pyproject.toml``;
platform packages (``erp-core``, ``erp-api``, ``erp-worker``, ``erp-mcp``,
``tools/*``) must only depend on what kernel/platform code actually imports.
A platform dependency whose import appears only under ``modules/*/src`` is a
leak: a kernel-only build would ship it, and a runtime-installed module could
not add what is missing.

Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import ast
import tomllib
from pathlib import Path

#: Platform packages whose ``project.dependencies`` are checked (issue #253).
PLATFORM_PYPROJECTS = [
    "packages/erp-core/pyproject.toml",
    "packages/erp-remote-sdk/pyproject.toml",
    "apps/api/pyproject.toml",
    "apps/worker/pyproject.toml",
    "apps/mcp/pyproject.toml",
    "tools/erp-cli/pyproject.toml",
    "tools/bench/pyproject.toml",
]

#: Source roots that count as platform usage (kernel + apps + tools).
PLATFORM_SRCS = [
    "packages/erp-core/src",
    "packages/erp-remote-sdk/src",
    "apps/api/src",
    "apps/worker/src",
    "apps/mcp/src",
    "tools/erp-cli/src",
    "tools/bench/src",
]


def _normalize(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(".", "-")


def _dist_name(raw: str) -> str:
    """Distribution name from a PEP 508 requirement (stdlib-only)."""
    import re as _re

    base = raw.strip().split(";")[0].strip().split()[0].split("[")[0]
    match = _re.match(r"^[A-Za-z0-9_.-]+", base)
    return _normalize(match.group(0)) if match else ""


def _platform_deps(root: Path) -> dict[str, list[str]]:
    """Third-party deps per platform package: ``{dist: [pyproject...]}``."""
    deps: dict[str, list[str]] = {}
    workspace: set[str] = set()
    # Workspace siblings are provided by the platform, never third-party.
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        for member in data.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", []):
            if not isinstance(member, str):
                continue
            if member.endswith("/*"):
                for path in sorted((root / member[:-2]).glob("*")):
                    pyproject = path / "pyproject.toml"
                    if not path.is_dir() or not pyproject.is_file():
                        continue
                    try:
                        proj = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                        pname = proj.get("project", {}).get("name")
                    except (OSError, tomllib.TOMLDecodeError):
                        continue
                    if isinstance(pname, str):
                        workspace.add(_normalize(pname))
            else:
                pyproject = root / member / "pyproject.toml"
                if not pyproject.is_file():
                    continue
                try:
                    proj = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                    pname = proj.get("project", {}).get("name")
                except (OSError, tomllib.TOMLDecodeError):
                    continue
                if isinstance(pname, str):
                    workspace.add(_normalize(pname))
    except (OSError, tomllib.TOMLDecodeError):
        pass
    for rel in PLATFORM_PYPROJECTS:
        pyproject = root / rel
        if not pyproject.is_file():
            continue
        try:
            proj = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        raw = proj.get("project", {}).get("dependencies", [])
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            # Strip markers/extras/version: `name; marker`, `name[extra]>=1`.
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


def _import_to_dist_map() -> dict[str, str]:
    """Best-effort ``import name -> distribution`` via common normalizations.

    Without installed metadata (this runs stdlib-only), map by normalizing
    both sides: ``python-barcode`` provides ``barcode``, ``pyyaml`` provides
    ``yaml``, etc. Known aliases are hardcoded; everything else matches when
    the normalized import equals the normalized distribution name.
    """
    aliases = {
        "barcode": "python-barcode",
        "yaml": "pyyaml",
        "PIL": "pillow",
        "cffi": "cffi",
        "jinja2": "jinja2",
        "weasyprint": "weasyprint",
        "segno": "segno",
        "openpyxl": "openpyxl",
        "sqlglot": "sqlglot",
        "cryptography": "cryptography",
        "httpx": "httpx",
    }
    return aliases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Repository root")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    platform_deps = _platform_deps(root)
    if not platform_deps:
        print("no platform dependencies found")
        return 0
    platform_imports = _collect_imports([root / rel for rel in PLATFORM_SRCS])
    modules_root = root / "modules"
    module_imports: set[str] = set()
    if modules_root.is_dir():
        for src in modules_root.glob("*/src"):
            module_imports.update(_collect_imports([src]))
    aliases = _import_to_dist_map()
    # Normalized platform imports for comparison (lowercase).
    normalized_platform = {_normalize(name) for name in platform_imports}
    normalized_modules = {_normalize(name) for name in module_imports}
    violations: list[str] = []
    for dist, owners in sorted(platform_deps.items()):
        # Does platform code import it (directly or via known alias)?
        imported_by_platform = dist in normalized_platform
        if not imported_by_platform:
            for imp, owner_dist in aliases.items():
                if _normalize(owner_dist) == dist and _normalize(imp) in normalized_platform:
                    imported_by_platform = True
                    break
        if imported_by_platform:
            continue
        # Does any module import it?
        imported_by_module = dist in normalized_modules
        if not imported_by_module:
            for imp, owner_dist in aliases.items():
                if _normalize(owner_dist) == dist and _normalize(imp) in normalized_modules:
                    imported_by_module = True
                    break
        if imported_by_module:
            violations.append(
                f"platform dependency {dist!r} (from {', '.join(sorted(set(owners)))}) "
                "is imported only by modules: move it to the importing module's "
                "pyproject.toml (issue #253, ARCHITECTURE.md §9.11)"
            )
    for violation in violations:
        print(f"NOT ALLOWED  {violation}")
    print(f"{len(platform_deps)} platform dependencies checked, {len(violations)} violation(s).")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
