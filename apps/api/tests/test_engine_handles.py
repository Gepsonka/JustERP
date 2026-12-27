"""A request's engine is made by ``EngineHandle.for_request`` and nowhere by hand (issue #536).

A handle put together from the caller's ids has the rights of a person, also when
the caller is a service account: its scopes and limits would not count.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def by_hand(source: str) -> list[int]:
    """The lines that build a handle without looking at the caller's account."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        given = {keyword.arg: ast.unparse(keyword.value) for keyword in node.keywords}
        if node.func.id == "EngineHandle" and "ctx.user_id" in given.get("user_id", ""):
            lines.append(node.lineno)
    return lines


def test_no_route_builds_its_own_handle() -> None:
    files = [
        *ROOT.glob("apps/api/src/**/*.py"),
        *ROOT.glob("modules/*/src/**/*.py"),
    ]
    assert len(files) > 200
    found = {
        f"{path.relative_to(ROOT)}:{line}" for path in files for line in by_hand(path.read_text())
    }
    assert found == set()


def test_the_check_finds_one() -> None:
    assert by_hand("e = EngineHandle(tx=tx, user_id=UUID(ctx.user_id))") == [1]
    assert by_hand("e = EngineHandle.for_request(ctx, tx, registries)") == []
    assert by_hand("e = EngineHandle(tx=tx, user_id=target)") == []
