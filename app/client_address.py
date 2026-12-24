"""Identify the caller behind Cloudflare and Cloud Run for rate limiting.

These headers are not authentication. The result only decides which rate-limit
window a request counts against, so a wrong guess must never grant access.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address, ip_network

from starlette.requests import Request


# https://www.cloudflare.com/ips/ (checked 2026-12-24)
_CLOUDFLARE_NETWORKS = tuple(
    ip_network(cidr)
    for cidr in (
        "173.245.48.0/20",
        "103.21.244.0/22",
        "103.22.200.0/22",
        "103.31.4.0/22",
        "141.101.64.0/18",
        "108.162.192.0/18",
        "190.93.240.0/20",
        "188.114.96.0/20",
        "197.234.240.0/22",
        "198.41.128.0/17",
        "162.158.0.0/15",
        "104.16.0.0/13",
        "104.24.0.0/14",
        "172.64.0.0/13",
        "131.0.72.0/22",
        "2400:cb00::/32",
        "2606:4700::/32",
        "2803:f800::/32",
        "2405:b500::/32",
        "2405:8100::/32",
        "2a06:98c0::/29",
        "2c0f:f248::/32",
    )
)


def _parse(value: str | None) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address((value or "").strip())
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _is_cloudflare(address: IPv4Address | IPv6Address) -> bool:
    return any(address in network for network in _CLOUDFLARE_NETWORKS)


def _window_key(address: IPv4Address | IPv6Address) -> str:
    # One subscriber usually controls a whole IPv6 /64, so counting single
    # addresses would let them pick a fresh one for every request.
    if isinstance(address, IPv6Address):
        return str(IPv6Network((address, 64), strict=False))
    return str(address)


def client_rate_limit_key(request: Request) -> str:
    """Return the address that a request's rate limit should count against.

    Only the rightmost X-Forwarded-For entry is used: the proxy directly in
    front of the app appends it, while entries to its left arrive from the
    caller and can be forged. CF-Connecting-IP is used only when that rightmost
    entry is Cloudflare, because the Cloud Run URL can also be called directly.
    """
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
    peer = _parse(forwarded.rsplit(",", 1)[-1])
    if peer is None:
        return request.client.host if request.client else "unknown"
    if _is_cloudflare(peer):
        visitor = _parse(request.headers.get("cf-connecting-ip"))
        if visitor is not None:
            return _window_key(visitor)
    return _window_key(peer)
