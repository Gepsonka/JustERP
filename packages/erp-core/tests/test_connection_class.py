"""Every connection the product opens checks its commits (issue #418)."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
#: Shipped code. ``erp_core.testing`` and the test suites open plain connections.
SOURCES = ("packages/*/src", "apps/*/src", "modules/*/src", "tools/erp-cli/src")


def unchecked_connections(source: str) -> list[int]:
    """Lines that open an asyncpg connection or pool without ``CheckedConnection``."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if ast.unparse(node.func) not in ("asyncpg.connect", "asyncpg.create_pool"):
            continue
        classes = [ast.unparse(kw.value) for kw in node.keywords if kw.arg == "connection_class"]
        if classes != ["CheckedConnection"]:
            lines.append(node.lineno)
    return lines


def test_every_connection_checks_its_commits() -> None:
    files = [
        path
        for pattern in SOURCES
        for root in ROOT.glob(pattern)
        for path in root.rglob("*.py")
        if "erp_core/testing/" not in path.as_posix()
    ]
    assert files
    unchecked = [
        f"{path.relative_to(ROOT)}:{line}: pass connection_class=CheckedConnection"
        for path in files
        for line in unchecked_connections(path.read_text(encoding="utf-8"))
    ]
    assert unchecked == []


def test_the_check_finds_a_plain_connection() -> None:
    assert unchecked_connections(
        "a = asyncpg.connect(url)\n"
        "b = asyncpg.create_pool(url, connection_class=asyncpg.Connection)\n"
        "c = asyncpg.connect(url, connection_class=CheckedConnection)\n"
    ) == [1, 2]
