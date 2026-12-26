"""Lint the repository's non-code files with pinned tools (CI `lint` job and `pnpm lint:files`).

    python3 tools/ci/lint_files.py            # every check
    python3 tools/ci/lint_files.py sql yaml   # only these

Checks: `sql` (sqlfluff, Postgres dialect, config in .sqlfluff), `yaml` (yamllint,
.yamllint.yaml), `shell` (shellcheck on every tracked script, actionlint with shellcheck
on the GitHub workflows), `schemas` (every `*.schema.json` against its metaschema) and
`test-names` (no two test files with the same name).
The tools run through `uvx` at the versions below, so nothing joins the uv lockfile.
Standard library only.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SQLFLUFF = "sqlfluff==4.5.0"
YAMLLINT = "yamllint==1.38.0"
SHELLCHECK = "shellcheck-py==0.11.0.1"
ACTIONLINT = "actionlint-py==1.7.12.25"
CHECK_JSONSCHEMA = "check-jsonschema==0.40.0"

# Orchestrator tooling under .claude/ is maintained outside this repository's lint setup.
EXCLUDED_PREFIXES = (".claude/",)

# pytest handles these itself; every other test file needs a name of its own.
SHARED_TEST_FILES = {"conftest.py", "__init__.py"}


def tracked(*patterns: str) -> list[str]:
    """Tracked files matching the git pathspecs, minus the excluded trees."""
    out = subprocess.run(  # noqa: S603 fixed argv, no shell
        ["git", "ls-files", "--", *patterns],  # noqa: S607 git from PATH, as in every CI step
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [p for p in out.splitlines() if p and not p.startswith(EXCLUDED_PREFIXES)]


def uvx(*args: str) -> list[str]:
    """The argv that runs a pinned tool through uvx."""
    exe = shutil.which("uvx")
    if exe is None:
        sys.exit("uvx not found: install uv (https://docs.astral.sh/uv/)")
    return [exe, *args]


def run(name: str, argv: list[str]) -> bool:
    """Run one check from the repo root; report and return whether it passed."""
    print(f"== {name}", flush=True)
    passed = subprocess.run(argv, cwd=ROOT, check=False).returncode == 0  # noqa: S603 argv built above, no shell
    if not passed:
        print(f"!! {name} failed", flush=True)
    return passed


def check_sql() -> bool:
    """Sqlfluff over every tree holding tracked SQL (.sqlfluffignore skips the unparsable files)."""
    roots = sorted({path.split("/", 1)[0] for path in tracked("*.sql")})
    return run("sqlfluff", uvx(SQLFLUFF, "lint", "--processes", "4", *roots))


def check_yaml() -> bool:
    """Yamllint over the repository (.yamllint.yaml lists what it skips)."""
    return run("yamllint", uvx(YAMLLINT, "--strict", "."))


def check_shell() -> bool:
    """Shellcheck on tracked scripts, then actionlint (with shellcheck) on the workflows."""
    scripts = tracked("*.sh", "*.bash")
    ok = run("shellcheck", uvx("--from", SHELLCHECK, "shellcheck", *scripts)) if scripts else True
    return run("actionlint", uvx("--with", SHELLCHECK, "--from", ACTIONLINT, "actionlint")) and ok


def check_schemas() -> bool:
    """Every JSON Schema in the repository validates against its declared metaschema."""
    schemas = tracked("*.schema.json")
    return run("check-jsonschema", uvx(CHECK_JSONSCHEMA, "--check-metaschema", *schemas))


def duplicate_test_files(paths: Iterable[str]) -> dict[str, list[str]]:
    """Python files of the test directories that share a name, by that name."""
    by_name: dict[str, list[str]] = {}
    for path in paths:
        by_name.setdefault(Path(path).name, []).append(path)
    return {
        name: sorted(found)
        for name, found in by_name.items()
        if len(found) > 1 and name not in SHARED_TEST_FILES
    }


def check_test_names() -> bool:
    """No two test or helper files share a name: CI's database job imports them all at once."""
    print("== test file names", flush=True)
    duplicates = duplicate_test_files(tracked("*/tests/*.py"))
    for name, found in sorted(duplicates.items()):
        print(f"{name}: {', '.join(found)} (rename one: pytest imports test files by name)")
    if duplicates:
        print("!! test file names failed", flush=True)
    return not duplicates


CHECKS = {
    "sql": check_sql,
    "yaml": check_yaml,
    "shell": check_shell,
    "schemas": check_schemas,
    "test-names": check_test_names,
}


def main(argv: list[str] | None = None) -> int:
    """Run the selected checks (all by default); return 1 when any failed."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("checks", nargs="*", metavar="CHECK", help=", ".join(CHECKS))
    args = parser.parse_args(argv)
    unknown = sorted(set(args.checks) - set(CHECKS))
    if unknown:
        parser.error(f"unknown check(s) {', '.join(unknown)}; choose from {', '.join(CHECKS)}")
    selected = args.checks or list(CHECKS)
    results = [CHECKS[name]() for name in selected]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
