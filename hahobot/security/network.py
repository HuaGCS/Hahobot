"""Network security utilities — SSRF protection and internal URL detection."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from contextlib import contextmanager
from urllib.parse import urlparse
from urllib.request import getproxies

import httpx

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local / cloud metadata
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::/96"),  # unspecified, loopback and IPv4-compatible addresses
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
    ipaddress.ip_network("2001::/32"),  # Teredo
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("fc00::/7"),  # unique local
    ipaddress.ip_network("fe80::/10"),  # link-local v6
    ipaddress.ip_network("fec0::/10"),  # deprecated site-local v6
]

_URL_RE = re.compile(r"https?://[^\s\"'`;|<>]+", re.IGNORECASE)

_allowed_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []


def configure_ssrf_whitelist(cidrs: list[str]) -> None:
    """Allow specific CIDR ranges to bypass SSRF blocking (e.g. Tailscale's 100.64.0.0/10)."""
    global _allowed_networks
    nets = []
    for cidr in cidrs:
        try:
            nets.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            pass
    _allowed_networks = nets


def _normalize_addr(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    # Normalize IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1) to their
    # IPv4 equivalent so they are correctly matched against _BLOCKED_NETWORKS.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr


def _is_private(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    normalized = _normalize_addr(addr)
    if _allowed_networks and any(normalized in net for net in _allowed_networks):
        return False
    return (
        normalized.is_multicast
        or normalized.is_reserved
        or any(normalized in net for net in _BLOCKED_NETWORKS)
    )


def _is_proxy_dns_name(hostname: str) -> bool:
    """Only delegate ordinary DNS names; numeric host syntax differs between resolvers."""
    try:
        name = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    labels = name.split(".")
    if labels[-1] == "localhost" or labels[-1].isdigit():
        return False
    return (
        len(name) <= 253
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        and not all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in labels)
    )


async def _resolve_hostname(hostname: str) -> list:
    """Resolve hostname to address infos without blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        lambda: socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM),
    )


async def resolve_url_target(
    url: str,
    *,
    allow_loopback: bool = False,
    trust_remote_dns: bool = False,
) -> tuple[bool, str, tuple[str, ...]]:
    """Validate a URL is safe to fetch: scheme, hostname, and resolved IPs.

    ``trust_remote_dns`` is only for an operator-configured proxy that owns DNS
    resolution and egress. It permits an unresolved ordinary hostname while
    still rejecting localhost names and private/internal IP literals.

    Returns (ok, error_message, resolved_ips).  When ok is True, resolved_ips
    contains the addresses validated for this URL so direct HTTP transports can
    pin subsequent DNS lookups and avoid DNS rebinding between validation and
    connect. It is empty when trusted proxy DNS owns resolution.
    """
    try:
        p = urlparse(url)
    except Exception as e:
        return False, str(e), ()

    if p.scheme not in ("http", "https"):
        return False, f"Only http/https allowed, got '{p.scheme or 'none'}'", ()
    if not p.netloc:
        return False, "Missing domain", ()

    hostname = p.hostname
    if not hostname:
        return False, "Missing hostname", ()

    if trust_remote_dns:
        # The proxy may interpret the host differently from the local resolver. Validate
        # the spelling even if local DNS would successfully return a public address.
        proxy_host = hostname.removesuffix(".").lower()
        try:
            literal_addr = ipaddress.ip_address(proxy_host)
        except ValueError:
            if not _is_proxy_dns_name(proxy_host) and not (
                allow_loopback and proxy_host == "localhost"
            ):
                return False, f"Blocked ambiguous or invalid proxy hostname: {hostname}", ()
        else:
            if _is_private(literal_addr) and not (allow_loopback and literal_addr.is_loopback):
                return False, f"Blocked private/internal address: {literal_addr}", ()
            return True, "", (str(_normalize_addr(literal_addr)),)

    try:
        infos = await _resolve_hostname(hostname)
    except socket.gaierror:
        if trust_remote_dns and hostname.removesuffix(".").lower() != "localhost":
            return True, "", ()
        return False, f"Cannot resolve hostname: {hostname}", ()

    addrs: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except (ValueError, TypeError, IndexError):
            continue
        addrs.append(addr)

    if allow_loopback and _is_allowed_loopback_target(hostname, addrs):
        resolved = tuple(dict.fromkeys(str(_normalize_addr(addr)) for addr in addrs))
        return True, "", resolved

    if not addrs:
        return False, f"No usable address for hostname: {hostname}", ()
    for addr in addrs:
        if _is_private(addr):
            return False, f"Blocked: {hostname} resolves to private/internal address {addr}", ()

    resolved = tuple(dict.fromkeys(str(_normalize_addr(addr)) for addr in addrs))
    return True, "", resolved


async def validate_url_target(url: str) -> tuple[bool, str]:
    """Validate a URL is safe to fetch: scheme, hostname, and resolved IPs.

    Returns (ok, error_message).  When ok is True, error_message is empty.
    """
    ok, error, _ = await resolve_url_target(url)
    return ok, error


@contextmanager
def pin_resolved_url_dns(url: str, resolved_ips: tuple[str, ...]):
    """Temporarily pin DNS lookups for ``url`` to already validated IPs.

    This overrides process-global resolver state, so callers must serialize
    access across awaits. Prefer ``PinnedDNSAsyncTransport`` for HTTPX clients.
    """
    try:
        hostname = urlparse(url).hostname
    except Exception:
        hostname = None
    if not hostname or not resolved_ips:
        yield
        return

    pinned_host = hostname.rstrip(".").lower()
    original_getaddrinfo = socket.getaddrinfo

    def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):  # noqa: A002
        # AnyIO passes IDNA-encoded bytes to the asyncio socket resolver.
        lookup = host.decode("ascii") if isinstance(host, bytes) and host.isascii() else host
        if not isinstance(lookup, str) or lookup.rstrip(".").lower() != pinned_host:
            return original_getaddrinfo(host, port, family, type, proto, flags)
        infos = []
        for ip in resolved_ips:
            addr = ipaddress.ip_address(ip)
            addr_family = socket.AF_INET6 if addr.version == 6 else socket.AF_INET
            if family not in (0, socket.AF_UNSPEC, addr_family):
                continue
            sockaddr = (ip, port or 0, 0, 0) if addr_family == socket.AF_INET6 else (ip, port or 0)
            infos.append((addr_family, type or socket.SOCK_STREAM, proto, "", sockaddr))
        return infos

    socket.getaddrinfo = _getaddrinfo
    try:
        yield
    finally:
        socket.getaddrinfo = original_getaddrinfo


class UnsafeURLRequestError(httpx.RequestError):
    """Raised when an outgoing request is rejected by URL safety validation."""


def _matches_no_proxy(url: httpx.URL, exclusions: set[str]) -> bool:
    """Match host suffixes at label boundaries, including the effective HTTP(S) port."""
    host = url.host.lower().rstrip(".")
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        candidates = [host]
        for start in range(1, len(labels)):
            suffix = ".".join(labels[start:])
            candidates.extend((suffix, "." + suffix, "*." + suffix))
    else:
        if address.version == 6:
            # Only brackets distinguish an IPv6 port from another address group.
            host = str(address)
            return any(name in exclusions for name in (host, f"[{host}]", f"[{host}]:{port}"))
        candidates = [host]
    return any(name in exclusions or f"{name}:{port}" in exclusions for name in candidates)


class _EnvironmentProxyTransport(httpx.AsyncBaseTransport):
    """Delegate each hop to the configured proxy or the SSRF-checked direct transport."""

    def __init__(self, proxy: str, exclusions: set[str], direct: httpx.AsyncBaseTransport | None):
        self._proxy = httpx.AsyncHTTPTransport(proxy=proxy)
        self._direct = direct or PinnedDNSAsyncTransport()
        self._owns_direct = direct is None
        self._exclusions = exclusions

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        transport = (
            self._direct if _matches_no_proxy(request.url, self._exclusions) else self._proxy
        )
        return await transport.handle_async_request(request)

    async def aclose(self) -> None:
        try:
            await self._proxy.aclose()
        finally:
            if self._owns_direct:
                await self._direct.aclose()


def httpx_env_proxy_mounts(
    direct: httpx.AsyncBaseTransport | None = None,
) -> dict[str, httpx.AsyncBaseTransport]:
    """Apply HTTP(S)/ALL_PROXY with NO_PROXY exceptions on every request."""
    proxies = getproxies()
    exclusions = {
        entry.strip().lower() for entry in proxies.get("no", "").split(",") if entry.strip()
    }
    if "*" in exclusions:
        return {}
    mounts: dict[str, httpx.AsyncBaseTransport] = {}
    for scheme in ("http", "https", "all"):
        if url := proxies.get(scheme):
            if "://" not in url:
                url = f"http://{url}"
            mounts[f"{scheme}://"] = (
                _EnvironmentProxyTransport(url, exclusions, direct)
                if exclusions
                else httpx.AsyncHTTPTransport(proxy=url)
            )
    return mounts


class PinnedDNSAsyncTransport(httpx.AsyncBaseTransport):
    """HTTPX transport that pins each request to the IPs validated for its URL."""

    _resolver_lock = asyncio.Lock()

    def __init__(
        self,
        *,
        allow_loopback: bool = False,
        inner: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._allow_loopback = allow_loopback
        self._inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        ok, error, resolved_ips = await resolve_url_target(
            url,
            allow_loopback=self._allow_loopback,
        )
        if not ok:
            raise UnsafeURLRequestError(error, request=request)
        async with self._resolver_lock:
            with pin_resolved_url_dns(url, resolved_ips):
                return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def validate_resolved_url(url: str) -> tuple[bool, str]:
    """Apply the public URL policy to a cross-host MCP redirect before following it."""
    return await validate_url_target(url)


async def contains_internal_url(command: str) -> bool:
    """Return True if the command string contains a URL targeting an internal/private address."""
    for m in _URL_RE.finditer(command):
        url = m.group(0)
        ok, _ = await validate_url_target(url)
        if not ok:
            return True
    return False


def _is_allowed_loopback_target(
    hostname: str,
    addrs: list[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> bool:
    if not addrs or not all(_normalize_addr(addr).is_loopback for addr in addrs):
        return False
    normalized = hostname.rstrip(".").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False
