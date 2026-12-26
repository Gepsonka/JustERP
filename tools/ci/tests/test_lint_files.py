"""The duplicate test file name check of lint_files.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lint_files


def test_files_sharing_a_name_are_reported_except_those_pytest_handles() -> None:
    paths = [
        "modules/a/tests/test_registration.py",
        "modules/b/tests/test_registration.py",
        "modules/a/tests/conftest.py",
        "modules/b/tests/conftest.py",
        "modules/b/tests/test_b.py",
    ]
    assert lint_files.duplicate_test_files(paths) == {
        "test_registration.py": [
            "modules/a/tests/test_registration.py",
            "modules/b/tests/test_registration.py",
        ]
    }


def test_the_repository_has_no_duplicates() -> None:
    assert lint_files.check_test_names()


def test_a_duplicate_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = ["modules/a/tests/test_same.py", "modules/b/tests/test_same.py"]
    monkeypatch.setattr(lint_files, "tracked", lambda *_patterns: paths)
    assert not lint_files.check_test_names()
    assert "modules/a/tests/test_same.py, modules/b/tests/test_same.py" in capsys.readouterr().out
