"""Work out which CI scopes to run, from the files a PR changes (or all of them for a release).

    python3 tools/ci/scopes.py --base <sha> --head <sha>   # scopes affected by base...head
    python3 tools/ci/scopes.py --all                       # every scope (releases)
    python3 tools/ci/scopes.py --files a.py b.ts           # scopes affected by these paths

Prints `key=value` lines for $GITHUB_OUTPUT: JSON matrices `python`, `node`, `modules`, and
`db`, `e2e`, `licenses`, `lint`, `minimal`, `upgrade` as true/false, plus a human-readable
`summary`.
Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).with_name("scopes.toml")


@dataclass
class Scope:
    """One CI scope and the files that trigger it."""

    name: str
    kind: str
    paths: list[str]
    deps: list[str] = field(default_factory=list)
    src: str | None = None
    tests: str | None = None
    package: str | None = None
    backend: str | None = None
    extra: list[str] = field(default_factory=list)


def matches(path: str, pattern: str) -> bool:
    """Glob match where `**` spans directories and `*` stays within one segment."""
    regex = (
        re.escape(pattern)
        .replace(r"\*\*/", "(?:.*/)?")
        .replace(r"\*\*", ".*")
        .replace(r"\*", "[^/]*")
    )
    return re.fullmatch(regex, path) is not None


def module_depends(manifest: Path) -> list[str]:
    """Module names from a module.yaml `depends:` list, inline (`[a, b]`) or block (`- a >=1`)."""
    text = manifest.read_text()
    inline = re.search(r"^depends:\s*\[(.*?)\]", text, re.MULTILINE | re.DOTALL)
    if inline:
        items = [i.strip() for i in inline.group(1).split(",")]
    else:
        block = re.search(r"^depends:\s*\n((?:[ \t]+-.*\n?)*)", text, re.MULTILINE)
        items = [line.strip()[1:].strip() for line in block.group(1).splitlines()] if block else []
    return [re.split(r"[\s<>=!~]", item, maxsplit=1)[0] for item in items if item]


def discover_modules(root: Path) -> list[Scope]:
    """Scopes for the business modules found under ``root``."""
    scopes = []
    for manifest in sorted(root.glob("modules/*/module.yaml")):
        name = manifest.parent.name
        rel = f"modules/{name}"
        frontend = manifest.parent / "frontend" / "package.json"
        tests = manifest.parent / "tests"
        if (manifest.parent / "pyproject.toml").is_file():
            backend: str | None = rel
        elif (manifest.parent / "backend" / "pyproject.toml").is_file():
            backend = f"{rel}/backend"
        else:
            backend = None
        scopes.append(
            Scope(
                name=f"module-{name}",
                kind="module",
                paths=[f"{rel}/**"],
                deps=[f"module-{d}" for d in module_depends(manifest)],
                src=rel,
                tests=f"{rel}/tests" if tests.is_dir() else None,
                package=json.loads(frontend.read_text())["name"] if frontend.is_file() else None,
                backend=backend,
            )
        )
    return scopes


def load(
    root: Path = ROOT, config: Path = CONFIG
) -> tuple[dict[str, Scope], dict[str, list[str]], list[str]]:
    """Read every scope from ``scopes.toml`` plus the discovered modules."""
    data = tomllib.loads(config.read_text())
    scopes = {name: Scope(name=name, **spec) for name, spec in data["scopes"].items()}
    for module in discover_modules(root):
        scopes[module.name] = module
        scopes["db"].deps.append(module.name)  # module migrations are tested by the db scope
        # Module metadata/migrations feed the upgrade suite (issue #42).
        scopes["upgrade"].deps.append(module.name)
    kind_paths = {kind: spec.get("paths", []) for kind, spec in data.get("kinds", {}).items()}
    global_all = data.get("global", {}).get("all", [])
    unknown = {d for s in scopes.values() for d in s.deps if d not in scopes}
    if unknown:
        raise SystemExit(f"scopes.toml: unknown deps {sorted(unknown)}")
    return scopes, kind_paths, global_all


def affected(
    changed: list[str],
    scopes: dict[str, Scope],
    kind_paths: dict[str, list[str]],
    global_all: list[str],
) -> set[str]:
    """Scopes the changed files select, plus their dependents."""
    if any(matches(f, p) for f in changed for p in global_all):
        return set(scopes)
    hit = {
        s.name
        for s in scopes.values()
        if any(matches(f, p) for f in changed for p in s.paths + kind_paths.get(s.kind, []))
    }
    # Pull in dependents until nothing changes.
    grew = True
    while grew:
        grew = False
        for s in scopes.values():
            if s.name not in hit and any(d in hit for d in s.deps):
                hit.add(s.name)
                grew = True
    return hit


def outputs(selected: set[str], scopes: dict[str, Scope]) -> dict[str, str]:
    """The workflow outputs (JSON matrices and flags) for the selected scopes."""
    chosen = [scopes[n] for n in sorted(selected)]
    python = [
        {"name": s.name, "src": s.src, "tests": s.tests or ""} for s in chosen if s.kind == "python"
    ]
    node = [
        {"name": s.name, "package": s.package, "extra": s.extra} for s in chosen if s.kind == "node"
    ]
    modules = [
        {
            "name": s.name,
            "path": s.src,
            "tests": s.tests or "",
            "package": s.package or "",
            "backend": s.backend or "",
        }
        for s in chosen
        if s.kind == "module"
    ]

    def flag(kind: str) -> str:
        return "true" if any(s.kind == kind for s in chosen) else "false"

    return {
        "python": json.dumps(python),
        "node": json.dumps(node),
        "modules": json.dumps(modules),
        "db": flag("db"),
        "e2e": flag("e2e"),
        "pilot": flag("pilot"),
        "openapi": flag("openapi"),
        "licenses": flag("licenses"),
        "docs": flag("docs"),
        "lint": flag("lint"),
        "i18n": flag("i18n"),
        "minimal": flag("minimal"),
        "standard": flag("standard"),
        "upgrade": flag("upgrade"),
        "selfhost": flag("selfhost"),
        "summary": ", ".join(s.name for s in chosen) or "nothing to test",
    }


def changed_files(base: str, head: str) -> list[str]:
    """Files changed between ``base`` and ``head``."""
    out = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
        ["git", "diff", "--name-only", f"{base}...{head}"],  # noqa: S607 developer tool resolved from PATH like every other CI step
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    """Print the scope outputs for a change; return the exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="select every scope")
    group.add_argument("--base", help="base commit of the change")
    group.add_argument("--files", nargs="*", help="changed paths, relative to the repo root")
    parser.add_argument("--head", default="HEAD", help="head commit (with --base)")
    args = parser.parse_args(argv)

    scopes, kind_paths, global_all = load()
    if args.all:
        selected = set(scopes)
    else:
        files = args.files if args.files is not None else changed_files(args.base, args.head)
        selected = affected(files, scopes, kind_paths, global_all)
    for key, value in outputs(selected, scopes).items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
