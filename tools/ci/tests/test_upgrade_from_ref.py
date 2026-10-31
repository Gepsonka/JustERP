"""Unit tests for previous-release mode (issue #42, stdlib-only, temp git repos)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upgrade_from_ref as ufr


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "modules").mkdir()
    (repo / "modules" / "a.txt").write_text("v1")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    return repo


def test_no_tags_reports_no_previous_release(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ufr.resolve_from_ref(repo, None) is None
    assert ufr.main(["--repo", str(repo)]) == 0
    assert "no previous release to upgrade from" in capsys.readouterr().out


def test_newest_tag_wins_and_export_leaves_tree_alone(repo: Path, tmp_path: Path) -> None:
    _git(repo, "tag", "v0.1.0")
    (repo / "modules" / "a.txt").write_text("v2")
    _git(repo, "commit", "-qam", "v2")
    _git(repo, "tag", "v0.2.0")
    assert ufr.list_release_tags(repo)[0] == "v0.2.0"
    assert ufr.resolve_from_ref(repo, None) == "v0.2.0"
    dest = tmp_path / "prev"
    ufr.export_ref_to_dir(repo, "v0.1.0", dest)
    assert (dest / "modules" / "a.txt").read_text() == "v1"
    # Working tree untouched: still v2, no worktree registration added.
    assert (repo / "modules" / "a.txt").read_text() == "v2"
    worktrees = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert worktrees.count("worktree ") == 1


def test_explicit_ref_verified(repo: Path, tmp_path: Path) -> None:
    _git(repo, "tag", "v0.1.0")
    assert ufr.resolve_from_ref(repo, "v0.1.0") == "v0.1.0"
    with pytest.raises(SystemExit, match="unknown git ref"):
        ufr.resolve_from_ref(repo, "v9.9.9")
    with pytest.raises(SystemExit, match="cannot archive"):
        ufr.export_ref_to_dir(repo, "nope", tmp_path / "x")


def test_scratch_url_for_swaps_database() -> None:
    url = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
    assert ufr.scratch_url_for(url, "uprel_abc") == (
        "postgresql://postgres:postgres@127.0.0.1:54322/uprel_abc"
    )


def test_scratch_engine_url_uses_engine_role() -> None:
    url = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
    assert ufr.scratch_engine_url_for(url, "uprel_abc") == (
        "postgresql://erp_engine:postgres@127.0.0.1:54322/uprel_abc"
    )


def test_load_expected_diff_absent_means_exact_match(tmp_path: Path) -> None:
    assert ufr.load_expected_diff(None) == {}
    assert ufr.load_expected_diff(tmp_path / "missing.json") == {}
    path = tmp_path / "expected.json"
    path.write_text('{"crm.Customer": ["- x", "+ y"]}')
    assert ufr.load_expected_diff(path) == {"crm.Customer": ["- x", "+ y"]}
    path.write_text('["not", "an object"]')
    with pytest.raises(SystemExit, match="must be a JSON object"):
        ufr.load_expected_diff(path)
    path.write_text('{"e": "not-a-list"}')
    with pytest.raises(SystemExit, match="must map to a list of lines"):
        ufr.load_expected_diff(path)


def test_check_release_verdict() -> None:
    assert ufr.check_release_verdict({"ok": True}) == 0
    assert ufr.check_release_verdict({"ok": False}) == 1
    assert ufr.check_release_verdict({}) == 1
