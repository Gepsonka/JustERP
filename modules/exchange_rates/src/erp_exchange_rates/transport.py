"""The only way out: HTTPS to the hosts a provider names, and nothing else.

No redirects are followed, certificates are checked, the whole exchange has
a deadline and the answer a size limit. The request says nothing about the
installation, the tenant or the user.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Final
from urllib.parse import urlsplit

from erp_exchange_rates.providers.base import (
    BANK_REFUSED,
    BANK_UNREACHABLE,
    UNEXPECTED_ANSWER,
    ProviderError,
    Request,
    Send,
)

__all__ = ["DEADLINE_SECONDS", "MAX_ANSWER_BYTES", "USER_AGENT", "sender"]

USER_AGENT: Final = "exchange-rate-client/1.0"

#: Waiting for one network step (connect, one read).
STEP_SECONDS: Final = 8.0
#: The whole answer, so a trickling one cannot hold a worker thread.
DEADLINE_SECONDS: Final = 20.0
#: Today's largest answer (the ECB's 90 days) is about 70 KB.
MAX_ANSWER_BYTES: Final = 1024 * 1024

type OpenConnection = Callable[[str], http.client.HTTPConnection]


def _open_connection(host: str) -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(
        host, timeout=STEP_SECONDS, context=ssl.create_default_context()
    )


def sender(hosts: frozenset[str], *, open_connection: OpenConnection = _open_connection) -> Send:
    """A ``send`` that reaches ``hosts`` only (blocking: run it in a thread)."""

    def send(request: Request) -> bytes:
        parts = urlsplit(request.url)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.netloc not in hosts:
            raise ProviderError(BANK_REFUSED, f"refusing to call {parts.scheme}://{parts.netloc}")
        target = f"{parts.path or '/'}{'?' + parts.query if parts.query else ''}"
        connection = open_connection(host)
        try:
            with _deadline(connection):
                return _exchange(connection, request, target, host)
        except (OSError, http.client.HTTPException) as exc:
            raise ProviderError(BANK_UNREACHABLE, f"{host}: {type(exc).__name__}: {exc}") from exc
        finally:
            connection.close()

    return send


@contextmanager
def _deadline(connection: http.client.HTTPConnection) -> Iterator[None]:
    """End the exchange after :data:`DEADLINE_SECONDS`, wherever it hangs.

    The socket's own timeout covers one step only, and a server can make many
    small ones: header by header, byte by byte. Shutting the socket down wakes
    the reader up at once. Connecting is left out: the steps before there is a
    socket (address by address, the TLS handshake) have their own limits.
    """
    connection.connect()
    # Kept here: the connection lets go of it once the headers are read, while
    # the body still comes through it.
    sock = connection.sock
    expired = threading.Event()

    def cut_off() -> None:
        expired.set()
        with suppress(OSError):  # closed in the same moment
            # Past the TLS layer, which must not be used from two threads.
            socket.socket.shutdown(sock, socket.SHUT_RDWR)

    timer = threading.Timer(DEADLINE_SECONDS, cut_off)
    timer.daemon = True
    timer.start()
    try:
        yield
    except (OSError, http.client.HTTPException) as exc:
        if expired.is_set():
            raise TimeoutError(f"no complete answer within {DEADLINE_SECONDS:g} seconds") from exc
        raise
    finally:
        timer.cancel()
    if expired.is_set():
        # Cut off without an error: what was read may be half an answer.
        raise TimeoutError(f"no complete answer within {DEADLINE_SECONDS:g} seconds")


def _exchange(
    connection: http.client.HTTPConnection, request: Request, target: str, host: str
) -> bytes:
    headers = {
        **request.headers,
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    method = "GET" if request.body is None else "POST"
    connection.request(method, target, body=request.body, headers=headers)
    answer = connection.getresponse()
    if answer.status != http.client.OK:
        raise ProviderError(BANK_REFUSED, f"{host} answered with status {answer.status}")
    # One byte more than allowed tells a full answer from one that is too large.
    body = answer.read(MAX_ANSWER_BYTES + 1)
    if len(body) > MAX_ANSWER_BYTES:
        raise ProviderError(UNEXPECTED_ANSWER, f"the answer of {host} is too large")
    if answer.length:
        raise http.client.IncompleteRead(body, answer.length)
    return body
