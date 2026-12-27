"""A request's rights come from ``for_request`` and ``for_context`` (issue #536).

Made by hand from the caller's ids, a handle or a permission store has the rights
of a person, also when the caller is a service account: its scopes and limits would
not count.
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


def bare_stores(source: str) -> list[int]:
    """The lines of functions with the caller's context that build a store without it."""
    return [
        node.lineno
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(given.arg == "ctx" for given in (*function.args.args, *function.args.kwonlyargs))
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and ast.unparse(node) == "PermissionStore()"
    ]


def test_no_route_builds_its_own_handle() -> None:
    files = [
        *ROOT.glob("apps/api/src/**/*.py"),
        *ROOT.glob("modules/*/src/**/*.py"),
    ]
    assert len(files) > 200
    found = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in files
        for check in (by_hand, bare_stores)
        for line in check(path.read_text())
    ]
    assert found == []


def test_the_check_finds_one() -> None:
    assert by_hand("e = EngineHandle(tx=tx, user_id=UUID(ctx.user_id))") == [1]
    assert by_hand("e = EngineHandle.for_request(ctx, tx, registries)") == []
    assert by_hand("e = EngineHandle(tx=tx, user_id=target)") == []
    assert bare_stores("async def f(ctx, tx):\n    s = PermissionStore()") == [2]
    assert bare_stores("def f(*, ctx):\n    s = PermissionStore.for_context(ctx)") == []
    assert bare_stores("def f(person):\n    s = PermissionStore()") == []
