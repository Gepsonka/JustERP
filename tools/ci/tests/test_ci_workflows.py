r"""Workflow hygiene pins (issues #58, #290).

No folded line continuations in `run:` steps: a plain YAML scalar folds
``\\`` + newline into ``\\ `` (backslash + space), which the shell
passes through as a literal argument instead of a continuation:
``playwright install \\ --with-deps chromium`` ran as ``install``,
`` --with-deps``, ``chromium``. Multi-line shell must use ``run: |``.
This fails on any backslash+space inside a `run:` value (correct ``|``
blocks keep ``\\`` + newline, never ``\\ ``).

Plus the pilot live pin: the pilot job sets ``PILOT_ALLOW_SHARED_STACK=1``
so the seed guard (which refuses the shared development databases) lets
the throwaway CI runner seed.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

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
    shared development database name (``justerp``) the throwaway CI
    runner uses, so without the pin the live Playwright run could never
    seed. Pinned here so a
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


RUNNER = "${{ vars.CI_RUNNER || 'ubicloud-standard-2' }}"
# Heavy jobs (browsers, docker compose stacks, kind) default to the 4 vCPU Ubicloud size.
LARGE_RUNNER = "${{ vars.CI_RUNNER || 'ubicloud-standard-4' }}"
LARGE_JOBS = {
    ("tests.yml", "e2e"),
    ("tests.yml", "pilot"),
    ("tests.yml", "selfhost"),
    ("tests.yml", "distribution"),
    ("helm.yml", "kind"),
}
UV_VERSION = "0.13.11"


def _all_workflows() -> list[tuple[str, dict[str, object]]]:
    root = _workflows_root()
    loaded: list[tuple[str, dict[str, object]]] = []
    for path in sorted(root.glob("*.yml")):
        document = yaml.safe_load(path.read_text())
        assert isinstance(document, dict)
        loaded.append((path.name, document))
    return loaded


def _steps_using(document: dict[str, object], action: str) -> list[dict[str, Any]]:
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    found: list[dict[str, Any]] = []
    for job in jobs.values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith(f"{action}@"):
                found.append(step)
    return found


def test_every_job_runner_is_switchable() -> None:
    """Every job takes its runner from the CI_RUNNER variable (issue #338).

    Unset, CI runs on Ubicloud: `ubicloud-standard-2`, or `ubicloud-standard-4`
    for the heavy jobs. Setting the repository variable (for example to
    `ubuntu-24.04`) moves every job to that runner without a code change.
    Reusable workflow calls (`uses:`) have no `runs-on`.
    """
    for name, document in _all_workflows():
        jobs = document["jobs"]
        assert isinstance(jobs, dict)
        for job_name, job in jobs.items():
            if "uses" in job:
                continue
            expected = LARGE_RUNNER if (name, job_name) in LARGE_JOBS else RUNNER
            message = f"{name}: job {job_name} runs-on is not switchable"
            assert job.get("runs-on") == expected, message


def test_tool_versions_are_pinned() -> None:
    """The uv and Node versions are pinned to exact versions so a release cannot change CI."""
    for name, document in _all_workflows():
        for step in _steps_using(document, "astral-sh/setup-uv"):
            assert step.get("with", {}).get("version") == UV_VERSION, f"{name}: setup-uv unpinned"
        for step in _steps_using(document, "actions/setup-node"):
            node = str(step.get("with", {}).get("node-version", ""))
            assert re.fullmatch(r"\d+\.\d+\.\d+", node), f"{name}: node-version {node!r} not exact"


def _workflow(name: str) -> dict[Any, Any]:
    document = yaml.safe_load((_workflows_root() / name).read_text())
    assert isinstance(document, dict)
    return document


def test_selfhost_smoke_test_is_wired_end_to_end() -> None:
    """Issue #328: the compose quick start runs as the ``selfhost`` job.

    The reusable workflow declares the input and the job (gated on it, running
    the smoke script); ci.yml forwards the scope output, and release.yml always
    runs it.
    """
    tests = _workflow("tests.yml")
    # YAML 1.1 reads the bare `on` key as True.
    trigger = tests.get("on") or tests[True]
    inputs = trigger["workflow_call"]["inputs"]
    assert inputs["selfhost"]["type"] == "boolean"
    job = tests["jobs"]["selfhost"]
    assert job["if"] == "inputs.selfhost"
    assert any(step.get("run") == "tools/ci/selfhost-smoke.sh" for step in job["steps"])

    ci = _workflow("ci.yml")
    assert ci["jobs"]["scope"]["outputs"]["selfhost"] == "${{ steps.scopes.outputs.selfhost }}"
    assert (
        ci["jobs"]["tests"]["with"]["selfhost"] == "${{ needs.scope.outputs.selfhost == 'true' }}"
    )

    release = _workflow("release.yml")
    assert release["jobs"]["tests"]["with"]["selfhost"] is True


def test_the_distribution_smoke_test_is_wired_end_to_end() -> None:
    """Issue #608: nothing built the web image of a distribution, and it did not compile."""
    tests = _workflow("tests.yml")
    trigger = tests.get("on") or tests[True]
    assert trigger["workflow_call"]["inputs"]["distribution"]["type"] == "boolean"
    job = tests["jobs"]["distribution"]
    assert job["if"] == "inputs.distribution"
    assert any("tools/ci/distribution_smoke.py" in step.get("run", "") for step in job["steps"])

    ci = _workflow("ci.yml")
    output = "${{ steps.scopes.outputs.distribution }}"
    assert ci["jobs"]["scope"]["outputs"]["distribution"] == output
    chosen = "${{ needs.scope.outputs.distribution == 'true' }}"
    assert ci["jobs"]["tests"]["with"]["distribution"] == chosen
    assert _workflow("release.yml")["jobs"]["tests"]["with"]["distribution"] is True


def test_database_test_shards_are_wired_end_to_end() -> None:
    """Issue #422: the split database tests run what scopes.py selects.

    Both callers forward the matrix, the job runs each shard's arguments, and
    the `db` job fails when the matrix is empty (a skipped matrix would pass).
    """
    ci = _workflow("ci.yml")
    assert ci["jobs"]["scope"]["outputs"]["db_shards"] == "${{ steps.scopes.outputs.db_shards }}"
    assert ci["jobs"]["tests"]["with"]["db_shards"] == "${{ needs.scope.outputs.db_shards }}"
    release = _workflow("release.yml")
    assert release["jobs"]["scope"]["outputs"]["db_shards"] == (
        "${{ steps.scopes.outputs.db_shards }}"
    )
    assert release["jobs"]["tests"]["with"]["db"] is True
    assert release["jobs"]["tests"]["with"]["db_shards"] == "${{ needs.scope.outputs.db_shards }}"

    tests = _workflow("tests.yml")
    shards = tests["jobs"]["db-tests"]
    assert shards["if"] == "inputs.db_shards != '[]'"
    assert shards["strategy"]["matrix"]["shard"] == "${{ fromJSON(inputs.db_shards) }}"
    assert shards["strategy"]["fail-fast"] is False
    pytest_step = shards["steps"][-1]
    assert pytest_step["env"]["PYTEST_ARGS"] == "${{ matrix.shard.args }}"
    assert 'uv run pytest -c pyproject.toml -m db "${args[@]}"' in pytest_step["run"]

    guard = tests["jobs"]["db"]["steps"][0]
    assert guard["if"] == "inputs.db_shards == '[]' || inputs.db_shards == ''"
    assert "exit 1" in guard["run"]

    runs = [step.get("run", "") for job in tests["jobs"].values() for step in job["steps"]]
    assert any("tools/ci/check_db_test_shards.py" in run for run in runs)
    upgrade = tomllib.loads((_workflows_root().parents[1] / "tools/ci/scopes.toml").read_text())
    assert any(
        upgrade["db_tests"]["upgrade"] in step.get("run", "")
        for step in tests["jobs"]["upgrade"]["steps"]
    )


def test_no_test_job_can_fail_quietly() -> None:
    for job_name, job in _workflow("tests.yml")["jobs"].items():
        assert "continue-on-error" not in job, job_name
        for step in job["steps"]:
            assert "continue-on-error" not in step, job_name


@pytest.mark.parametrize(
    ("results", "passes"),
    [
        ("success success", True),
        ("success skipped", True),
        ("success failure", False),
        ("success cancelled", False),
        ("failure skipped", False),
    ],
)
def test_ci_result_script(results: str, passes: bool) -> None:
    """The required "CI result" step, run as the runner runs it.

    A reusable workflow (`tests`) ends `failure` when any of its jobs or matrix
    legs fails and `cancelled` when one is cancelled.
    """
    job = _workflow("ci.yml")["jobs"]["result"]
    assert job["if"] == "always()"
    assert job["needs"] == ["scope", "tests"]
    script = job["steps"][0]["run"]
    run = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        env={"RESULTS": results},
        capture_output=True,
        check=False,
    )
    assert (run.returncode == 0) is passes


