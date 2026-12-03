"""Tests for the link-pulse address guard.

Covers link-pulse R12.7.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.link_pulse.addresses import IPAddress, check_resolution, is_global

# Independent reference: refused ranges written out as networks.
_REFUSED_V4 = [
    IPv4Network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
]
_REFUSED_V6 = [
    IPv6Network(n)
    for n in (
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
        "100::/64",
        "2001:db8::/32",
    )
]


def _reference(address: IPAddress) -> bool:
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return _reference(address.ipv4_mapped)
        return not any(address in n for n in _REFUSED_V6) and address in IPv6Network("2000::/3")
    return not any(address in n for n in _REFUSED_V4)


_v4 = st.integers(0, 2**32 - 1).map(IPv4Address)
_v6 = st.integers(0, 2**128 - 1).map(IPv6Address)
_mapped = st.integers(0, 2**32 - 1).map(lambda n: IPv6Address(f"::ffff:{IPv4Address(n)}"))
_special_v4 = st.sampled_from(_REFUSED_V4).flatmap(
    lambda n: st.integers(int(n.network_address), int(n.broadcast_address)).map(IPv4Address)
)
_special_v6 = st.sampled_from(_REFUSED_V6).flatmap(
    lambda n: st.integers(int(n.network_address), int(n.broadcast_address)).map(IPv6Address)
)
_addresses = st.one_of(_v4, _v6, _mapped, _special_v4, _special_v6)


@given(_addresses)
def test_is_global_matches_reference(address: IPAddress) -> None:
    assert is_global(address) == _reference(address)


@given(st.integers(0, 2**32 - 1))
def test_mapped_ipv6_is_judged_as_wrapped_ipv4(n: int) -> None:
    v4 = IPv4Address(n)
    assert is_global(IPv6Address(f"::ffff:{v4}")) == is_global(v4)


@given(st.lists(_addresses, max_size=6))
def test_resolution_allowed_only_when_all_global(addresses: list[IPAddress]) -> None:
    result = check_resolution(addresses)
    if addresses and all(_reference(a) for a in addresses):
        assert result == addresses[0]
    else:
        assert result is None


@pytest.mark.parametrize(
    "text",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "fd00::1",
        "fe80::1",
        "100.64.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "::",
    ],
)
def test_explicit_refused(text: str) -> None:
    address = ip_address(text)
    assert not is_global(address)
    assert check_resolution([address]) is None


@pytest.mark.parametrize("text", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"])
def test_explicit_allowed(text: str) -> None:
    address = ip_address(text)
    assert is_global(address)
    assert check_resolution([address]) == address


def test_mixed_list_with_one_private_is_blocked() -> None:
    assert check_resolution([ip_address("8.8.8.8"), ip_address("10.0.0.1")]) is None


def test_empty_resolution_is_blocked() -> None:
    assert check_resolution([]) is None
