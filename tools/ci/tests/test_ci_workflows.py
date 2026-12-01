r"""Workflow hygiene pins (issues #58, #290).

No folded line continuations in `run:` steps: a plain YAML scalar folds
``\\`` + newline into ``\\ `` (backslash + space), which the shell
passes through as a literal argument instead of a continuation:
``playwright install \\ --with-deps chromium`` ran as ``install``,
`` --with-deps``, ``chromium``. Multi-line shell must use ``run: |``.
This fails on any backslash+space inside a `run:` value (correct ``|``
blocks keep ``\\`` + newline, never ``\\ ``).

Plus the pilot live pin: the pilot job sets ``PILOT_ALLOW_SHARED_STACK=1``
so the seed guard (which refuses the default stack ports) lets the
throwaway CI runner seed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = ("tests.yml", "ci.yml", "release.yml")


def _run_steps(document: object) -> list[str]:
    found: list[str] = []
    if isinstance(document, dict):
        for key, value in document.items():
            if key == "run" and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_run_steps(value))
    elif isinstance(document, list):
        for value in document:
            found.extend(_run_steps(value))
    return found


def _workflows_root() -> Path:
    return Path(__file__).resolve().parents[3] / ".github" / "workflows"


def test_no_folded_continuations() -> None:
    """Every multi-line `run:` uses a block scalar, not a folded plain scalar."""
    root = _workflows_root()
    for name in WORKFLOWS:
        document = yaml.safe_load((root / name).read_text())
        for script in _run_steps(document):
            assert "\\ " not in script, f"{name}: folded continuation in run: {script[:80]!r}"


def test_pilot_live_pins_shared_stack_override() -> None:
    """The pilot live job sets ``PILOT_ALLOW_SHARED_STACK=1``.

    The seed guard (``apps/api/tests/pilot_seed.py``) refuses the
    default stack ports the throwaway CI runner uses, so without the
    pin the live Playwright run could never seed. Pinned here so a
    workflow edit that drops the variable fails fast instead of
    failing the pilot job at seed time.
    """
    document = yaml.safe_load((_workflows_root() / "tests.yml").read_text())
    assert isinstance(document, dict)
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    pilot = jobs.get("pilot")
    assert isinstance(pilot, dict)
    steps = pilot.get("steps")
    assert isinstance(steps, list)
    pinned = [
        step
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("env"), dict)
        and step["env"].get("PILOT_ALLOW_SHARED_STACK") == "1"
    ]
    assert pinned, "pilot live job must pin PILOT_ALLOW_SHARED_STACK=1 (seed guard)"
