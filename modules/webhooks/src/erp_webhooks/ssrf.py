"""SSRF protection for outbound webhooks (issue #55, ``ARCHITECTURE.md`` §23).

A subscription URL is validated twice: syntactically at creation (and on
every update), and again at delivery time against the *resolved* IPs
(DNS rebinding). Only ``http``/``https`` URLs without credentials pass,
and loopback, link-local (including the cloud metadata addresses),
private, reserved and multicast ranges are refused. Delivery connects to
the validated IP while keeping the original ``Host`` header and TLS SNI,
never follows redirects, and has one deadline for the whole attempt.

A setting lists receivers in the operator's own network
(``JUSTERP_WEBHOOK_ALLOW_HOSTS``). An IP or CIDR opens those addresses. A
hostname opens the private and loopback addresses that this name resolves to,
for this name only. An address where a cloud hands out credentials is opened
only when it is listed by itself: no range and no hostname opens it. The URL
still needs ``http(s)`` with no credentials.

Some IPv6 addresses stand for an IPv4 address (IPv4-mapped and -translated,
6to4, Teredo, NAT64). Such an address is refused when the one inside is.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import http.client
import io
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_EVENT_TYPES",
    "MAX_RESPONSE_LOG_BYTES",
    "MAX_URL_LENGTH",
    "CheckedTarget",
    "SSRFError",
    "check_ip_allowed",
    "deliver_checked",
    "in_webhook_thread",
    "normalize_allowed_hosts",
    "resolve_and_check",
    "validate_target_url",
]

#: Refuse syntactically absurd URLs before anything else.
MAX_URL_LENGTH: Final[int] = 2048
#: Upper bound on subscribed event types per subscription.
MAX_EVENT_TYPES: Final[int] = 50
#: Everything one delivery may take: name lookup, connection, request, answer.
DEFAULT_TIMEOUT_SECONDS: Final[float] = 10.0
#: How long the job waits for its thread. That ends in time by itself, unless
#: it still looks up the name.
_THREAD_SECONDS: Final[float] = DEFAULT_TIMEOUT_SECONDS + 2.0
#: Bytes of response body kept in the delivery log; no more than that is read.
MAX_RESPONSE_LOG_BYTES: Final[int] = 4000

#: Where clouds hand out credentials, or what a server was set up with, to
#: whoever asks.
_METADATA: Final = tuple(
    ipaddress.ip_network(text)
    for text in (
        "169.254.169.254",  # most clouds: AWS, Google, Azure, Oracle, OpenStack, ...
        "169.254.169.252",  # Google Kubernetes Engine
        "169.254.170.2",  # AWS, a task's
        "169.254.170.23",  # AWS, a pod's
        "169.254.42.42",  # Scaleway
        "169.254.0.23",  # Tencent
        "100.100.100.200",  # Alibaba
        "100.96.0.96",  # Volcengine
        "100.80.80.80",  # UCloud
        "192.0.0.192",  # Oracle
        "168.63.129.16",  # Azure
        "fd00:ec2::/32",  # AWS, which has several services there
        "fd00:100::100:200",  # Alibaba
        "fd20:ce::254",  # Google
        "fd00:c1::a9fe:a9fe",  # Oracle
        "fd00:42::42",  # Scaleway
        "fd00:a9fe:a9fe::1",  # Linode
        "fe80::a9fe:a9fe",  # OpenStack
    )
)
#: IPv6 ranges whose last 32 bits are an IPv4 address: IPv4-translated, and the
#: well-known and the local-use prefix of NAT64.
_IPV4_AT_THE_END: Final = tuple(
    ipaddress.ip_network(text) for text in ("::ffff:0:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48")
)
#: A network's own prefix for NAT64, under which it chooses where the address sits.
_LOCAL_NAT64: Final = ipaddress.ip_network("64:ff9b:1::/48")
#: What :func:`check_ip_allowed` refuses but an allowed name may resolve to.
_OPENED_BY_NAME: Final = frozenset({"loopback", "private"})

#: Webhooks have threads of their own: a receiver, which a customer chooses,
#: must not take those of mail, prints and storage. Three deliveries run at
#: once. The others are spare, because a name lookup can outlast its delivery:
#: nobody can end it, and with a silent name server it takes half a minute.
_THREADS: Final = ThreadPoolExecutor(max_workers=8, thread_name_prefix="webhook")


type _Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class SSRFError(ValueError):
    """A target URL or resolved address is not safe to call."""


@dataclass(frozen=True, slots=True)
class CheckedTarget:
    """A syntactically valid subscription URL."""

    scheme: str
    host: str
    port: int
    path: str

    @property
    def base_url(self) -> str:
        """``scheme://host[:port]`` for logging (never includes secrets)."""
        default = 443 if self.scheme == "https" else 80
        authority = self.host if self.port == default else f"{self.host}:{self.port}"
        return f"{self.scheme}://{authority}"

    @property
    def host_header(self) -> str:
        """Value for the ``Host`` header (original host, not the pinned IP)."""
        default = 443 if self.scheme == "https" else 80
        return self.host if self.port == default else f"{self.host}:{self.port}"


