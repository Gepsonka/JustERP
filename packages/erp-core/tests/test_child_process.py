"""Work in a child process: what it may do, how it ends, and that it is gone then."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest
from erp_core import child_process
from erp_core.child_process import (
    ChildBusyError,
    ChildCrashedError,
    ChildLimits,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    live_children,
    run_child,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="signals and process groups")

SCRIPT = Path(__file__).with_name("child_behaviours.py")
#: Long enough for the slowest machine; no test waits for it when all is well.
PATIENCE = 120.0


def limits(
    *, seconds: float = PATIENCE, megabytes: int = 512, answer_bytes: int = 100_000
) -> ChildLimits:
    return ChildLimits(seconds, megabytes * 1024 * 1024, answer_bytes)


def _written(told: Path) -> str:
    text = told.read_text() if told.exists() else ""
    return text if text.endswith("\n") else ""


async def _pids(told: Path, *, waits_on: asyncio.Task[bytes] | None = None) -> list[int]:
    """The child and its helper, once they run."""
    end = time.monotonic() + PATIENCE
    while time.monotonic() < end and not (waits_on and waits_on.done()):
        if text := _written(told):
            return [int(pid) for pid in text.split()]
        await asyncio.sleep(0.02)
    raise AssertionError("the child did not start")


def _dead(pid: int) -> bool:
    """Ended, but its new parent has not asked how: that of a container may never do."""
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rpartition(")")[2].split()[0] == "Z"


async def _gone(pid: int) -> bool:
    end = time.monotonic() + PATIENCE
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
            if _dead(pid):
                return True
        except (ProcessLookupError, FileNotFoundError):
            return True
        await asyncio.sleep(0.02)
    os.kill(pid, signal.SIGKILL)  # leave nothing behind, also when the test fails
    return False


async def test_a_child_answers() -> None:
    request = os.urandom(300_000)  # more than a pipe holds
    assert await run_child(SCRIPT, request, limits(answer_bytes=300_000), "echo") == request
    assert not live_children


async def test_what_a_library_prints_is_no_part_of_the_answer() -> None:
    assert await run_child(SCRIPT, b"answer", limits(), "noisy") == b"answer"


async def test_a_child_knows_nothing_of_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "S3_SECRET_KEY", "AUTH_INTERNAL_SECRET", "ANYTHING_ELSE"):
        monkeypatch.setenv(name, "secret-4711")
    told = json.loads(await run_child(SCRIPT, b"?", limits(), "environment"))
    assert "secret-4711" not in told.values()
    allowed = {*child_process._PASSED_ON, "MALLOC_ARENA_MAX"}
    # macOS and Python add their own.
    assert set(told) - allowed <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}


async def test_a_child_has_no_files_no_network_and_no_programs() -> None:
    tried = json.loads(await run_child(SCRIPT, b"?", limits(), "reach out"))
    assert tried
    assert [way for way, refused in tried.items() if not refused] == []


async def test_a_child_can_still_load_code() -> None:
    assert await run_child(SCRIPT, b"?", limits(), "own code") == b"wave jinja2.meta"


async def test_a_child_finds_the_libraries_this_process_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The libraries of a module installed at run time are in a directory of their own."""
    (tmp_path / "only_the_parent_knows.py").write_text("ANSWER = b'found'\n")
    monkeypatch.syspath_prepend(tmp_path)
    assert await run_child(SCRIPT, b"?", limits(), "imports") == b"found"
    # The working directory holds more than code, such as an .env file.
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ChildCrashedError, match="ModuleNotFoundError"):
        await run_child(SCRIPT, b"?", limits(), "imports")


@pytest.mark.parametrize("slow", ["loop", "sleep"])
async def test_a_slow_child_is_killed_with_what_it_started(tmp_path: Path, slow: str) -> None:
    told, seconds = tmp_path / "pids", 1.0
    while True:
        with pytest.raises(ChildTooSlowError):
            await run_child(SCRIPT, b"?", limits(seconds=seconds), slow, str(told))
        assert not live_children
        if _written(told):
            break
        seconds *= 2  # killed before it could say who it is: a slow machine
    assert [await _gone(pid) for pid in await _pids(told)] == [True, True]


async def test_a_child_is_killed_when_nobody_waits_any_more(tmp_path: Path) -> None:
    told = tmp_path / "pids"
    task = asyncio.create_task(run_child(SCRIPT, b"?", limits(), "loop", str(told)))
    pids = await _pids(told, waits_on=task)
    assert live_children == {pids[0]}
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not live_children
    assert [await _gone(pid) for pid in pids] == [True, True]


async def test_a_child_ends_when_its_parent_is_killed(tmp_path: Path) -> None:
    """Nobody is left to kill it: a worker that ran out of memory, or was stopped by force."""
    told = tmp_path / "pids"
    program = (
        "import asyncio, sys; from pathlib import Path\n"
        "from erp_core.child_process import ChildLimits, run_child\n"
        "asyncio.run(run_child(Path(sys.argv[1]), b'?',"
        f" ChildLimits({PATIENCE}, 2**29, 10), 'loop', sys.argv[2]))"
    )
    parent = await asyncio.create_subprocess_exec(
        sys.executable, "-c", program, str(SCRIPT), str(told)
    )
    try:
        pids = await _pids(told)
    finally:
        parent.kill()
        await parent.wait()
    assert [await _gone(pid) for pid in pids] == [True, True]


async def test_too_much_memory_is_told_apart() -> None:
    with pytest.raises(ChildOutOfMemoryError):
        await run_child(SCRIPT, b"?", limits(megabytes=256), "hoard")
    assert not live_children


async def test_a_library_that_gets_no_memory_aborts() -> None:
    said = b"GLib-ERROR: failed to allocate 4096 bytes"
    with pytest.raises(ChildOutOfMemoryError):
        await run_child(SCRIPT, said, limits(), "crash")


async def test_a_crash_is_told_without_quoting_anything() -> None:
    with pytest.raises(ChildCrashedError) as crashed:
        await run_child(SCRIPT, b"Kovacs Anna", limits(), "crash")
    assert "Kovacs" not in str(crashed.value)
    with pytest.raises(ChildCrashedError, match="ValueError") as failed:
        await run_child(SCRIPT, b"Kovacs Anna", limits(), "fail")
    assert "Kovacs" not in str(failed.value)


async def test_an_answer_can_be_too_big() -> None:
    with pytest.raises(ChildOutOfMemoryError):
        await run_child(SCRIPT, b"x" * 101, limits(answer_bytes=100), "echo")


async def test_only_a_few_children_run_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    go_on = tmp_path / "go on"
    at_once = child_process._AT_ONCE
    tasks = [
        asyncio.create_task(run_child(SCRIPT, str(go_on).encode(), limits(), "wait for"))
        for _ in range(at_once + 2)
    ]
    while len(live_children) < at_once:  # noqa: ASYNC110 -- a set tells nobody
        await asyncio.sleep(0.01)
    # Whoever comes now does not wait for ever, and starts nothing.
    with monkeypatch.context() as patched:
        patched.setattr(child_process, "_WAIT_SECONDS", 0.05)
        with pytest.raises(ChildBusyError):
            await run_child(SCRIPT, b"?", limits(), "echo")
    assert len(live_children) == at_once
    go_on.touch()
    assert await asyncio.gather(*tasks) == [b"done"] * len(tasks)
    assert not live_children
