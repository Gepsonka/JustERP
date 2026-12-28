"""A receiver that never finishes keeps nobody waiting for long (issue #487)."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from erp_webhooks import ssrf
from erp_webhooks.ssrf import CheckedTarget, deliver_checked, in_webhook_thread

LOCAL = frozenset({"127.0.0.1"})
HEAD = b"HTTP/1.1 200 OK\r\nContent-Length: 3000\r\n\r\n"
SECONDS = 0.6
#: Only a hang takes this long.
PATIENCE = 30


@contextlib.contextmanager
def _receiver(start: bytes, drop: bytes = b"") -> Iterator[int]:
    """A server that answers ``start``, and then a ``drop`` now and again.

    It ends long after the deadline, so a request without one fails and does not hang.
    """
    over = threading.Event()

    def answer(connection: socket.socket) -> None:
        with connection, contextlib.suppress(OSError):
            connection.recv(65_536)
            connection.sendall(start)
            for _ in range(60):
                if over.wait(SECONDS / 6):
                    break
                connection.sendall(drop)

    def accept() -> None:
        while not over.is_set():
            with contextlib.suppress(OSError):
                threading.Thread(target=answer, args=(server.accept()[0],), daemon=True).start()

    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.1)
        accepting = threading.Thread(target=accept, daemon=True)
        accepting.start()
        try:
            yield server.getsockname()[1]
        finally:
            over.set()
            accepting.join()


def _send(port: int, *, scheme: str = "http", body: bytes = b"{}") -> tuple[int, bytes]:
    target = CheckedTarget(scheme=scheme, host="127.0.0.1", port=port, path="/")
    return deliver_checked(target, body, {}, allowed_hosts=LOCAL, timeout_seconds=SECONDS)


@pytest.mark.parametrize(
    ("start", "drop"),
    [
        (b"", b""),
        (b"HTTP/1.1 200 OK\r\nX-Slow: ", b"x"),
        (b"HTTP/1.1 200 OK\r\n", b"X: 1\r\n"),
        (b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
        (HEAD, b"x"),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", b"1\r\nx\r\n"),
    ],
    ids=["silence", "one header", "many headers", "continue", "body", "chunks"],
)
def test_the_deadline_is_for_the_whole_answer(start: bytes, drop: bytes) -> None:
    """Each byte used to start the time again, so the thread was gone for hours."""
    with _receiver(start, drop) as port:
        began = time.monotonic()
        with pytest.raises(TimeoutError, match=r"did not finish its answer within 0\.6s"):
            _send(port)
        assert SECONDS * 0.9 < time.monotonic() - began < SECONDS * 4


def test_the_deadline_is_for_the_tls_handshake_too() -> None:
    hello = b"\x16\x03\x03\x40\x00"
    with _receiver(hello, b"x") as port, pytest.raises(TimeoutError, match="did not finish"):
        _send(port, scheme="https")


def test_the_deadline_is_for_the_request_too() -> None:
    """A receiver that reads nothing keeps a large body waiting."""
    with _receiver(b"") as port, pytest.raises(TimeoutError, match="did not finish"):
        _send(port, body=b"x" * 20_000_000)


def test_the_time_of_the_name_lookup_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow_lookup(*_args: Any) -> list[str]:
        time.sleep(SECONDS)
        return ["127.0.0.1"]

    monkeypatch.setattr(ssrf, "resolve_and_check", slow_lookup)
    with _receiver(HEAD + b"x" * 3000) as port, pytest.raises(TimeoutError):
        _send(port)


def test_no_more_of_the_answer_is_read_than_the_log_keeps() -> None:
    with _receiver(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 5000, b"x") as port:
        assert _send(port) == (200, b"x" * ssrf.MAX_RESPONSE_LOG_BYTES)


async def test_stuck_lookups_end_their_jobs_and_leave_the_other_threads_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody can end a name lookup, so it may only take a thread of the webhooks."""
    monkeypatch.setattr(ssrf, "_THREAD_SECONDS", 0.3)
    found = threading.Event()
    try:
        began = time.monotonic()
        ends = await asyncio.gather(
            *(in_webhook_thread(found.wait, PATIENCE) for _ in range(64)), return_exceptions=True
        )
        assert time.monotonic() - began < PATIENCE / 2
        assert {str(end) for end in ends} == {"the receiver's name was not found in time"}
        async with asyncio.timeout(PATIENCE / 2):
            assert (await asyncio.to_thread(threading.current_thread)).name.startswith("asyncio")
    finally:
        found.set()
    async with asyncio.timeout(PATIENCE):
        monkeypatch.setattr(ssrf, "_THREAD_SECONDS", PATIENCE)
        thread = await in_webhook_thread(threading.current_thread)
    assert thread.name.startswith("webhook")


async def test_a_job_that_is_cancelled_is_no_timeout() -> None:
    found = threading.Event()
    waiting = asyncio.create_task(in_webhook_thread(found.wait, 60))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    found.set()
