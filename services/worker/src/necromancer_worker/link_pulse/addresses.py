"""Address guard for link-pulse probes (R12.7).

Pure functions over stdlib ``ipaddress``. A paper-supplied host may resolve to loopback, private,
link-local (including the cloud metadata address), shared, multicast, reserved or unspecified
addresses; the probe must not send a request there.
"""

from __future__ import annotations

from collections.abc import Sequence
from ipaddress import IPv4Address, IPv6Address

IPAddress = IPv4Address | IPv6Address


def is_global(address: IPAddress) -> bool:
    """True only for a publicly routable unicast address.

    An IPv4-mapped IPv6 address (``::ffff:a.b.c.d``) is judged as the IPv4 address it wraps.
    Refused: loopback, private (RFC 1918, RFC 4193), link-local (169.254.0.0/16, fe80::/10),
    shared 100.64.0.0/10, multicast, reserved and unspecified addresses.
    """
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return False
    return address.is_global


def check_resolution(addresses: Sequence[IPAddress]) -> IPAddress | None:
    """Return the address to pin the request to, or None when the hop must be blocked.

    Allowed only when the resolution is non-empty and every address is global; the first
    address is the one to use.
    """
    if not addresses or not all(is_global(a) for a in addresses):
        return None
    return addresses[0]
