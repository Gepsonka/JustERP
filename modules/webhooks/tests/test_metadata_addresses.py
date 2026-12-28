"""What an allowed range never opens, and addresses that hide another one (issue #636)."""

from __future__ import annotations

import ipaddress
from typing import Any

import pytest
from erp_webhooks.ssrf import (
    SSRFError,
    check_ip_allowed,
    normalize_allowed_hosts,
    resolve_and_check,
    validate_target_url,
)

#: Where clouds answer with credentials or with the data a server was set up with.
METADATA_V4 = (
    "169.254.169.254",  # AWS, Google, Azure, Oracle, DigitalOcean, Hetzner, OpenStack, ...
    "169.254.169.252",  # Google Kubernetes Engine
    "169.254.170.2",  # AWS ECS tasks
    "169.254.170.23",  # AWS EKS pods
    "169.254.42.42",  # Scaleway
    "169.254.0.23",  # Tencent
    "100.100.100.200",  # Alibaba
    "100.96.0.96",  # Volcengine
    "100.80.80.80",  # UCloud
    "192.0.0.192",  # Oracle
    "168.63.129.16",  # Azure
)
METADATA_V6 = (
    "fd00:ec2::254",  # AWS
    "fd00:ec2::23",
    "fd00:100::100:200",  # Alibaba
    "fd20:ce::254",  # Google
    "fd00:c1::a9fe:a9fe",  # Oracle
    "fd00:42::42",  # Scaleway
    "fd00:a9fe:a9fe::1",  # Linode
    "fe80::a9fe:a9fe",  # OpenStack
)

#: Every range there is.
EVERYTHING = normalize_allowed_hosts("0.0.0.0/0, ::/0")


def _local_nat64(number: int) -> list[int]:
    """The four places of the IPv4 address under ``64:ff9b:1::/48`` (RFC 6052).

    Bits 64 to 71 stay zero in the first three.
    """
    prefix = 0x0064FF9B0001 << 80
    return [
        prefix | number,  # /96
        prefix | (number >> 16) << 64 | (number & 0xFFFF) << 40,  # /48
        prefix | (number >> 24) << 64 | (number & 0xFFFFFF) << 32,  # /56
        prefix | number << 24,  # /64
    ]


def _forms(ipv4: str) -> list[str]:
    """``ipv4`` and the IPv6 addresses that stand for it."""
    number = int(ipaddress.IPv4Address(ipv4))
    hidden = number ^ 0xFFFFFFFF
    public = int(ipaddress.IPv4Address("8.8.8.8"))
    forms = [
        number,
        0xFFFF00000000 | number,  # IPv4-mapped
        0xFFFF000000000000 | number,  # IPv4-translated
        (0x2002 << 112) | (number << 80),  # 6to4
        (0x20010000 << 96) | (public << 64) | hidden,  # Teredo, as the client
        (0x20010000 << 96) | (number << 64) | (public ^ 0xFFFFFFFF),  # Teredo, as the server
        (0x0064FF9B << 96) | number,  # NAT64
        *_local_nat64(number),
    ]
    return [ipv4, *(str(ipaddress.IPv6Address(form)) for form in forms[1:])]


METADATA = [form for ipv4 in METADATA_V4 for form in _forms(ipv4)] + list(METADATA_V6)


@pytest.mark.parametrize("ip", METADATA)
def test_no_range_opens_a_metadata_address(ip: str) -> None:
    assert check_ip_allowed(ip, EVERYTHING) == "metadata"
    host = f"[{ip}]" if ":" in ip else ip
    with pytest.raises(SSRFError, match="metadata"):
        validate_target_url(f"https://{host}/hook", allowed_hosts=EVERYTHING)
    with pytest.raises(SSRFError, match="metadata"):
        resolve_and_check(ip, 443, EVERYTHING)