def normalize_allowed_hosts(raw: str | None) -> frozenset[str]:
    """Parse the setting into entries that match a checked host or an address."""
    entries = (entry.strip().lower().rstrip(".") for entry in (raw or "").split(","))
    return frozenset(entry for entry in entries if entry)


def validate_target_url(
    url: str,
    *,
    allow_http: bool = False,
    allowed_hosts: frozenset[str] | None = None,
) -> CheckedTarget:
    """Validate a subscription URL without touching the network.

    Raises :exc:`SSRFError` for anything that must never be stored:
    non-``http(s)`` schemes (plain ``http`` only when ``allow_http``),
    credentials in the URL, unparsable hosts, blocked literal IPs, and
    local/dev names unless explicitly allowed. Plain hostnames pass here;
    :func:`resolve_and_check` re-validates the resolved IPs at delivery.
    """
    allowed = allowed_hosts if allowed_hosts is not None else frozenset()
    if not url or not url.strip():
        raise SSRFError("target_url must not be blank")
    if len(url) > MAX_URL_LENGTH:
        raise SSRFError(f"target_url exceeds {MAX_URL_LENGTH} characters")
    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise SSRFError(f"target_url is not a valid URL: {exc}") from exc
    if parts.scheme not in ("http", "https"):
        raise SSRFError("target_url scheme must be http or https")
    if parts.scheme == "http" and not allow_http:
        raise SSRFError("plain http targets require the development allowance")
    if parts.username or parts.password:
        raise SSRFError("target_url must not contain credentials")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise SSRFError("target_url must have a host")
    if len(host) > 253:
        raise SSRFError("target_url host is too long")
    port = parts.port  # raises ValueError on out-of-range ports
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if _is_ip_literal(host):
        reason = check_ip_allowed(host, allowed)
        if reason is not None:
            raise SSRFError(f"target_url resolves to a blocked address ({reason})")
    elif host not in allowed and (host == "localhost" or host.endswith(".localhost")):
        raise SSRFError("localhost targets require the development allowance")
    path = parts.path or "/"
    if parts.query:
        path += f"?{parts.query}"
    return CheckedTarget(scheme=parts.scheme, host=host, port=port, path=path)


def check_ip_allowed(ip_text: str, allowed: frozenset[str]) -> str | None:
    """Classify one IP; ``None`` means the address may be called.

    ``allowed`` entries bypass the block as exact IPs or CIDRs, except for
    metadata addresses, which only an entry of that one address opens. Every
    other non-globally-routable address is refused with a short reason.
    IPv4-mapped IPv6 addresses unwrap to their inner IPv4 first.
    """
    try:
        address: _Address = ipaddress.ip_address(ip_text)
    except ValueError:
        return "unparsable"
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    listed = [network for network in _networks(allowed) if address in network]
    if any(network.num_addresses == 1 for network in listed):
        return None
    every = (*_addresses_inside(address), address)
    if any(each in network for each in every for network in _METADATA):
        return "metadata"
    if listed:
        return None
    # An allowed name may open some reasons: one it may not open counts first.
    reasons = [reason for each in every if (reason := _refusal(each)) is not None]
    return min(reasons, key=lambda reason: reason in _OPENED_BY_NAME, default=None)


