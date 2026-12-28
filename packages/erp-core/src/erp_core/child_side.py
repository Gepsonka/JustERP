"""What runs inside a child of :mod:`erp_core.child_process`.

A child script hands :func:`serve` a function that loads what it needs and
returns the work::

    if __name__ == "__main__":
        serve(load)

The process first limits itself, then loads, then closes the door to files and
the network, and only then reads the request. It answers once and ends.

This file imports the standard library only: a child must start fast and must
not load settings, the database layer or a module's package (:func:`bare_package`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
import zoneinfo
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Final, NoReturn

try:
    import resource
except ImportError:  # Windows: the time limit of the parent has to do
    resource = None  # type: ignore[assignment]

__all__ = [
    "ANSWER",
    "FAILURE",
    "HEAD_BYTES",
    "OUT_OF_MEMORY",
    "OUT_OF_MEMORY_EXIT",
    "bare_package",
    "serve",
]

#: An answer starts with one of these and the length of what follows.
ANSWER: Final = b"A"
OUT_OF_MEMORY: Final = b"M"
#: What follows is the type of the exception, never its text: that can quote a document.
FAILURE: Final = b"F"
_LENGTH_BYTES: Final = 8
HEAD_BYTES: Final = 1 + _LENGTH_BYTES

#: For a child that cannot answer any more.
OUT_OF_MEMORY_EXIT: Final = 86

#: Seconds between SIGXCPU, which says why, and the kernel's SIGKILL.
_CPU_MARGIN: Final = 5

#: Audit events of Python for the network, other programs and changes to files.
_FORBIDDEN: Final = (
    "socket.",
    "sqlite3.",
    "ctypes.",
    "subprocess.",
    "os.system",
    "os.exec",
    "os.fork",
    "os.posix_spawn",
    "os.spawn",
    "os.startfile",
    "pty.",
    "os.chmod",
    "os.chown",
    "os.mkdir",
    "os.remove",
    "os.rename",
    "os.rmdir",
    "os.link",
    "os.symlink",
    "os.truncate",
    "shutil.",
    "tempfile.",
)

type Work = Callable[[bytes], bytes]


def bare_package(name: str, script: str) -> None:
    """Make the package next to ``script`` importable without running its ``__init__``.

    That of an ERP module loads its routes, and with them the engine.
    """
    package = ModuleType(name)
    package.__path__ = [str(Path(script).parent)]
    sys.modules[name] = package


def serve(load: Callable[[], Work]) -> NoReturn:
    """Answer the one request of the parent, then end the process."""
    limits: dict[str, Any] = json.loads(sys.argv[1])
    # Whatever prints to the standard output must not end up in the answer.
    out = os.dup(1)
    os.dup2(2, 1)
    _limit(int(limits["cpu_seconds"]), int(limits["memory_bytes"]))
    sys.path.extend(path for path in limits["path"] if path not in sys.path)
    kind, answer = FAILURE, b""
    try:
        work = load()
        _close_the_door()
        request = _read_request()
        threading.Thread(target=_end_with_the_parent, daemon=True).start()
        kind, answer = ANSWER, work(request)
    except MemoryError:
        kind, answer = OUT_OF_MEMORY, b""
    except Exception as exc:  # noqa: BLE001 -- the parent decides what it means
        answer = type(exc).__name__.encode()
    with os.fdopen(out, "wb") as stream:
        stream.write(kind + len(answer).to_bytes(_LENGTH_BYTES))
        stream.write(answer)
    os._exit(0)  # without the tidying up of the interpreter, which takes a while


def _read_request() -> bytes:
    size = int.from_bytes(sys.stdin.buffer.read(_LENGTH_BYTES))
    request = sys.stdin.buffer.read(size)
    if not request or len(request) < size:
        os._exit(1)  # the parent is gone
    return request


def _limit(cpu_seconds: int, memory_bytes: int) -> None:
    """Let the kernel stop this process, also when nobody watches it any more."""
    if resource is None:
        return
    for limit, soft, hard in (
        (resource.RLIMIT_CPU, cpu_seconds, cpu_seconds + _CPU_MARGIN),
        (resource.RLIMIT_AS, memory_bytes, memory_bytes),
        # A dump of the memory would leave the document on the disk.
        (resource.RLIMIT_CORE, 0, 0),
    ):
        # Refused by some systems, above a limit the parent already has, and
        # beyond any number the system knows, which limits nothing.
        with contextlib.suppress(OSError, ValueError, OverflowError):
            resource.setrlimit(limit, (soft, hard))
    if sys.platform == "darwin":
        # macOS accepts RLIMIT_AS and ignores it.
        threading.Thread(target=_watch_memory, args=(memory_bytes,), daemon=True).start()


def _watch_memory(memory_bytes: int) -> None:
    assert resource is not None  # noqa: S101 -- only started where it exists
    while resource.getrusage(resource.RUSAGE_SELF).ru_maxrss <= memory_bytes:
        time.sleep(0.05)
    os._exit(OUT_OF_MEMORY_EXIT)


def _end_with_the_parent() -> None:
    """Wait for the end of the standard input: the parent closed it, or died."""
    os.read(0, 1)
    if hasattr(os, "killpg"):
        os.killpg(0, 9)
    os._exit(1)


def _close_the_door() -> None:
    """From now on Python opens nothing but its own code and data, and only to read.

    The work needs no more, so this catches a gap in the rules of a template
    language or a typesetter. It is no wall against code that runs in the child:
    Python code can get around it, and libraries written in C, such as the one
    that reads the fonts, are not asked.
    """
    if resource is not None:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    # The database of time zones counts as data of Python.
    code = {*sys.path, sys.prefix, sys.base_prefix, *zoneinfo.TZPATH}
    readable = tuple(os.path.realpath(path) + os.sep for path in code if Path(path).is_absolute())
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def is_code(path: Any) -> bool:
        return (os.path.realpath(os.fsdecode(path)) + os.sep).startswith(readable)

    def may_open(path: Any, _mode: Any, flags: int | None) -> bool:
        already_open = isinstance(path, int)
        return already_open or (not (flags or 0) & writing and is_code(path))

    def may_look_into(folder: Any) -> bool:  # as every import does
        return isinstance(folder, (str, bytes)) and is_code(folder)

    def may_signal(process: int, _signal: int) -> bool:
        return process in (0, os.getpid())  # itself: see _end_with_the_parent

    allowed: dict[str, Callable[..., bool]] = {
        "open": may_open,
        "os.listdir": may_look_into,
        "os.scandir": may_look_into,
        "os.kill": may_signal,
        "os.killpg": may_signal,
    }

    def check(event: str, args: tuple[Any, ...]) -> None:
        rule = allowed.get(event)
        if event.startswith(_FORBIDDEN) if rule is None else not rule(*args):
            raise PermissionError(f"{event} is out of reach here")

    sys.addaudithook(check)
