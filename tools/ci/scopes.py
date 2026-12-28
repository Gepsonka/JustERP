"""Work out which CI scopes to run, from the files a PR changes (or all of them for a release).

    python3 tools/ci/scopes.py --base <sha> --head <sha>   # scopes affected by base...head
    python3 tools/ci/scopes.py --all                       # every scope (releases)
    python3 tools/ci/scopes.py --files a.py b.ts           # scopes affected by these paths

Prints `key=value` lines for $GITHUB_OUTPUT: JSON matrices `python`, `node`, `modules` and
`db_shards`, and `db`, `e2e`, `licenses`, `lint`, `minimal`, `upgrade` as true/false, plus a
human-readable `summary`.

`db_shards` splits the Python database tests into jobs (`[db_tests]` in scopes.toml) and,
for a module or MCP server change, leaves out the suites the change cannot affect.
Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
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


def module_features(manifest: Path) -> tuple[set[str], set[str]]:
    """The features a module.yaml provides, and the ones it `uses` when they are there."""
    text = manifest.read_text()

    def section(key: str) -> str:
        found = re.search(rf"^{key}:[^\n]*\n((?:(?:[ \t#].*)?\n)*)", text + "\n", re.MULTILINE)
        return found.group(1) if found else ""

    used = set(re.findall(r"^\s*-\s*feature:\s*([\w.]+)", section("uses"), re.MULTILINE))
    listed = re.search(r"features:\s*\[(.*?)\]", section("provides"), re.DOTALL)
    provided = set(re.findall(r"[\w.]+", listed.group(1))) if listed else set()
    return provided, used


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
    for name, paths in data.get("module_paths", {}).items():
        if f"module-{name}" in scopes:
            scopes[f"module-{name}"].paths.extend(paths)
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


@dataclass
class DbTests:
    """The `[db_tests]` table: the jobs of the Python database tests."""

    shards: dict[str, list[str]]
    walkers: list[str]
    upgrade: str


#: Stands for the test directory of every module no shard names.
OTHER_MODULES = "modules/*/tests"


def load_db_tests(config: Path = CONFIG) -> DbTests:
    """Read ``[db_tests]`` from ``scopes.toml``."""
    return DbTests(**tomllib.loads(config.read_text())["db_tests"])


def module_references(root: Path, names: set[str]) -> dict[str, set[str]]:
    """For each module, the other modules its tests name.

    A module only acts for a tenant that enabled it, and tests enable modules (and import
    their packages or query their tables) by name, so a test suite that never names a module
    cannot run its code. Suites that loop over whatever is installed are the `walkers`.
    A module's ``*_attacks.py`` does not count: the platform's isolation walk runs it, not the
    module's suite, and every module change selects that walk.
    """
    alternatives = "|".join(sorted(names))
    pattern = re.compile(
        rf"\berp_({alternatives})\b"  # erp_crm
        rf"|\b({alternatives})\.(?=[A-Za-z_])"  # crm.Customer, crm.customer
        rf"|['\"/]({alternatives})['\"/]"  # "crm", /m/crm/
    )
    found: dict[str, set[str]] = {}
    for name in names:
        found[name] = set()
        for path in (root / "modules" / name / "tests").rglob("*.py"):
            if path.name.endswith("_attacks.py"):
                continue
            for match in pattern.finditer(path.read_text()):
                found[name].update(group for group in match.groups() if group)
        found[name].discard(name)
    return found


def declares_ledger(module: Path) -> bool:
    """Whether one of the module's entities is a ledger, in YAML or Python.

    Read as text: this runs before any dependency is installed.
    """
    declared = [
        *((path, r"^ledger:") for path in module.glob("metadata/entities/*.yaml")),
        *(
            (path, r"^    ledger = Ledger\(")
            for package in ("src", "backend/src")
            for path in module.glob(f"{package}/*/definitions/*.py")
        ),
    ]
    return any(re.search(pattern, path.read_text(), re.MULTILINE) for path, pattern in declared)


def affected_module_tests(changed: set[str], root: Path, db_tests: DbTests) -> set[str]:
    """Modules whose database tests a change to the ``changed`` modules can affect.

    The changed modules and everything that depends on them; then every module that `uses`
    one of their features or names one of them in its tests; then the walkers. Cancelling a
    document makes the kernel read every installed ledger, so a change to a module with a
    ledger entity also selects the modules that work with any ledger.
    """
    manifests = {m.parent.name: m for m in root.glob("modules/*/module.yaml")}
    depends = {name: set(module_depends(m)) for name, m in manifests.items()}
    features = {name: module_features(m) for name, m in manifests.items()}

    impacted = set(changed) & set(manifests)  # a new module is not in the base yet
    while grown := {n for n, d in depends.items() if d & impacted} - impacted:
        impacted |= grown
    offered = {feature for name in impacted for feature in features[name][0]}
    references = module_references(root, set(manifests))
    users = {
        name for name in manifests if features[name][1] & offered or references[name] & impacted
    }
    ledgers = {name for name, m in manifests.items() if declares_ledger(m.parent)}
    if impacted & ledgers:
        users |= {n for n in manifests if ({n} | depends[n] | references[n]) & ledgers}
    return impacted | users | (set(db_tests.walkers) & set(manifests))


@contextmanager
def modules_at(commit: str) -> Iterator[Path]:
    """A directory holding ``modules/`` as ``commit`` has it."""
    archive = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
        ["git", "archive", commit, "--", "modules"],  # noqa: S607 developer tool resolved from PATH
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")
        yield Path(directory)


def db_test_dirs(
    changed: list[str] | None,
    scopes: dict[str, Scope],
    kind_paths: dict[str, list[str]],
    global_all: list[str],
    *,
    db_tests: DbTests,
    base: str | None = None,
) -> set[str]:
    """Test directories the change needs ``pytest -m db`` for (``None``: all of them).

    Only files that select the `db` scope count. A module's own files select the platform
    suites (every one runs against a database with every module installed) and the module
    suites the module can affect; the MCP server's own files select its tests, since nothing
    else imports it; any other file selects everything.
    ``base`` is the commit the change is made on: a change can remove the `depends`,
    `provides` or `ledger` entry that ties a suite to a module, so what was affected with
    the base's module files counts too.
    """
    modules = {s.src: s for s in scopes.values() if s.kind == "module" and s.src}
    named = [d for dirs in db_tests.shards.values() for d in dirs if d != OTHER_MODULES]
    platform = {d for d in named if not d.startswith("modules/") and not d.endswith(".py")}
    every = platform | {s.tests for s in modules.values() if s.tests}
    if changed is None:
        return every

    selected: set[str] = set()
    changed_modules: set[str] = set()
    for path in changed:
        if "db" not in affected([path], scopes, kind_paths, global_all):
            continue
        module = "/".join(path.split("/")[:2])
        if module in modules:
            changed_modules.add(module.removeprefix("modules/"))
        elif matches(path, "apps/mcp/**"):
            selected.add("apps/mcp/tests")
        else:
            return every
    if changed_modules:
        tests = affected_module_tests(changed_modules, ROOT, db_tests)
        if base is not None:
            with modules_at(base) as before:
                tests |= affected_module_tests(changed_modules, before, db_tests)
        selected |= platform | ({f"modules/{name}/tests" for name in tests} & every)
    return selected


def db_shards(selected: set[str], db_tests: DbTests) -> list[dict[str, str]]:
    """The job matrix: each shard with something selected and its pytest arguments.

    A shard may name single test files of a directory another shard runs: they run when
    that directory is selected, and the directory's shard leaves them out.
    """
    named = {d for dirs in db_tests.shards.values() for d in dirs}
    others = sorted(d for d in selected if d.startswith("modules/") and d not in named)
    apart = [db_tests.upgrade, *sorted(p for p in named if p.endswith(".py"))]
    matrix = []
    for name, dirs in db_tests.shards.items():
        chosen = [
            path
            for entry in dirs
            for path in (others if entry == OTHER_MODULES else [entry])
            if (path.rsplit("/", 1)[0] if path.endswith(".py") else path) in selected
        ]
        if not chosen:
            continue
        chosen += [f"--ignore={p}" for p in apart if any(p.startswith(f"{d}/") for d in chosen)]
        matrix.append({"name": name, "args": " ".join(chosen)})
    return matrix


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
        "distribution": flag("distribution"),
        "summary": ", ".join(s.name for s in chosen) or "nothing to test",
    }


def changed_files(base: str, head: str) -> list[str]:
    """Files changed between ``base`` and ``head``."""
    out = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
        # --no-renames: a moved file counts where it came from too.
        # -z: without it git quotes and escapes non-ASCII names, which then match nothing.
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}"],  # noqa: S607 developer tool resolved from PATH like every other CI step
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return [path for path in out.split("\0") if path]


def _commit(value: str) -> str:
    """A commit given on the command line: an empty one would compare HEAD with itself."""
    if not value:
        raise argparse.ArgumentTypeError("needs a commit")
    return value


def main(argv: list[str] | None = None) -> int:
    """Print the scope outputs for a change; return the exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="select every scope")
    group.add_argument("--base", type=_commit, help="base commit of the change")
    group.add_argument("--files", nargs="*", help="changed paths, relative to the repo root")
    parser.add_argument("--head", default="HEAD", help="head commit (with --base)")
    args = parser.parse_args(argv)

    scopes, kind_paths, global_all = load()
    files: list[str] | None = None
    if args.all:
        selected = set(scopes)
    else:
        files = args.files if args.files is not None else changed_files(args.base, args.head)
        selected = affected(files, scopes, kind_paths, global_all)
    db_tests = load_db_tests()
    dirs = db_test_dirs(files, scopes, kind_paths, global_all, db_tests=db_tests, base=args.base)
    for key, value in outputs(selected, scopes).items():
        print(f"{key}={value}")
    print(f"db_shards={json.dumps(db_shards(dirs, db_tests))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
