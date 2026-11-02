"""Workflow hygiene: no folded line continuations in `run:` steps (issue #58).

A plain YAML scalar folds ``\\`` + newline into ``\\ `` (backslash +
space), which the shell passes through as a literal argument instead
of a continuation: ``playwright install \\ --with-deps chromium`` ran
as ``install``, `` --with-deps``, ``chromium``. Multi-line shell must
use ``run: |``. This fails on any backslash+space inside a `run:`
value (correct ``|`` blocks keep ``\\`` + newline, never ``\\ ``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = ("tests.yml", "ci.yml", "release.yml")


def _run_steps(document: object, path: str) -> list[str]:
    found: list[str] = []
    if isinstance(document, dict):
        for key, value in document.items():
            if key == "run" and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_run_steps(value, path))
    elif isinstance(document, list):
        for value in document:
            found.extend(_run_steps(value, path))
    return found


def test_no_folded_continuations() -> None:
    """Every multi-line `run:` uses a block scalar, not a folded plain scalar."""
    root = Path(__file__).resolve().parents[3] / ".github" / "workflows"
    for name in WORKFLOWS:
        document = yaml.safe_load((root / name).read_text())
        for script in _run_steps(document, name):
            assert "\\ " not in script, f"{name}: folded continuation in run: {script[:80]!r}"
