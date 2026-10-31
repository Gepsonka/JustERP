"""Unit tests for outbound webhook crypto, SSRF, catalog and schedule.

No database: signing vectors, replay window, backoff math, SSRF
classification (with a stubbed resolver for the rebinding case) and the
catch-all handler registration. The signed end-to-end (worker against a
local HTTP server) lives in ``apps/worker/tests/test_webhooks_delivery.py``.
"""

from __future__ import annotations

import hashlib
import hmac
import socket
from uuid import uuid4

import pytest
from erp_core.events import EventHandlerRegistry
from erp_core.webhooks import catalog, signing
from erp_core.webhooks.catalog import validate_event_types
from erp_core.webhooks.delivery import (
    MAX_ATTEMPTS,
    RETRY_DELAY_CEILINGS_SECONDS,
    delivery_backoff,
    delivery_body,
    should_retry_status,
)
from erp_core.webhooks.signing import (
    REPLAY_TOLERANCE_SECONDS,
    parse_signature_header,
    sign_delivery,
    verify_delivery,
)
from erp_core.webhooks.ssrf import (
    SSRFError,
    check_ip_allowed,
    normalize_allowed_hosts,
    resolve_and_check,
    validate_target_url,
)


def test_sign_delivery_golden_vector() -> None:
    """HMAC-SHA256 over ``<t>.<body>`` in the pinned ``t=,v1=`` shape."""
    secret, body, timestamp = b"topsecret", b'{"a":1}', 1700000000
    expected = hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    assert sign_delivery(secret, body, timestamp) == f"t={timestamp},v1={expected}"


def test_verify_delivery_round_trip() -> None:
    secret, body, now = b"s3cr3t", b"payload", 1700000000
    assert verify_delivery(secret, body, sign_delivery(secret, body, now), now=now) is None


def test_verify_delivery_rejects_replays() -> None:
    """Anything outside the 5-minute window fails, both directions."""
    secret, body, now = b"s3cr3t", b"payload", 1700000000
    assert REPLAY_TOLERANCE_SECONDS == 300
    stale = sign_delivery(secret, body, now - 301)
    assert verify_delivery(secret, body, stale, now=now) == "stale"
    future = sign_delivery(secret, body, now + 301)
    assert verify_delivery(secret, body, future, now=now) == "future"
    assert verify_delivery(secret, body, sign_delivery(secret, body, now - 300), now=now) is None


def test_verify_delivery_rejects_tampering() -> None:
    secret, body, now = b"s3cr3t", b"payload", 1700000000
    header = sign_delivery(secret, body, now)
    assert verify_delivery(b"wrong", body, header, now=now) == "mismatch"
    assert verify_delivery(secret, b"changed", header, now=now) == "mismatch"
    assert verify_delivery(secret, body, "", now=now) == "missing"
    assert verify_delivery(secret, body, "garbage", now=now) == "malformed"
    # Timestamp outside the signed digest would widen the replay window.
    forged = header.replace(f"t={now}", f"t={now - 10}")
    assert verify_delivery(secret, body, forged, now=now) == "mismatch"


def test_parse_signature_header_rejects_shapes() -> None:
    with pytest.raises(ValueError):
        parse_signature_header("t=abc,v1=deadbeef")
    with pytest.raises(ValueError):
        parse_signature_header("t=1,v2=deadbeef")
    with pytest.raises(ValueError):
        parse_signature_header("t=1")


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.9.9",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # CGNAT
        "0.0.0.0",
        "224.0.0.1",
        "192.0.2.1",  # TEST-NET-1
        "203.0.113.7",  # TEST-NET-3
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
    ],
)
def test_blocked_ip_classes(ip: str) -> None:
    assert check_ip_allowed(ip, frozenset()) is not None


def test_public_ips_allowed() -> None:
    assert check_ip_allowed("93.184.216.34", frozenset()) is None
    assert check_ip_allowed("2606:2800:220:1:248:1893:25c8:1946", frozenset()) is None


def test_allow_list_covers_exact_and_cidr() -> None:
    allowed = normalize_allowed_hosts("localhost, 10.0.0.0/8, 127.0.0.1")
    assert check_ip_allowed("127.0.0.1", allowed) is None
    assert check_ip_allowed("10.9.9.9", allowed) is None
    assert check_ip_allowed("192.168.1.1", allowed) is not None


