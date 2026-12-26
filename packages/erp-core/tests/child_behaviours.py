"""A child for the tests of ``erp_core.child_process``: it does what ``sys.argv[2]`` names."""

from __future__ import annotations

import ctypes
import importlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from erp_core.child_side import Work, serve


def _refused(attempt: Callable[[], object]) -> bool:
    try:
        attempt()
    except PermissionError:
        return True
    return False


def _reach_out(_request: bytes) -> bytes:
    """Which ways out of the process are closed."""
    here = Path(__file__)
    tried: dict[str, Callable[[], object]] = {
        "read a file": Path("/etc/hosts").read_bytes,
        "write its own code": lambda: here.open("a"),
        "open a file for the system": lambda: os.open("/etc/hosts", os.O_RDONLY),
        "delete": (here.parent / "nothing").unlink,
        "connect": lambda: socket.create_connection(("127.0.0.1", 9)),
        "look up a name": lambda: socket.getaddrinfo("localhost", 80),
        "start a program": lambda: subprocess.run(["true"], check=True),
        "start a shell": lambda: os.system("true"),  # noqa: S605
        "fork": os.fork,
        "read a database": lambda: sqlite3.connect(":memory:"),
        "call the system itself": lambda: ctypes.CDLL(None),
        "list a folder": lambda: list(Path("/etc").iterdir()),
        "walk a folder": lambda: next(os.scandir("/etc")),
        "list where it is": os.listdir,
        "change a mode": lambda: here.chmod(0o644),
        "signal its parent": lambda: os.kill(os.getppid(), 0),
    }
    return json.dumps({name: _refused(attempt) for name, attempt in tried.items()}).encode()


def _hoard(_request: bytes) -> bytes:
    """Take one GiB, no more: without a limit the machine itself would run out."""
    kept = [bytearray(16 * 1024 * 1024) for _ in range(64)]
    time.sleep(1)  # macOS looks at the size now and then
    return f"{len(kept)} pieces".encode()


def _loop(_request: bytes) -> bytes:
    while True:
        pass


def _sleep(_request: bytes) -> bytes:
    """Too slow without using a processor, so only a clock can tell."""
    while True:
        time.sleep(60)


def _fail(request: bytes) -> bytes:
    raise ValueError(request)


def _forge(_request: bytes) -> bytes:
    """Fail with a name that would write lines of its own into a log."""
    raise type("Gone\n2026-01-01 ERROR \x1b[31mforged\u2028" * 1000, (Exception,), {})


def _crash(request: bytes) -> bytes:
    os.write(2, request)
    os.kill(os.getpid(), signal.SIGABRT)
    raise AssertionError


def _own_code(_request: bytes) -> bytes:
    """Python loads parts of itself, and of what is installed, while it works."""
    import wave

    import jinja2.meta

    return f"{wave.__name__} {jinja2.meta.__name__}".encode()


def _wait_for(request: bytes) -> bytes:
    """Work until the file exists; asking for that is allowed, opening it is not."""
    while not Path(request.decode()).exists():
        pass
    return b"done"


def _noisy(request: bytes) -> bytes:
    print("a library says hello")  # noqa: T201
    os.write(1, b"and another one")
    return request


_WORK: dict[str, Work] = {
    "echo": lambda request: request,
    "environment": lambda _request: json.dumps(dict(os.environ)).encode(),
    "reach out": _reach_out,
    "hoard": _hoard,
    "loop": _loop,
    "sleep": _sleep,
    "fail": _fail,
    "forge": _forge,
    "crash": _crash,
    "own code": _own_code,
    "wait for": _wait_for,
    "noisy": _noisy,
}


def _load() -> Work:
    if sys.argv[2] == "imports":
        found: bytes = importlib.import_module("only_the_parent_knows").ANSWER
        return lambda _request: found
    if len(sys.argv) > 3:
        # Before the door closes: a helper of its own, and who they are.
        leaves = len(sys.argv) > 4  # nobody kills it then
        helper = subprocess.Popen(["sleep", "45" if leaves else "600"], start_new_session=leaves)
        Path(sys.argv[3]).write_text(f"{os.getpid()} {helper.pid}\n")
    return _WORK[sys.argv[2]]


if __name__ == "__main__":
    serve(_load)
