"""Work in a child process: what it may do, how it ends, and that it is gone then."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from erp_core import child_process
from erp_core.child_process import (
    ChildBusyError,
    ChildCaller,
    ChildCrashedError,
    ChildLimits,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    live_children,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="signals and process groups")

SCRIPT = Path(__file__).with_name("child_behaviours.py")
#: Long enough for the slowest machine; no test waits for it when all is well.
PATIENCE = 120.0
#: A killed process is gone at once; also on a slow machine not later than this.
GONE = 20.0
SOMEBODY = UUID(int=1)


def limits(
    *, seconds: float = PATIENCE, megabytes: int = 512, answer_bytes: int = 100_000
) -> ChildLimits:
    return ChildLimits(seconds, megabytes * 1024 * 1024, answer_bytes)


async def run_child(*args: Any, wait_seconds: float = PATIENCE, tenant: UUID = SOMEBODY) -> bytes:
    """The real one, for a tenant that does not matter to most tests."""
    return await child_process.run_child(*args, caller=ChildCaller(tenant, wait_seconds))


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
    end = time.monotonic() + GONE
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


async def test_a_limit_beyond_every_number_of_the_system_does_no_harm() -> None:
    """A setting with a few zeros too many must not make every PDF fail."""
    assert await run_child(SCRIPT, b"answer", limits(megabytes=10**15), "echo") == b"answer"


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
        "from uuid import UUID\n"
        "from erp_core.child_process import ChildCaller, ChildLimits, run_child\n"
        "asyncio.run(run_child(Path(sys.argv[1]), b'?',"
        f" ChildLimits({PATIENCE}, 2**29, 10), 'loop', sys.argv[2],"
        " caller=ChildCaller(UUID(int=1), 1)))"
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


async def test_a_name_from_the_child_cannot_forge_a_log() -> None:
    with pytest.raises(ChildCrashedError) as failed:
        await run_child(SCRIPT, b"?", limits(), "forge")
    text = str(failed.value)
    assert len(text) < 130
    assert text.isascii()
    assert text.isprintable()


async def test_a_helper_that_left_the_group_does_not_hold_the_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """It has the pipes of the child, and asyncio waits for the end of those."""
    told, seconds = tmp_path / "pids", 1.0
    while not _written(told):
        with pytest.raises(ChildTooSlowError):
            await run_child(SCRIPT, b"?", limits(seconds=seconds), "loop", str(told), "leave")
        seconds *= 2
    child, helper = await _pids(told)
    assert await _gone(child)
    os.kill(helper, signal.SIGKILL)  # still there: the call did not wait for its 45 seconds
    assert "does not end" not in caplog.text  # nor for the time a killed child may take


async def _running(count: int) -> None:
    async with asyncio.timeout(PATIENCE):
        while len(live_children) < count:  # noqa: ASYNC110 -- a set tells nobody
            await asyncio.sleep(0.01)


async def test_two_children_run_at_once_and_one_for_each_tenant(tmp_path: Path) -> None:
    go_on = tmp_path / "go on"
    a, b, c = (UUID(int=number) for number in range(1, 4))

    def ask(tenant: UUID) -> asyncio.Task[bytes]:
        work = run_child(SCRIPT, str(go_on).encode(), limits(), "wait for", tenant=tenant)
        return asyncio.create_task(work)

    async def finds_no_place(tenant: UUID) -> None:
        with pytest.raises(ChildBusyError):
            await run_child(SCRIPT, b"?", limits(), "echo", tenant=tenant, wait_seconds=0.05)

    # However much one tenant asks for, the others find a place at once.
    tasks = [ask(a) for _ in range(6)]
    await _running(1)
    await finds_no_place(a)
    assert len(live_children) == 1
    assert await run_child(SCRIPT, b"mine", limits(), "echo", tenant=b, wait_seconds=60) == b"mine"
    # Two tenants fill the process. Whoever comes now starts nothing.
    tasks += [ask(b)]
    await _running(2)
    await finds_no_place(c)
    assert len(live_children) == 2
    go_on.touch()
    assert await asyncio.gather(*tasks) == [b"done"] * len(tasks)
    assert not live_children


async def test_one_kind_of_work_does_not_wait_for_another(tmp_path: Path) -> None:
    """A tenant's long batch leaves its colleagues their place."""
    go_on = str(tmp_path / "go on").encode()

    async def ask(kind: str, request: bytes, what: str, wait: float) -> bytes:
        caller = ChildCaller(UUID(int=1), wait, kind)
        return await child_process.run_child(SCRIPT, request, limits(), what, caller=caller)

    batch = asyncio.create_task(ask("batch", go_on, "wait for", PATIENCE))
    await _running(1)
    assert await ask("print", b"mine", "echo", PATIENCE) == b"mine"
    with pytest.raises(ChildBusyError):
        await ask("batch", b"?", "echo", 0.05)
    (tmp_path / "go on").touch()
    assert await batch == b"done"


async def test_a_tenant_that_gave_up_leaves_its_place_free(tmp_path: Path) -> None:
    go_on = str(tmp_path / "go on").encode()
    others = [
        asyncio.create_task(run_child(SCRIPT, go_on, limits(), "wait for", tenant=UUID(int=n)))
        for n in (1, 2)
    ]
    await _running(2)
    with pytest.raises(ChildBusyError):
        await run_child(SCRIPT, b"?", limits(), "echo", tenant=UUID(int=4), wait_seconds=0.05)
    (tmp_path / "go on").touch()
    await asyncio.gather(*others)
    assert await run_child(SCRIPT, b"x", limits(), "echo", tenant=UUID(int=4)) == b"x"


@pytest.mark.parametrize(
    ("given", "limit"), [("1", 1), (" 12 ", 12), ("", 3), ("0", 3), ("-2", 3), ("many", 3)]
)
def test_a_limit_can_be_set_and_a_mistake_does_no_harm(
    monkeypatch: pytest.MonkeyPatch, given: str, limit: int
) -> None:
    monkeypatch.setenv("CHILD_PROCESSES", given)
    assert child_process.limit_from_env("CHILD_PROCESSES", 3) == limit


def test_a_limit_too_small_to_work_with_is_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MOST_MEMORY", "20")
    assert child_process.limit_from_env("MOST_MEMORY", 2048, least=256) == 256
    assert "MOST_MEMORY is too small: using 256" in caplog.text
    monkeypatch.setenv("MOST_MEMORY", "600")
    assert child_process.limit_from_env("MOST_MEMORY", 2048, least=256) == 600


async def test_the_number_of_places_can_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHILD_PROCESSES", "1")
    go_on = str(tmp_path / "go on").encode()
    first = asyncio.create_task(run_child(SCRIPT, go_on, limits(), "wait for"))
    await _running(1)
    with pytest.raises(ChildBusyError):
        await run_child(SCRIPT, b"?", limits(), "echo", tenant=UUID(int=2), wait_seconds=0.05)
    (tmp_path / "go on").touch()
    assert await first == b"done"
