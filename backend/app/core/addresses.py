"""Client addresses: parsing, and the network that counts as one client."""

from __future__ import annotations

import ipaddress

__all__ = ["client_network", "parse_ip"]


def parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address, or ``None``. An IPv4 peer of a dual-stack socket (``::ffff:10.0.0.1``) counts as IPv4."""
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return address if mapped is None else mapped


def client_network(address: str) -> str:
    """What stands for one client: an IPv4 address, or the /64 of an IPv6 address. One IPv6 subscriber holds at
    least a /64 and can use a new address for every request."""
    parsed = parse_ip(address)
    if isinstance(parsed, ipaddress.IPv6Address):
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return address if parsed is None else str(parsed)