@pytest.mark.parametrize(
    ("entry", "ip"),
    [
        ("100.100.100.200", "100.100.100.200"),
        ("100.100.100.200", "::ffff:100.100.100.200"),
        ("100.100.100.200/32", "100.100.100.200"),
        ("FD00:EC2:0::254", "fd00:ec2::254"),
        ("fd00:ec2::254/128", "fd00:ec2::254"),
        ("168.63.129.16", "168.63.129.16"),
    ],
)
def test_a_metadata_address_named_by_itself_is_open(entry: str, ip: str) -> None:
    allowed = normalize_allowed_hosts(f"10.0.0.0/8, receiver.internal, {entry}")
    assert check_ip_allowed(ip, allowed) is None
    host = f"[{ip}]" if ":" in ip else ip
    validate_target_url(f"https://{host}/hook", allowed_hosts=allowed)


@pytest.mark.parametrize(
    ("ip", "reason"),
    [
        ("fec0::1", "private"),
        ("feff:ffff::1", "private"),
        ("2002:a00:1::", "private"),
        ("2002:7f00:1::", "loopback"),
        ("2002:a9fe:101::", "link-local"),
        ("2002:a9fe:a9fe::", "metadata"),
        ("2001:0:808:808::f5ff:fffe", "private"),  # Teredo to 10.0.0.1
        ("64:ff9b::a00:1", "reserved"),
    ],
)
def test_an_address_counts_as_the_one_inside(ip: str, reason: str) -> None:
    assert check_ip_allowed(ip, frozenset()) == reason


@pytest.mark.parametrize(
    "ip", ["fec0::1", "2002:a00:1::", "2002:808:808::", "2001:0:808:808::f7f7:f7f7"]
)
def test_an_allowed_range_of_the_address_as_written_still_opens_it(ip: str) -> None:
    assert check_ip_allowed(ip, EVERYTHING) is None


@pytest.fixture
def resolves_to(monkeypatch: pytest.MonkeyPatch) -> Any:
    def answer(ip: str) -> None:
        monkeypatch.setattr(
            "socket.getaddrinfo", lambda *_args, **_kwargs: [(None, None, 6, "", (ip, 443))]
        )

    return answer


@pytest.mark.parametrize(
    ("ip", "reason"),
    [
        ("2002:a9fe:a9fe::", "metadata"),
        ("2002:a9fe:101::", "link-local"),
        ("2002:6440:1::", "reserved"),  # CGNAT inside
        ("64:ff9b::a00:1", "reserved"),
    ],
)
def test_an_allowed_name_opens_no_more_through_another_form(
    resolves_to: Any, ip: str, reason: str
) -> None:
    resolves_to(ip)
    allowed = normalize_allowed_hosts("receiver.internal")
    with pytest.raises(SSRFError, match=reason):
        resolve_and_check("receiver.internal", 443, allowed)


@pytest.mark.parametrize("ip", ["fec0::1", "2002:a00:1::"])
def test_an_allowed_name_opens_internal_addresses_of_both_new_kinds(
    resolves_to: Any, ip: str
) -> None:
    resolves_to(ip)
    allowed = normalize_allowed_hosts("receiver.internal")
    assert resolve_and_check("receiver.internal", 443, allowed) == [ip]
    with pytest.raises(SSRFError, match="private"):
        resolve_and_check("other.internal", 443, allowed)


@pytest.mark.parametrize(
    "ip",
    [
        "64:ff9b:1:a9fe:a9:fe00::",  # /48
        "64:ff9b:1:a9:fe:a9fe::",  # /56
        "64:ff9b:1:0:a9:fea9:fe00:0",  # /64
        "64:ff9b:1:a9fe:a9:fe08:808:808",  # /48, with a public address at the end
    ],
)
def test_the_layouts_of_a_local_nat64_prefix(ip: str) -> None:
    assert check_ip_allowed(ip, normalize_allowed_hosts("64:ff9b:1::/48")) == "metadata"


def test_a_listed_local_nat64_prefix_still_leads_to_a_public_address() -> None:
    allowed = normalize_allowed_hosts("64:ff9b:1::/48")
    assert check_ip_allowed("64:ff9b:1::808:808", allowed) is None
