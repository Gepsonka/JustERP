"""The database test shard check (issue #422): loud when a test has no job, or two."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_db_test_shards as check
import scopes

DB_TEST = "import pytest\n\n\n@pytest.mark.db\ndef test_{name}() -> None: ...\n"


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one shard (`a/tests`) and the upgrade suite inside it."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _write(tmp_path, "pyproject.toml", '[tool.pytest.ini_options]\nmarkers = ["db: database"]\n')
    _write(tmp_path, "a/tests/test_one.py", DB_TEST.format(name="one"))
    _write(tmp_path, "a/tests/test_up.py", DB_TEST.format(name="up"))
    _write(tmp_path, "a/tests/test_pure.py", "def test_pure() -> None: ...\n")
    db_tests = scopes.DbTests(shards={"a": ["a/tests"]}, walkers=[], upgrade="a/tests/test_up.py")
    monkeypatch.setattr(scopes, "ROOT", tmp_path)
    monkeypatch.setattr(scopes, "load", lambda: ({}, {}, []))
    monkeypatch.setattr(scopes, "load_db_tests", lambda: db_tests)
    return tmp_path


def test_every_test_in_one_job_passes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert "all 2 database tests are in exactly one job" in capsys.readouterr().out


def test_a_test_file_outside_every_shard_fails(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Not committed yet, in a directory no shard names, with the second file pattern.
    _write(repo, "b/tests/new_test.py", DB_TEST.format(name="new"))
    assert check.main() == 1
    assert "no job runs b/tests/new_test.py::test_new" in capsys.readouterr().out


def test_a_test_file_with_a_non_ascii_name_is_not_skipped(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # git's default, whatever this machine is configured with.
    subprocess.run(["git", "-C", str(repo), "config", "core.quotepath", "true"], check=True)
    _write(repo, "b/tests/test_sz\u00e1mla.py", DB_TEST.format(name="invoice"))
    assert check.main() == 1
    assert "no job runs b/tests/test_sz\u00e1mla.py::test_invoice" in capsys.readouterr().out


def test_a_test_in_two_jobs_or_none_is_reported() -> None:
    found = check.problems({"x", "y"}, {"a": {"x", "z"}, "b": {"x"}})
    assert found == [
        "no job runs y",
        "more than one job runs x: a, b",
        "a job runs a test outside the full collection: z",
    ]


def test_a_collection_error_is_not_an_empty_shard(repo: Path) -> None:
    _write(repo, "a/tests/test_broken.py", "import nothing_by_this_name\n")
    with pytest.raises(SystemExit, match="collecting a/tests"):
        check.collect(["a/tests"])