CALLERS = ["ci.yml", "release.yml"]


@pytest.mark.parametrize("name", CALLERS)
def test_the_result_job_needs_every_job(name: str) -> None:
    jobs = _workflow(name)["jobs"]
    assert set(jobs["result"]["needs"]) == set(jobs) - {"result"}


@pytest.mark.parametrize("name", CALLERS)
def test_callers_pass_every_input(name: str) -> None:
    """An input a caller leaves out keeps its default, which skips the job."""
    tests = _workflow("tests.yml")
    trigger = tests.get("on") or tests[True]
    passed = _workflow(name)["jobs"]["tests"]["with"]
    assert set(passed) == set(trigger["workflow_call"]["inputs"])


@pytest.mark.parametrize("name", CALLERS)
def test_a_crash_of_the_scope_script_fails_its_step(name: str, tmp_path: Path) -> None:
    steps = _workflow(name)["jobs"]["scope"]["steps"]
    step = next(step for step in steps if step.get("id") == "scopes")
    broken = tmp_path / "python3"
    broken.write_text("#!/bin/sh\nexit 1\n")
    broken.chmod(0o755)
    # GitHub runs `shell: bash` with pipefail, and a step without a `shell` with `bash -e`.
    shell = ["bash", "-eo", "pipefail"] if step.get("shell") == "bash" else ["bash", "-e"]
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(tmp_path / "out")}
    run = subprocess.run([*shell, "-c", step["run"]], env=env, capture_output=True, check=False)
    assert run.returncode != 0