def _networks(allowed: frozenset[str]) -> Iterator[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The allowed entries that are addresses or ranges (the others are names)."""
    for entry in allowed:
        with contextlib.suppress(ValueError):
            yield ipaddress.ip_network(entry, strict=False)


def _addresses_inside(address: _Address) -> tuple[ipaddress.IPv4Address, ...]:
    """The IPv4 addresses that an IPv6 address leads to."""
    if isinstance(address, ipaddress.IPv4Address):
        return ()
    if address.sixtofour is not None:
        return (address.sixtofour,)
    if address.teredo is not None:  # (server, client): packets go to both
        return address.teredo
    if not any(address in network for network in _IPV4_AT_THE_END):
        return ()
    number = int(address)
    at_the_end = ipaddress.IPv4Address(number & 0xFFFFFFFF)
    if address not in _LOCAL_NAT64:
        return (at_the_end,)
    # The other layouts of RFC 6052, for a /48, /56 and /64 prefix. Which one
    # the network uses is unknown, so each is read.
    others = (
        (number >> 64 & 0xFFFF) << 16 | (number >> 40 & 0xFFFF),
        (number >> 64 & 0xFF) << 24 | (number >> 32 & 0xFFFFFF),
        number >> 24 & 0xFFFFFFFF,
    )
    return (at_the_end, *(ipaddress.IPv4Address(other) for other in others))


def _refusal(address: _Address) -> str | None:
    """Why this address is not for everybody; ``None`` for a public one."""
    if address.is_unspecified:
        return "unspecified"
    if address.is_loopback:
        return "loopback"
    if address.is_link_local:
        return "link-local"
    if address.is_multicast:
        return "multicast"
    if address.is_reserved or _is_documentation_or_special(address):
        return "reserved"
    # ``fec0::/10``, the old range for internal addresses, counts as public to Python.
    if address.is_private or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local):
        return "private"
    if address.is_global:
        return None
    return "reserved"


def _sockaddr_host(raw: object) -> str:
    """Normalize a ``getaddrinfo`` sockaddr host to text."""
    if isinstance(raw, bytes):
        return raw.decode("ascii", errors="strict")
    return str(raw)


def resolve_and_check(
    host: str,
    port: int,
    allowed: frozenset[str],
) -> list[str]:
    """Resolve ``host`` and validate every returned IP (DNS rebinding).

    Fail-closed: resolution failure, an empty answer, or *any* blocked
    address refuses the delivery, even when sibling answers look safe.
    A name in ``allowed`` may resolve to private and loopback addresses.
    Returns the validated IP strings in resolver order.
    """
    if _is_ip_literal(host):
        reason = check_ip_allowed(host, allowed)
        if reason is not None:
            raise SSRFError(f"target resolves to a blocked address ({reason})")
        return [host]
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"target host does not resolve: {exc}") from exc
    ips = sorted({_sockaddr_host(info[4][0]) for info in infos})
    if not ips:
        raise SSRFError("target host does not resolve")
    opened = _OPENED_BY_NAME if host in allowed else frozenset()
    for ip in ips:
        reason = check_ip_allowed(ip, allowed)
        if reason is not None and reason not in opened:
            raise SSRFError(f"target resolves to a blocked address ({reason})")
    return ips


async def in_webhook_thread[T](send: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run ``send``, which blocks, in a thread of the webhooks' own."""
    sending = asyncio.get_running_loop().run_in_executor(
        _THREADS, functools.partial(send, *args, **kwargs)
    )
    async with asyncio.timeout(_THREAD_SECONDS) as limit:
        try:
            return await sending
        except asyncio.CancelledError:
            if limit.expired():
                raise TimeoutError("the receiver's name was not found in time") from None
            raise


def deliver_checked(
    target: CheckedTarget,
    body: bytes,
    headers: dict[str, str],
    *,
    allowed_hosts: frozenset[str] | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[int, bytes]:
    """POST ``body`` to ``target``, connecting to the validated IP.

    Resolves the host, validates every answer, then opens the socket to
    the first validated IP while sending the original ``Host`` header
    (and TLS SNI for ``https``). Never follows redirects; returns the
    status and the start of the answer for the log.

    ``timeout_seconds`` is for all of it together, however slowly the receiver
    sends its bytes: then the thread is free again.
    """
    allowed = allowed_hosts if allowed_hosts is not None else frozenset()
    deadline = _Deadline(timeout_seconds)
    ips = resolve_and_check(target.host, target.port, allowed)
    request_headers = dict(headers)
    request_headers.setdefault("Host", target.host_header)
    request_headers.setdefault("Content-Type", "application/json")
    request_headers.setdefault("Content-Length", str(len(body)))
    request_headers.setdefault("Connection", "close")
    connection = _PinnedConnection(target, ips[0], deadline)
    try:
        connection.request("POST", target.path, body=body, headers=request_headers)
        with connection.getresponse() as response:
            return response.status, response.read(MAX_RESPONSE_LOG_BYTES)
    except TimeoutError as exc:
        raise TimeoutError(
            f"the receiver did not finish its answer within {timeout_seconds:g}s"
        ) from exc
    finally:
        connection.close()


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_documentation_or_special(address: _Address) -> bool:
    """Ranges ``ipaddress`` flags miss on some versions (CGNAT, TEST-NET…)."""
    try:
        blocked = (
            ipaddress.ip_network("100.64.0.0/10"),
            ipaddress.ip_network("192.0.0.0/24"),
            ipaddress.ip_network("192.0.2.0/24"),
            ipaddress.ip_network("198.51.100.0/24"),
            ipaddress.ip_network("203.0.113.0/24"),
            ipaddress.ip_network("192.88.99.0/24"),
            ipaddress.ip_network("192.18.0.0/15"),
            ipaddress.ip_network("198.18.0.0/15"),
        )
    except ValueError:  # pragma: no cover - constants are valid
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return any(address in net for net in blocked)
    return address in ipaddress.ip_network("2001:db8::/32")


class _Deadline:
    """The time by which a request has to be over."""

    def __init__(self, seconds: float) -> None:
        self._ends_at = time.monotonic() + seconds

    def left(self) -> float:
        """The seconds that are left; :exc:`TimeoutError` when there are none."""
        left = self._ends_at - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left


class _TimedSocket:
    """What ``http.client`` uses of a socket, with one deadline for all of it.

    The timeout of a socket alone starts again with each byte that comes.
    """

    def __init__(self, sock: socket.socket, deadline: _Deadline) -> None:
        self._sock = sock
        self._deadline = deadline

    def sendall(self, data: bytes) -> None:
        rest = memoryview(data)
        while rest:
            self._sock.settimeout(self._deadline.left())
            rest = rest[self._sock.send(rest) :]

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(_TimedReader(self._sock, self._deadline))

    def close(self) -> None:
        self._sock.close()


class _TimedReader(io.RawIOBase):
    """The receiving side of a :class:`_TimedSocket`."""

    def __init__(self, sock: socket.socket, deadline: _Deadline) -> None:
        self._sock = sock
        self._raw = sock.makefile("rb", buffering=0)  # keeps the socket open until it is closed
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        self._sock.settimeout(self._deadline.left())
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


class _PinnedConnection(http.client.HTTPConnection):
    """An ``HTTP(S)`` connection pinned to a validated IP.

    Behaves like :class:`http.client.HTTPSConnection` for ``https``
    targets (default TLS context, SNI + certificate verification against
    the original host) and like plain ``HTTPConnection`` for ``http``
    (development only). The socket always goes to the IP address
    :func:`resolve_and_check` validated, never to a fresh DNS lookup.
    """

    def __init__(self, target: CheckedTarget, pinned_ip: str, deadline: _Deadline) -> None:
        super().__init__(pinned_ip, target.port)
        self._target = target
        self._deadline = deadline

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self._deadline.left())
        if self._target.scheme == "https":
            sock.settimeout(self._deadline.left())  # for the whole handshake
            try:
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=self._target.host
                )
            except BaseException:
                sock.close()
                raise
        self.sock = _TimedSocket(sock, self._deadline)
