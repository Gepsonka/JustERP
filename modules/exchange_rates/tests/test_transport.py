"""The way out: fixed hosts, HTTPS, no redirects, limits, nothing about us."""

from __future__ import annotations

import http.client
import io
import ssl
from collections.abc import Callable
from typing import Any

import pytest
from erp_exchange_rates import transport
from erp_exchange_rates.providers import PROVIDERS
from erp_exchange_rates.providers.base import ProviderError, Request

HOST = "www.ecb.europa.eu"
HOSTS = frozenset({HOST})


class _Socket:
    """Plays one recorded HTTP answer and keeps what was sent."""

    def __init__(self, answer: bytes) -> None:
        self.answer = answer
        self.sent = b""

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def makefile(self, *_args: Any, **_kwargs: Any) -> io.BufferedReader:
        return io.BufferedReader(io.BytesIO(self.answer))

    def close(self) -> None: ...


def _bank(answer: bytes) -> tuple[_Socket, Callable[[str], http.client.HTTPConnection]]:
    socket = _Socket(answer)

    def connect(host: str) -> http.client.HTTPConnection:
        connection = http.client.HTTPConnection(host)
        connection.sock = socket
        return connection

    return socket, connect


def _answer(body: bytes, *, status: str = "200 OK", extra: str = "") -> bytes:
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{extra}\r\n"
    return head.encode() + body


def _send(answer: bytes, url: str = f"https://{HOST}/rates.xml?x=1") -> tuple[bytes, bytes]:
    socket, connect = _bank(answer)
    body = transport.sender(HOSTS, open_connection=connect)(Request(url))
    return body, socket.sent


def test_the_request_says_nothing_about_the_installation() -> None:
    body, sent = _send(_answer(b"<x/>"))
    assert body == b"<x/>"
    assert sent.decode().split("\r\n") == [
        "GET /rates.xml?x=1 HTTP/1.1",
        f"Host: {HOST}",
        "User-Agent: exchange-rate-client/1.0",
        "Accept-Encoding: identity",
        "Connection: close",
        "",
        "",
    ]


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}/rates.xml",
        "https://example.com/rates.xml",
        f"https://{HOST}.example.com/",
        f"https://{HOST}:8443/",
        f"https://user@{HOST}/",
        "file:///etc/passwd",
    ],
)
def test_other_addresses_are_refused_before_connecting(url: str) -> None:
    def connect(_host: str) -> http.client.HTTPConnection:
        raise AssertionError("must not connect")

    with pytest.raises(ProviderError, match="refusing to call"):
        transport.sender(HOSTS, open_connection=connect)(Request(url))


@pytest.mark.parametrize("status", ["302 Found", "404 Not Found", "503 Service Unavailable"])
def test_a_redirect_or_an_error_page_is_a_refusal(status: str) -> None:
    answer = _answer(b"", status=status, extra="Location: https://example.com/\r\n")
    with pytest.raises(ProviderError, match=status[:3]) as refused:
        _send(answer)
    assert refused.value.problem == "Bank refused"


def test_a_huge_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "MAX_ANSWER_BYTES", 10)
    assert _send(_answer(b"x" * 10))[0] == b"x" * 10
    with pytest.raises(ProviderError, match="too large"):
        _send(_answer(b"x" * 11))


def test_a_cut_off_answer_is_no_answer() -> None:
    with pytest.raises(ProviderError) as refused:
        _send(_answer(b"<rates/>")[:-3])
    assert refused.value.problem == "Bank unreachable"


def test_a_trickling_answer_runs_into_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0.0, transport.DEADLINE_SECONDS + 1])
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    with pytest.raises(ProviderError, match="20 seconds") as refused:
        _send(_answer(b"<x/>"))
    assert refused.value.problem == "Bank unreachable"


def test_a_bank_that_is_down_is_unreachable() -> None:
    def connect(host: str) -> http.client.HTTPConnection:
        class Down(http.client.HTTPConnection):
            def connect(self) -> None:
                raise ConnectionRefusedError("refused")

        return Down(host)

    with pytest.raises(ProviderError) as refused:
        transport.sender(HOSTS, open_connection=connect)(Request(f"https://{HOST}/"))
    assert refused.value.problem == "Bank unreachable"


def test_real_connections_check_certificates_and_time_out() -> None:
    connection = transport._open_connection(HOST)
    assert isinstance(connection, http.client.HTTPSConnection)
    context: ssl.SSLContext = connection._context  # type: ignore[attr-defined]
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert connection.timeout == transport.STEP_SECONDS


def test_providers_call_the_banks_only() -> None:
    assert {code: provider.hosts for code, provider in PROVIDERS.items()} == {
        "ECB": {"www.ecb.europa.eu"},
        "MNB": {"www.mnb.hu"},
    }
