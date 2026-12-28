"""Every icon the platform names is one the web app has (issue #622).

The kernel menu, each module's manifest and the frontends name icons as text; the web app
draws the ones registered in ``packages/ui`` and a question mark for the rest. This guard
finds a name nobody registered. It also keeps the menu that the browser test of the built
app opens (``apps/web/e2e-built/navigation.json``) equal to what the manifests declare.
Run from the repository root::

    uv run python tools/ci/check_navigation_icons.py
    uv run python tools/ci/check_navigation_icons.py --write  # after a menu change
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from erp_core.kernel.navigation import KERNEL_NAVIGATION
from erp_core.modules.manifest import ModuleManifest, NavigationEntry, load_manifest

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "packages/ui/src/components/icon.tsx"
MENU = "apps/web/e2e-built/navigation.json"
FRONTENDS = ("apps/web/src", "packages/*/src", "modules/*/frontend/src")
_REGISTERED = re.compile(r"^  ([A-Z][A-Za-z0-9]*),$", re.MULTILINE)
#: A name written out in a frontend: ``icon: "Tag"`` or ``<Icon name="Tag"``.
_WRITTEN = re.compile(r"""(?:\bicon:\s*|<Icon\s+name=)["']([A-Za-z][A-Za-z0-9_-]*)["']""")


def registered_icons(root: Path) -> set[str]:
    """The names in the ``defaultIcons`` object of the web app's registry."""
    source = (root / REGISTRY).read_text(encoding="utf-8")
    block = source.split("const defaultIcons = {", 1)[1].split("} satisfies", 1)[0]
    return set(_REGISTERED.findall(block))


def _key(name: str) -> str:
    """``shopping-cart`` as the registry spells it, like ``normalizeIconName`` does."""
    return "".join(part[:1].upper() + part[1:] for part in re.split(r"[-_\s]+", name.strip()))


def manifests(root: Path) -> list[ModuleManifest]:
    """Every shipped module's manifest, by name."""
    return [load_manifest(path) for path in sorted(root.glob("modules/*/module.yaml"))]


def _written_names(root: Path) -> Iterator[tuple[str, str]]:
    for pattern in FRONTENDS:
        for folder in sorted(root.glob(pattern)):
            for path in sorted(folder.rglob("*.ts*")):
                where = path.relative_to(root)
                if ".test." in path.name or "test" in where.parts:
                    continue
                for name in _WRITTEN.findall(path.read_text(encoding="utf-8")):
                    yield name, where.as_posix()


def named_icons(root: Path) -> Iterator[tuple[str, str]]:
    """Each icon name with the place that names it."""
    for entry in KERNEL_NAVIGATION:
        if entry.icon:
            yield entry.icon, "the kernel menu"
    for manifest in manifests(root):
        if manifest.icon:
            yield manifest.icon, f"modules/{manifest.name}/module.yaml"
        for entry in manifest.navigation:
            if entry.icon:
                yield entry.icon, f"modules/{manifest.name}/module.yaml ({entry.label})"
    yield from _written_names(root)


def _row(entry: NavigationEntry, section: str) -> dict[str, str]:
    row = {
        "section": entry.section or section,
        "label": entry.label,
        "path": entry.path or f"/app/{entry.entity}",
    }
    if entry.icon:
        row["icon"] = entry.icon
    return row


def menu(root: Path) -> str:
    """The menu of a tenant with every module, as ``GET /api/v1/meta/navigation`` shapes it.

    The declared entries only, with the labels as the manifests write them: an entity a
    manifest does not list gets a row without an icon.
    """
    shipped = manifests(root)
    rows = [_row(entry, "Core") for entry in KERNEL_NAVIGATION]
    for manifest in shipped:
        title = manifest.title or manifest.name
        rows += [_row(entry, title) for entry in manifest.navigation]
    response = {"navigation": rows, "enabled_modules": [manifest.name for manifest in shipped]}
    return json.dumps(response, indent=2) + "\n"


def scan(root: Path) -> list[str]:
    """Every violation as a sentence."""
    registered = registered_icons(root)
    found = [
        f'{where}: icon "{name}" is not registered in {REGISTRY}'
        for name, where in named_icons(root)
        if _key(name) not in registered
    ]
    target = root / MENU
    if not target.is_file() or target.read_text(encoding="utf-8") != menu(root):
        found.append(
            f"{MENU} differs from the manifests: run "
            "`uv run python tools/ci/check_navigation_icons.py --write`"
        )
    return found


def main(argv: list[str] | None = None) -> int:
    """Print every violation; exit 1 when there is one."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--write", action="store_true", help=f"rewrite {MENU}")
    args = parser.parse_args(argv)
    if args.write:
        (args.root / MENU).write_text(menu(args.root), encoding="utf-8")
    violations = scan(args.root)
    for violation in violations:
        print(violation, file=sys.stderr)
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
