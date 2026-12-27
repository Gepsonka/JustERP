"""How the MCP server talks to JustERP over HTTP: one kind of client, and short waits."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Final
from urllib.parse import urlsplit

import httpx

CONNECT_TIMEOUT_SECONDS: Final = 5.0

#: Seconds before the second and the third try. An agent waits for the answer,
#: so this bridges a restart and no more.
RETRY_WAITS: Final = (0.5, 1.5)


def is_loopback(url: str) -> bool:
    """Whether ``url`` stays on this machine."""
    host = urlsplit(url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def open_client(
    base_url: str, timeout_seconds: float, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    """A client that sends credentials to ``base_url`` and nowhere else."""
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(
            timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        ),
        # A redirect could lead to another host: never follow one.
        follow_redirects=False,
        # Proxy variables must not send a token for this machine elsewhere.
        trust_env=not is_loopback(base_url),
    )
