"""Prove that every `db` test is collected by exactly one CI job (issue #422).

    uv run python tools/ci/check_db_test_shards.py

Collects `pytest -m db` over every test file in the repository, then again as each job does
(the shards of `[db_tests]` in scopes.toml with every module selected, plus the upgrade
suite), and fails when a test is missing from all of them or is in two. Collection only: no
database is needed.
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter

import scopes

TEST_FILES = ("test_*.py", "*_test.py")
#: pytest's exit code when a run collects nothing.
NO_TESTS = 5


def test_files() -> list[str]:
    """Every test file of the checkout, tracked or not yet committed."""
    patterns = [f":(glob)**/{name}" for name in TEST_FILES]
    out = subprocess.run(  # noqa: S603 fixed argv, no shell
        # -z: without it git quotes and escapes non-ASCII names.
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *patterns],  # noqa: S607 developer tool resolved from PATH
        cwd=scopes.ROOT,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return sorted(path for path in out.split("\0") if path and (scopes.ROOT / path).is_file())


#: The root configuration, as in the workflow: with one directory, pytest would
#: otherwise take that package's pyproject.toml.
CONFIG = ["-c", "pyproject.toml"]


def collect(args: list[str]) -> set[str]:
    """The node ids of the `db` tests that ``pytest -m db <args>`` runs."""
    run = subprocess.run(  # noqa: S603 fixed argv built from the repo's own config, no shell
        [
            *(sys.executable, "-m", "pytest", *CONFIG),
            *("-m", "db", "--collect-only", "-q", "--color=no", *args),
        ],
        cwd=scopes.ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if run.returncode not in (0, NO_TESTS):
        raise SystemExit(f"collecting {' '.join(args)} failed:\n{run.stdout}{run.stderr}")
    # One node id per line, then a blank line and the summary (which quotes some ids again).
    listed, _, _ = run.stdout.partition("\n\n")
    return {line for line in listed.splitlines() if "::" in line}


def problems(every: set[str], jobs: dict[str, set[str]]) -> list[str]:
    """What is wrong with the split: tests no job runs, or more than one does."""
    owners = Counter(test for tests in jobs.values() for test in tests)
    found = [f"no job runs {test}" for test in sorted(every - set(owners))]
    for test in sorted(test for test, count in owners.items() if count > 1):
        names = ", ".join(name for name, tests in jobs.items() if test in tests)
        found.append(f"more than one job runs {test}: {names}")
    found.extend(
        f"a job runs a test outside the full collection: {test}"
        for test in sorted(set(owners) - every)
    )
    return found


def main() -> int:
    """Compare the jobs' collections with the whole repository's; return the exit code."""
    every_scope, kind_paths, global_all = scopes.load()
    db_tests = scopes.load_db_tests()
    selected = scopes.db_test_dirs(None, every_scope, kind_paths, global_all, db_tests=db_tests)
    jobs = {
        shard["name"]: collect(shard["args"].split())
        for shard in scopes.db_shards(selected, db_tests)
    }
    jobs["upgrade"] = collect([db_tests.upgrade])
    every = collect(test_files())
    found = problems(every, jobs)
    for problem in found:
        print(f"::error::{problem}")
    for name, tests in jobs.items():
        print(f"{name}: {len(tests)} database tests")
    if found or not every:
        print(
            "Every `db` test must be in exactly one job: see [db_tests] in tools/ci/scopes.toml.",
        )
        return 1
    print(f"all {len(every)} database tests are in exactly one job")
    return 0


if __name__ == "__main__":
    sys.exit(main())
