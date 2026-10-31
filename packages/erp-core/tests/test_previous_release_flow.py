"""Previous-release upgrade flow against a temp git repo (issue #42, db).

Builds a two-commit repository (a full copy of this checkout with a
scratch module at v1 tagged ``v0.1.0``, then v2 with a new field, a new
module migration, a dropped list view and a trivial platform migration),
runs ``run_previous_release_upgrade`` on a scratch database, and checks
the whole flow: old install via the old tree's own installer, fixture
customizations, snapshots before/after, orphan report, expected-diff gate
and scratch cleanup. Skips without a live database or git.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "ci"))

import test_module_upgrade as mu
import upgrade_from_ref as ufr

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db

PLATFORM_PROBE = "0024_previous_release_probe.sql"


def _git(repo: Path, *args: str) -> None:
    try:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"no git: {exc}")


#: Checkout entries the temp repo does not need (VCS, envs, build output).
_COPY_IGNORE = (".git", ".venv", "node_modules", "build", "dist", ".next", ".pi")

#: Never copied, at any depth (pnpm symlinks, generated output).
_COPY_IGNORE_NAMES = ("node_modules", "build", "dist", ".next")


def _copy_checkout(dest: Path) -> None:
    """Copy this checkout (minus VCS/envs/build output) into ``dest``."""
    ignore = shutil.ignore_patterns(*_COPY_IGNORE_NAMES)
    for entry in REPO_ROOT.iterdir():
        if entry.name in _COPY_IGNORE:
            continue
        target = dest / entry.name
        if entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target, symlinks=True, ignore=ignore)
        elif entry.is_file() or entry.is_symlink():
            shutil.copy2(entry, target, follow_symlinks=False)


def _write_tree(repo: Path, fields: list[dict[str, Any]], *, extra_migration: bool) -> None:
    # Module ``aaaflow`` sorts before every real module, so the runtime
    # entity discovery binds the fixture to it and not to core/crm.
    mu._write_module(
        repo, "aaaflow", fields=fields, with_kanban=False, extra_migration=extra_migration
    )


@pytest.fixture
def release_repo(tmp_path: Path) -> Iterator[Path]:
    """Temp git repo: v1 tagged ``v0.1.0``, HEAD with a dropped field (v2)."""
    repo = tmp_path / "release"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "uprel@test.example")
    _git(repo, "config", "user.name", "uprel")
    _copy_checkout(repo)
    v1 = [
        {"name": "title", "type": "data", "label": "Title"},
        {"name": "code", "type": "data", "label": "Code"},
    ]
    _write_tree(repo, v1, extra_migration=False)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "v1")
    _git(repo, "tag", "v0.1.0")
    # v2 is additive for fields (new ``priority`` + module migration 0002)
    # but drops the whole list view file: the list ``view_patch`` orphans
    # cleanly (a patch whose view lives but whose element is gone is a
    # compile error, not an orphan — §8 — so v2 keeps every patched
    # form/list element).
    v2 = [
        {"name": "title", "type": "data", "label": "Title"},
        {"name": "code", "type": "data", "label": "Code"},
        {"name": "priority", "type": "int", "label": "Priority"},
    ]
    _write_tree(repo, v2, extra_migration=True)
    (repo / "modules" / "aaaflow" / "metadata" / "views" / "Widget.list.yaml").unlink()
    (repo / "supabase" / "migrations" / PLATFORM_PROBE).write_text(
        "-- previous-release flow probe (issue #42): trivial platform file\nselect 1;\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "v2 adds priority, drops list view")
    yield repo


@pytest_asyncio.fixture
async def admin() -> Any:
    try:
        conn = await asyncpg.connect(mu.ADMIN_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")
    try:
        yield conn
    finally:
        await conn.close()


async def test_previous_release_flow_upgrades_and_verifies(
    release_repo: Path, admin: asyncpg.Connection
) -> None:
    """Old install -> customize -> upgrade -> snapshot -> exact gate w/ orphans."""
    assert ufr.resolve_from_ref(release_repo, None) == "v0.1.0"
    summary = await ufr.run_previous_release_upgrade(
        new_root=release_repo,
        ref="v0.1.0",
        admin_url=mu.ADMIN_DSN,
        expected={},
        progress=lambda *args: None,
    )
    assert summary["entity"] == "aaaflow.Widget"
    assert summary["platform_new"] == [PLATFORM_PROBE]
    # Every installed entity for both tenants, before and after.
    assert summary["before"] == summary["after"] > 2
    assert summary["customizations"] > 0
    orphaned = summary["orphaned"]
    assert orphaned, "dropping the list view must orphan its view patch"
    assert any(
        row["kind"] == "view_patch" and str(row["target"]).endswith(".list") for row in orphaned
    )
    assert summary["diffs"], "a real v1->v2 change must produce snapshot diffs"
    assert summary["problems"] == []
    assert summary["ok"] is True
    # Scratch database dropped, export removed, shared DB untouched.
    remaining = await admin.fetch(
        "select datname from pg_database where datname = $1", summary["db"]
    )
    assert remaining == []
    assert not Path(summary["export"]).exists()
    assert os.environ.get("DATABASE_URL", mu.ADMIN_DSN) != summary["db"]


async def test_previous_release_no_tag_succeeds_without_touching_db(
    tmp_path: Path, admin: asyncpg.Connection
) -> None:
    """A tagless repo reports the message and creates no scratch database."""
    repo = tmp_path / "empty"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "uprel@test.example")
    _git(repo, "config", "user.name", "uprel")
    (repo / "README.md").write_text("no releases yet\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    before = {
        row["datname"]
        for row in await admin.fetch("select datname from pg_database where datistemplate = false")
    }
    assert ufr.resolve_from_ref(repo, None) is None
    after = {
        row["datname"]
        for row in await admin.fetch("select datname from pg_database where datistemplate = false")
    }
    assert after == before
