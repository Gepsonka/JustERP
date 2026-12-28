"""An allowed host name works at delivery, and opens nothing else (issue #608).

The name was checked when a webhook was created, but its address was not opened
at delivery, so every delivery to it was refused as "blocked address (private)".
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable
from typing import Any

import pytest
from erp_webhooks.ssrf import (
    CheckedTarget,
    SSRFError,
    check_ip_allowed,
    deliver_checked,
    normalize_allowed_hosts,
    resolve_and_check,
    validate_target_url,
)

ALLOWED = normalize_allowed_hosts("Receiver.Internal., 10.9.0.0/16")

type Names = Callable[..., list[str]]


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> Names:
    """Set what every name resolves to; returns the names that were looked up."""

    def answer(*addresses: str) -> list[str]:
        asked: list[str] = []

        def lookup(host: str, port: int, *_: Any, **__: Any) -> list[Any]:
            asked.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in addresses]

        monkeypatch.setattr(socket, "getaddrinfo", lookup)
        return asked

    return answer


@pytest.mark.parametrize("ip", ["172.29.5.4", "192.168.1.9", "127.0.0.1", "::1", "fd12::7"])
def test_an_allowed_name_may_have_a_private_address(names: Names, ip: str) -> None:
    names(ip)
    host = validate_target_url("https://RECEIVER.internal./hook", allowed_hosts=ALLOWED).host
    assert resolve_and_check(host, 443, ALLOWED) == [ip]


@pytest.mark.parametrize(
    "host",
    ["other.internal", "x.receiver.internal", "receiver.internal.evil.example", "172.29.5.4"],
)
def test_the_address_stays_closed_for_every_other_target(names: Names, host: str) -> None:
    names("172.29.5.4")
    with pytest.raises(SSRFError, match="private"):
        resolve_and_check(host, 443, ALLOWED)


@pytest.mark.parametrize(
    "ip",
    [
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "fe80::a9fe:a9fe",
        "fd00:ec2::254",
        "fd00:ec2::23",
        "fd20:ce::254",
        "100.100.100.200",
        "192.0.0.192",
        "168.63.129.16",
        "0.0.0.0",
        "224.0.0.1",
    ],
)
def test_an_allowed_name_never_leads_to_the_credentials_of_a_cloud(names: Names, ip: str) -> None:
    names("172.29.5.4", ip)
    with pytest.raises(SSRFError, match="blocked address"):
        resolve_and_check("receiver.internal", 443, ALLOWED)


@pytest.mark.parametrize(
    "ip", ["100.64.0.5", "::ffff:100.64.0.5", "192.0.2.1", "198.18.0.1", "240.0.0.1", "2001:db8::1"]
)
def test_an_allowed_name_opens_no_reserved_address(names: Names, ip: str) -> None:
    names("172.29.5.4", ip)
    with pytest.raises(SSRFError, match="reserved"):
        resolve_and_check("receiver.internal", 443, ALLOWED)


def test_an_address_where_a_cloud_hands_out_credentials_is_refused_to_all() -> None:
    """Azure's looks like any public address."""
    assert check_ip_allowed("168.63.129.16", frozenset()) == "metadata"


def test_the_name_is_looked_up_once_and_that_address_is_called(names: Names) -> None:
    """A second lookup could give another address than the one that was checked."""
    asked = names("127.0.0.1")
    seen: list[bytes] = []

    def answer() -> None:
        connection = server.accept()[0]
        with connection:
            seen.append(connection.recv(65_536))
            connection.sendall(
                b"HTTP/1.1 302 Found\r\nContent-Length: 0\r\n"
                b"Location: http://169.254.169.254/\r\n\r\n"
            )

    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)
        answering = threading.Thread(target=answer, daemon=True)
        answering.start()
        port = server.getsockname()[1]
        target = CheckedTarget(scheme="http", host="receiver.internal", port=port, path="/hook")
        status, _ = deliver_checked(target, b"{}", {}, allowed_hosts=ALLOWED)
        answering.join()
    assert status == 302  # told, not followed
    assert f"Host: receiver.internal:{port}\r\n".encode() in seen[0]
    assert [host for host in asked if host != "127.0.0.1"] == ["receiver.internal"]
