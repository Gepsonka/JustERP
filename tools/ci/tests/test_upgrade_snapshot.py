"""Unit tests for the snapshot comparator (issue #42, stdlib-only, no DB)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upgrade_snapshot as snap


def test_volatile_keys_stripped() -> None:
    before = {"t:e": {"title": "a", "id": "1", "created_at": "x", "etag": "e1"}}
    after = {"t:e": {"title": "a", "id": "2", "created_at": "y", "etag": "e2"}}
    assert snap.diff_snapshots(before, after) == {}


def test_diff_reports_changed_key_with_readable_lines() -> None:
    before = {"t:e": {"title": "a"}}
    after = {"t:e": {"title": "b"}}
    diffs = snap.diff_snapshots(before, after)
    assert list(diffs) == ["t:e"]
    text = "\n".join(diffs["t:e"])
    assert '"title": "a"' in text
    assert '"title": "b"' in text
    assert "before/t:e" in text
    assert "after/t:e" in text


def test_diff_reports_added_and_removed() -> None:
    diffs = snap.diff_snapshots({}, {"n:e": {"title": "x"}})
    assert "+ added n:e" in diffs["n:e"][0]
    diffs = snap.diff_snapshots({"o:e": {"title": "x"}}, {})
    assert diffs["o:e"] == ["- removed o:e"]


def test_expected_diff_allows_exact_match_only() -> None:
    diffs = {"a": ["- x"], "b": ["+ y"]}
    ok, problems = snap.expected_diff_allows(diffs, ["a", "b"])
    assert (ok, problems) == (True, [])
    ok, problems = snap.expected_diff_allows(diffs, ["a"])
    assert not ok
    assert any("unexpected change: b" in p for p in problems)
    ok, problems = snap.expected_diff_allows(diffs, ["a", "b", "c"])
    assert not ok
    assert any("expected change missing: c" in p for p in problems)


def test_check_release_diff_exact_match_by_default() -> None:
    assert snap.check_release_diff({}, {}, ()) == (True, [])
    ok, problems = snap.check_release_diff({"t1:e": ["- x"]}, {}, ())
    assert not ok
    assert problems == ["unexpected change: t1:e"]


def test_check_release_diff_matches_expected_lines_per_entity() -> None:
    lines = ["--- before/t:e", "+ x"]
    diffs = {"t1:e": lines, "t2:e": list(lines)}
    ok, problems = snap.check_release_diff(diffs, {"e": lines}, ())
    assert (ok, problems) == (True, [])
    ok, problems = snap.check_release_diff({"t1:e": ["- y"]}, {"e": lines}, ())
    assert not ok
    assert problems == ["changed lines differ: t1:e"]
    ok, problems = snap.check_release_diff({}, {"e": lines}, ())
    assert not ok
    assert problems == ["expected change missing: e"]


def test_check_release_diff_ignores_tenant_file_headers() -> None:
    body = ["@@ -1,2 +1,3 @@", " a", '+  "singleton": false,']
    tenant_a = ["--- before/T1:e", "+++ after/T1:e", *body]
    tenant_b = ["--- before/T2:e", "+++ after/T2:e", *body]
    ok, problems = snap.check_release_diff({"T1:e": tenant_a, "T2:e": tenant_b}, {"e": body}, ())
    assert (ok, problems) == (True, [])
    assert snap._diff_body(["- x"]) == ["- x"]
    diffs = {"t1:e": ["- x"], "t2:e": ["- x"], "t1:other": ["- y"]}
    ok, problems = snap.check_release_diff(diffs, {}, {"e"})
    assert not ok
    assert problems == ["unexpected change: t1:other"]


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    snapshot = {"b:e": {"title": "b", "id": "9"}, "a:e": {"title": "a"}}
    path = tmp_path / "snap.json"
    snap.save_snapshot(snapshot, path)
    loaded = snap.load_snapshot(path)
    # Volatile id stripped on save, keys sorted canonical.
    assert loaded == {"a:e": {"title": "a"}, "b:e": {"title": "b"}}
    assert path.read_text().index('"a:e"') < path.read_text().index('"b:e"')


def test_main_requires_a_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit):
        snap.main(["--out", str(tmp_path / "s.json")])