def test_validate_target_url_rules() -> None:
    with pytest.raises(ValueError):
        validate_target_url("ftp://example.com/hook")
    with pytest.raises(ValueError):
        validate_target_url("http://example.com/hook")
    with pytest.raises(ValueError):
        validate_target_url("https://user:pass@example.com/hook")
    with pytest.raises(ValueError):
        validate_target_url("https://127.0.0.1/hook")
    with pytest.raises(ValueError):
        validate_target_url("https://localhost:8443/hook")
    ok = validate_target_url("https://example.com:8443/hook?x=1")
    assert (ok.scheme, ok.host, ok.port, ok.path) == (
        "https",
        "example.com",
        8443,
        "/hook?x=1",
    )
    dev = validate_target_url(
        "http://localhost:8000/hook",
        allow_http=True,
        allowed_hosts=frozenset({"localhost"}),
    )
    assert dev.port == 8000


def test_resolve_and_check_rejects_rebinding(monkeypatch: pytest.MonkeyPatch) -> None:
    """One bad answer poisons the whole resolution (DNS rebinding)."""
    real = socket.getaddrinfo

    from typing import Any

    def fake(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "evil.example":
            port_int = int(str(port))
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port_int)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port_int)),
            ]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(SSRFError):
        resolve_and_check("evil.example", 443, frozenset())


def test_validate_event_types() -> None:
    assert validate_event_types(["crm.Customer.created", "*"]) == ["crm.Customer.created", "*"]
    with pytest.raises(ValueError):
        validate_event_types([])
    with pytest.raises(ValueError):
        validate_event_types(["not-an-event"])
    with pytest.raises(ValueError):
        validate_event_types(["crm.Customer.created", "crm.Customer.created"])
    with pytest.raises(ValueError):
        validate_event_types(["x"] * 51)


def test_standard_event_types_catalog() -> None:
    types = catalog.standard_event_types(["crm.Customer", "core.Company"])
    assert "crm.Customer.created" in types
    assert "core.Company.deleted" in types
    assert types == sorted(types)


def test_delivery_backoff_schedule() -> None:
    """Ceilings match the documented table; full jitter stays in range."""
    assert len(RETRY_DELAY_CEILINGS_SECONDS) == MAX_ATTEMPTS - 1
    assert RETRY_DELAY_CEILINGS_SECONDS[0] == 30.0
    assert RETRY_DELAY_CEILINGS_SECONDS[-1] == 43200.0
    for attempt in range(1, MAX_ATTEMPTS):
        assert 0 <= delivery_backoff(attempt) <= RETRY_DELAY_CEILINGS_SECONDS[attempt - 1]
    with pytest.raises(ValueError):
        delivery_backoff(0)
    with pytest.raises(ValueError):
        delivery_backoff(MAX_ATTEMPTS)


def test_should_retry_status() -> None:
    assert should_retry_status(None) is True
    assert should_retry_status(429) is True
    assert should_retry_status(503) is True
    assert should_retry_status(200) is False
    assert should_retry_status(400) is False
    assert should_retry_status(404) is False


def test_delivery_body_size_cap() -> None:
    big = {"blob": "x" * 300_000}
    body = delivery_body(
        delivery_id=uuid4(),
        event_id=uuid4(),
        event_type="crm.Customer.created",
        entity_key="crm.Customer",
        document_id=uuid4(),
        payload=big,
        occurred_at="2026-01-01T00:00:00+00:00",
    )
    import json

    decoded = json.loads(body)
    assert decoded["payload"]["truncated"] is True
    assert len(body) < len(json.dumps(big).encode())


def test_catch_all_handler_runs_last() -> None:
    """``handlers_for`` merges ``"*"`` after exact matches (fan-out seam)."""
    registry = EventHandlerRegistry()

    async def exact(event: object, ctx: object) -> None: ...
    async def catch_all(event: object, ctx: object) -> None: ...

    from erp_core.events import EventHandlerSpec

    registry.register(EventHandlerSpec(event_type="a.b", priority=10), exact)
    registry.register(EventHandlerSpec(event_type="*", priority=1), catch_all)
    fns = [fn for _, fn in registry.handlers_for("a.b")]
    assert fns == [exact, catch_all]
    assert [fn for _, fn in registry.handlers_for("other")] == [catch_all]


def test_signing_module_exports() -> None:
    assert set(signing.__all__) >= {"sign_delivery", "verify_delivery"}
