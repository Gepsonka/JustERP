"""Heavy or untrusted work in a child process that can be killed.

A thread cannot be stopped: work that turns out too heavy would keep a
processor busy long after everybody gave up on it. :func:`run_child` starts a
script with one request, waits for its one answer, and kills the process with
everything it started, however the wait ends. Should this process die first,
the child notices and ends itself (:mod:`erp_core.child_side`).

The child gets a time and a memory limit, and nothing of this process: no
environment, so no addresses, keys or tokens, and no files or network. What it
needs is in the request.

Starting Python and loading a big library costs up to a second. So give one
child a whole batch rather than one child per item.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from weakref import WeakKeyDictionary

from erp_core.child_side import ANSWER, HEAD_BYTES, OUT_OF_MEMORY, OUT_OF_MEMORY_EXIT

__all__ = [
    "ChildBusyError",
    "ChildCrashedError",
    "ChildError",
    "ChildLimits",
    "ChildOutOfMemoryError",
    "ChildTooSlowError",
    "live_children",
    "run_child",
]

#: Children of one process at a time. The others wait: several heavy ones
#: together would take the whole machine.
_AT_ONCE: Final = 2
#: Whoever waits longer for a place gives up; it may hold a database connection.
_WAIT_SECONDS: Final = 15.0
#: Of what a child writes to its standard error, for finding out why it ended.
_LAST_WORDS_BYTES: Final = 2_000
#: How C libraries end when they get no memory: they say so and abort.
_NO_MEMORY: Final = re.compile(rb"alloc|out of memory", re.IGNORECASE)

#: What a child may know of the environment: where libraries, fonts and their
#: caches are, and its language.
_PASSED_ON: Final = (
    "DYLD_FALLBACK_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "FONTCONFIG_FILE",
    "FONTCONFIG_PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
    "PATH",
    "SYSTEMROOT",
    "WEASYPRINT_DLL_DIRECTORIES",
    "XDG_CACHE_HOME",
    "XDG_DATA_DIRS",
)


class ChildError(Exception):
    """The child gave no answer. The text is for the log."""


class ChildTooSlowError(ChildError):
    """It was killed at its time limit."""


class ChildOutOfMemoryError(ChildError):
    """It needed more memory than it may have, or its answer was too big."""


class ChildCrashedError(ChildError):
    """It ended by itself, by an error or a signal."""


class ChildBusyError(Exception):
    """No child was started, because too many others run. Try again later."""


@dataclass(frozen=True, slots=True)
class ChildLimits:
    """What one child may use."""

    seconds: float
    memory_bytes: int
    answer_bytes: int


#: The process ids of the children that run now.
live_children: Final[set[int]] = set()

# Per event loop, because a semaphore belongs to one.
_places: Final[WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]] = (
    WeakKeyDictionary()
)


async def run_child(script: Path, request: bytes, limits: ChildLimits, *args: str) -> bytes:
    """Give ``request`` to a new process that runs ``script``, and return its answer.

    The script calls :func:`erp_core.child_side.serve`; it finds ``args`` in
    ``sys.argv[2:]``. Raises a :class:`ChildError` when there is no answer, and
    :class:`ChildBusyError` when there was no place for a child. The time limit
    starts when the child does, not while it waits for a place.
    """
    async with _place():
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(script),
            _settings(limits),
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_environment(),
            start_new_session=True,
        )
        live_children.add(process.pid)
        try:
            async with asyncio.timeout(limits.seconds):
                return await _ask(process, request, limits.answer_bytes)
        except TimeoutError as exc:
            raise ChildTooSlowError(f"killed after {limits.seconds:g} s") from exc
        finally:
            _kill(process)
            try:
                await process.wait()
            finally:
                live_children.discard(process.pid)


@asynccontextmanager
async def _place() -> AsyncIterator[None]:
    places = _places.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(_AT_ONCE))
    try:
        async with asyncio.timeout(_WAIT_SECONDS):
            await places.acquire()
    except TimeoutError as exc:
        raise ChildBusyError(f"no place within {_WAIT_SECONDS:g} s") from exc
    try:
        yield
    finally:
        places.release()


def _settings(limits: ChildLimits) -> str:
    """The limits, and where to look for code.

    ``-I`` knows only what is installed with Python. This process may have
    added directories, such as the libraries of a module installed at run time;
    the working directory is not one of them, because it holds more than code.
    """
    here = Path.cwd()
    return json.dumps(
        {
            # Only for a child nobody watches any more: the clock comes first.
            "cpu_seconds": math.ceil(limits.seconds) + 5,
            "memory_bytes": limits.memory_bytes,
            "path": [p for p in sys.path if Path(p).is_absolute() and Path(p) != here],
        }
    )


def _environment() -> dict[str, str]:
    known = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    # glibc reserves address space per thread, which would count as memory.
    return {**known, "MALLOC_ARENA_MAX": "1"}


async def _ask(process: asyncio.subprocess.Process, request: bytes, most: int) -> bytes:
    assert process.stdin is not None  # noqa: S101 -- all are pipes
    assert process.stdout is not None  # noqa: S101 -- all are pipes
    assert process.stderr is not None  # noqa: S101 -- all are pipes
    last_words = asyncio.create_task(_last_words(process.stderr))
    try:
        # Left open afterwards: its end tells the child that this process is gone.
        process.stdin.write(len(request).to_bytes(HEAD_BYTES - 1))
        process.stdin.write(request)
        with contextlib.suppress(ConnectionError):  # it ended early: see below
            await process.stdin.drain()
        head = await process.stdout.readexactly(HEAD_BYTES)
        size = int.from_bytes(head[1:])
        if head[:1] == OUT_OF_MEMORY:
            raise ChildOutOfMemoryError("reached its memory limit")
        if size > most:
            raise ChildOutOfMemoryError(f"an answer of {size} bytes, at most {most} are allowed")
        answer = await process.stdout.readexactly(size)
    except asyncio.IncompleteReadError:
        code = await process.wait()
        _kill(process)  # what it started may hold its standard error open
        raise _how_it_ended(code, await last_words) from None
    finally:
        last_words.cancel()
    if head[:1] != ANSWER:
        raise ChildCrashedError(f"failed with {answer.decode(errors='replace')}")
    return answer


async def _last_words(stream: asyncio.StreamReader) -> bytes:
    """Read all, or the child would wait for it; keep the end."""
    end = b""
    while more := await stream.read(65_536):
        end = (end + more)[-_LAST_WORDS_BYTES:]
    return end


def _how_it_ended(code: int, last_words: bytes) -> ChildError:
    # Never quote the last words: they may contain parts of a document.
    if code == -getattr(signal, "SIGXCPU", 0):
        return ChildTooSlowError("reached its limit of processor time")
    # Nobody here has killed it yet: SIGKILL comes from a system short of memory.
    if code in (OUT_OF_MEMORY_EXIT, -getattr(signal, "SIGKILL", 0)) or _NO_MEMORY.search(
        last_words
    ):
        return ChildOutOfMemoryError(f"ended without memory (exit {code})")
    return ChildCrashedError(f"ended with exit {code}")


def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill the child and everything it started (it leads a process group)."""
    # Gone already, or on macOS: ended and not collected yet.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
