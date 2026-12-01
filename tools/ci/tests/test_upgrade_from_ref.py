"""Unit tests for previous-release mode (issue #42, stdlib-only, temp git repos)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upgrade_from_ref as ufr
import upgrade_snapshot as snap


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
    assert ufr.load_expected_diff(path) == {
        "crm.Customer": {"lines": ["- x", "+ y"], "reason": "", "when": []}
    }
    path.write_text(
        '{"e": {"lines": ["- x"], "reason": "why", "when_new_migrations": ["0001_a.sql"]}}'
    )
    assert ufr.load_expected_diff(path) == {
        "e": {"lines": ["- x"], "reason": "why", "when": ["0001_a.sql"]}
    }
    path.write_text('["not", "an object"]')
    with pytest.raises(SystemExit, match="must be a JSON object"):
        ufr.load_expected_diff(path)
    path.write_text('{"e": "not-a-list"}')
    with pytest.raises(SystemExit, match="must map to a list of lines or an entry mapping"):
        ufr.load_expected_diff(path)
    path.write_text('{"e": {"lines": ["- x"]}}')
    with pytest.raises(SystemExit, match='needs a non-empty "reason"'):
        ufr.load_expected_diff(path)


def test_select_expected_diff_scopes_by_new_migrations() -> None:
    raw = {
        "always": {"lines": ["- a"], "reason": "", "when": []},
        "scoped": {"lines": ["- s"], "reason": "r", "when": ["0023_x.sql"]},
    }
    assert ufr.select_expected_diff(raw, ["0023_x.sql"]) == {
        "always": ["- a"],
        "scoped": ["- s"],
    }
    assert ufr.select_expected_diff(raw, ["0001_a.sql"]) == {"always": ["- a"]}
    assert ufr.select_expected_diff(raw, []) == {"always": ["- a"]}


def test_normalize_expected_entry_is_idempotent() -> None:
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".json") as tmp:
        path = Path(tmp.name)
        once = ufr._normalize_expected_entry(
            "e",
            {"lines": ["- x"], "reason": "why", "when_new_migrations": ["0023_x.sql"]},
            path,
        )
        twice = ufr._normalize_expected_entry("e", once, path)
        assert twice == once
        assert ufr.select_expected_diff({"e": twice}, []) == {}
        assert ufr.select_expected_diff({"e": twice}, ["0023_x.sql"]) == {"e": ["- x"]}


def test_scoped_gate_reports_stale_and_tampered_entries() -> None:
    # In-scope entry whose diff no longer occurs is reported, not hidden.
    ok, problems = snap.check_release_diff({}, {"e": ["- x"]}, ())
    assert not ok
    assert problems == ["expected change missing: e"]
    # A deliberately modified snapshot still fails the gate.
    diffs = {"t:e": ["--- before/t:e", "+++ after/t:e", "@@ -1 +1,2 @@", "+ injected"]}
    ok, problems = snap.check_release_diff(diffs, {"e": ["@@ -1 +1,2 @@", "+ legit"]}, ())
    assert not ok
    assert problems == ["changed lines differ: t:e"]


def test_check_release_verdict() -> None:
    assert ufr.check_release_verdict({"ok": True}) == 0
    assert ufr.check_release_verdict({"ok": False}) == 1
    assert ufr.check_release_verdict({}) == 1


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _recorder(proc: _Proc) -> Any:
    calls: list[dict[str, Any]] = []

    def run(argv: Any, **kwargs: Any) -> _Proc:
        calls.append({"argv": argv, **kwargs})
        return proc

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_old_install_command_uses_old_root_only(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    assert ufr.old_install_command(old_root) == [
        "uv",
        "run",
        "--project",
        str(old_root),
        "--frozen",
        "--no-sync",
        "erp",
        "modules",
        "install",
        "--all",
    ]


def test_run_old_install_runs_from_old_root_with_scratch_db(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    scratch = "postgresql://postgres:postgres@127.0.0.1:54322/uprel_x"
    engine = "postgresql://erp_engine:postgres@127.0.0.1:54322/uprel_x"
    runner = _recorder(_Proc())
    ufr.run_old_install(old_root, scratch, engine, progress=lambda *a: None, runner=runner)
    (call,) = runner.calls
    assert call["argv"] == ufr.old_install_command(old_root)
    assert call["cwd"] == str(old_root)
    assert call["env"]["DATABASE_URL"] == scratch
    assert call["env"]["ENGINE_DATABASE_URL"] == engine


def test_run_old_install_fails_loud(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    runner = _recorder(_Proc(returncode=1, stderr="boom"))
    with pytest.raises(SystemExit, match="old installer failed"):
        ufr.run_old_install(
            old_root,
            "postgresql://x/uprel_y",
            "postgresql://e@y/uprel_y",
            progress=lambda *a: None,
            runner=runner,
        )


def test_sync_old_environment_reports_build_failures(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    runner = _recorder(_Proc())
    ufr.sync_old_environment(old_root, progress=lambda *a: None, runner=runner)
    (call,) = runner.calls
    assert call["argv"][:4] == ["uv", "sync", "--project", str(old_root)]
    assert "--frozen" in call["argv"]
    assert "--all-packages" in call["argv"]
    assert "--all-groups" in call["argv"]
    assert call["cwd"] == str(old_root)
    failing = _recorder(_Proc(returncode=1, stderr="no network"))
    with pytest.raises(SystemExit, match="needs `uv` plus network or a warm cache"):
        ufr.sync_old_environment(old_root, progress=lambda *a: None, runner=failing)


def test_snapshot_old_tree_parses_stdout_json(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    runner = _recorder(_Proc(stdout='{"t:e": {"a": 1}}'))
    docs = ufr.snapshot_old_tree(
        old_root,
        "postgresql://x/scratch",
        "postgresql://e@y/scratch",
        progress=lambda *a: None,
        runner=runner,
    )
    assert docs == {"t:e": {"a": 1}}
    (call,) = runner.calls
    assert call["argv"][-2:] == ["python", "-"]
    assert "--project" in call["argv"]
    assert call["cwd"] == str(old_root)
    assert call["env"]["UPREL_SCRATCH_URL"].endswith("/scratch")


def test_snapshot_old_tree_fails_loud(tmp_path: Path) -> None:
    old_root = tmp_path / "export"
    failing = _recorder(_Proc(returncode=1, stderr="traceback"))
    with pytest.raises(SystemExit, match="old snapshot failed"):
        ufr.snapshot_old_tree(old_root, "s", "e", progress=lambda *a: None, runner=failing)
    bad_json = _recorder(_Proc(stdout="not json"))
    with pytest.raises(SystemExit, match="is not JSON"):
        ufr.snapshot_old_tree(old_root, "s", "e", progress=lambda *a: None, runner=bad_json)


def test_insert_filtered_sets_only_existing_columns() -> None:
    import asyncio

    seen: dict[str, Any] = {}

    class Conn:
        async def fetch(self, _sql: str, _schema: str, _table: str) -> list[Any]:
            return [{"column_name": "a"}, {"column_name": "b"}]

        async def execute(self, sql: str, *values: Any) -> None:
            seen["sql"] = sql
            seen["values"] = values

    ufr._table_columns_cache.clear()
    asyncio.run(ufr._insert_filtered(Conn(), "core", "thing", {"a": 1, "zzz": 2}))
    assert seen["sql"] == 'INSERT INTO "core"."thing" ("a") VALUES ($1)'
    assert seen["values"] == (1,)
    ufr._table_columns_cache.clear()


def test_insert_filtered_rejects_unsafe_identifiers() -> None:
    import asyncio

    class Conn:
        async def fetch(self, *_a: Any, **_k: Any) -> list[Any]:
            raise AssertionError("must not query")

        async def execute(self, *_a: Any, **_k: Any) -> None:
            raise AssertionError("must not execute")

    async def go() -> None:
        await ufr._insert_filtered(Conn(), 'core"; drop', "t", {"a": 1})

    with pytest.raises(SystemExit, match="unsafe SQL identifier"):
        asyncio.run(go())


def test_legacy_auth_shim_only_for_pre_sidecar_refs(tmp_path: Path) -> None:
    """Refs older than the auth sidecar get the legacy auth objects; newer ones do not."""
    old = tmp_path / "0004_tenancy.sql"
    old.write_text("create table core.u (id uuid references auth.users (id));\n")
    new = tmp_path / "0004_new.sql"
    new.write_text("create table core.u (id uuid);\n")
    legacy = ufr.shim_sql_for([old])
    assert "create schema if not exists extensions;" in legacy
    assert "create table if not exists auth.users" in legacy
    assert "supabase_auth_admin" in legacy
    current = ufr.shim_sql_for([new])
    assert current == "create schema if not exists extensions;\n"
