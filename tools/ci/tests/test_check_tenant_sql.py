"""The CI tenant SQL guard (issue #343): it passes on the repository and fails on a mutation."""

from __future__ import annotations

import ast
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


def test_stale_unreasoned_and_recounted_allow_list_entries_fail() -> None:
    entries = [
        guard.AllowEntry("a.py", "f", "Scoped by x.", 1),
        guard.AllowEntry("b.py", "g", "", 1),
        guard.AllowEntry("c.py", "h", "Scoped by y.", 1),
        guard.AllowEntry("d.py", "k", "Scoped by z.", 2),
    ]
    findings = [
        guard.Finding("b.py", "g", 1, "unscoped"),
        guard.Finding("c.py", "h", 1, "unscoped"),
        guard.Finding("c.py", "h", 9, "new SQL in an allow-listed function"),
        guard.Finding("d.py", "k", 1, "unscoped"),
        guard.Finding("d.py", "k", 2, "unscoped"),
    ]
    remaining, problems = guard.evaluate(findings, entries)
    assert remaining == []
    assert problems == [
        "STALE allow-list entry (no finding left): a.py [f]",
        "allow-list reason must be a full sentence: b.py [g]",
        "allow-list entry expects 1 finding(s), found 2: c.py [h]",
    ]


def test_dynamic_operands_are_holes_and_conditionals_fork() -> None:
    """A non-literal ``+`` operand proves nothing; each conditional branch is analysed."""
    tree = ast.parse(
        "def f(where, wanted):\n"
        "    a = 'SELECT id FROM crm.customer WHERE ' + where\n"
        "    b = ('SELECT id FROM crm.customer WHERE tenant_id = $1'\n"
        "         + (' AND id = $2' if wanted else ' OR id = $2'))\n"
    )
    visitor = guard._Visitor("x.py", module_code=False)
    visitor.visit(tree)
    lines = sorted({f.line for f in visitor.findings})
    assert lines == [2, 3]


def test_too_many_conditional_variants_is_a_finding() -> None:
    fragments = "".join(f"\n        + (' AND c{i} = 1' if f{i} else '')" for i in range(5))
    head = "async def f(c, f0, f1, f2, f3, f4):\n    await c.fetch(\n"
    sql = "        'SELECT * FROM crm.customer WHERE tenant_id = $1'"
    source = head + sql + fragments + ",\n        t,\n    )\n"
    visitor = guard._Visitor("x.py", module_code=False)
    visitor.visit(ast.parse(source))
    expected = (
        "SQL forks into more than 16 conditional variants; build it from fewer "
        "conditional fragments so every variant is analysed"
    )
    assert [f.message for f in visitor.findings] == [expected]


def test_module_tenant_function_declarations_are_read_statically(tmp_path: Path) -> None:
    module = tmp_path / "modules" / "quality2" / "src" / "erp_quality2" / "service.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "from erp_core.data import register_tenant_function\n"
        'register_tenant_function("quality2.owner_email", tenant_arg=0)\n\n\n'
        "async def f(c, t, u):\n"
        '    await c.fetchval("SELECT quality2.owner_email($1, $2)", t, u)\n'
        '    await c.fetchval("SELECT quality2.other_fn($1)", t)\n',
        encoding="utf-8",
    )
    findings = guard.scan(tmp_path)
    assert [f.line for f in findings] == [7]
    assert "quality2.other_fn() is not a registered" in findings[0].message
