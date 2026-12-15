"""The CI tenant SQL guard (issue #343): it passes on the repository and fails on a mutation."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_tenant_sql as guard  # noqa: E402

#: A real kernel statement whose tenant predicate the mutation removes.
MUTATION_FILE = "packages/erp-core/src/erp_core/db.py"
MUTATION_FROM = '"SELECT is_active FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",'
MUTATION_TO = '"SELECT is_active FROM core.tenant_member WHERE user_id = $2",'


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


def _copy_sources(target: Path) -> None:
    for pattern in guard.SOURCE_GLOBS:
        for file in ROOT.glob(pattern):
            if "/tests/" in file.as_posix():
                continue
            destination = target / file.relative_to(ROOT)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination)


def test_removing_one_tenant_predicate_fails_the_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutation proof: drop ``tenant_id = $1`` from one statement and CI fails."""
    _copy_sources(tmp_path)
    mutated = tmp_path / MUTATION_FILE
    text = mutated.read_text(encoding="utf-8")
    assert MUTATION_FROM in text, "the mutation target moved; update MUTATION_FROM"
    mutated.write_text(text.replace(MUTATION_FROM, MUTATION_TO), encoding="utf-8")

    assert guard.main(["--root", str(tmp_path), "--allowlist", str(guard.ALLOWLIST)]) == 1
    output = capsys.readouterr().out
    assert f"UNSCOPED {MUTATION_FILE}" in output
    assert "core.tenant_member" in output


def test_module_bypassing_the_tenant_connection_is_flagged(tmp_path: Path) -> None:
    module = tmp_path / "modules" / "demo" / "src" / "erp_demo" / "service.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "from erp_core.db import get_pool\n\n\n"
        "async def leak():\n"
        "    pool = await get_pool()\n"
        "    async with pool.acquire() as conn:\n"
        '        return await conn.fetch("SELECT id FROM demo.thing WHERE tenant_id = $1", 1)\n',
        encoding="utf-8",
    )
    findings = guard.scan(tmp_path)
    assert {f.message for f in findings} == {
        "get_pool() bypasses the tenant-scoped connection",
        "acquire() bypasses the tenant-scoped connection",
    }


def test_stale_and_unreasoned_allow_list_entries_fail() -> None:
    entries = [
        guard.AllowEntry("a.py", "f", "scoped by x"),
        guard.AllowEntry("b.py", "g", ""),
    ]
    findings = [guard.Finding("b.py", "g", 1, "unscoped")]
    remaining, stale, unreasoned = guard.evaluate(findings, entries)
    assert remaining == []
    assert [e.path for e in stale] == ["a.py"]
    assert [e.path for e in unreasoned] == ["b.py"]
