"""Tests for hahobot.security.network — SSRF protection and internal URL detection."""

from __future__ import annotations

import socket
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from hahobot.security.network import (
    PinnedDNSAsyncTransport,
    configure_ssrf_whitelist,
    contains_internal_url,
    httpx_env_proxy_mounts,
    resolve_url_target,
    validate_resolved_url,
    validate_url_target,
)


def _fake_resolve(host: str, results: list[str]):
    """Return a getaddrinfo mock that maps the given host to fake IP results."""

    def _resolver(hostname, port, family=0, type_=0):
        if hostname == host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0)) for ip in results]
        raise socket.gaierror(f"cannot resolve {hostname}")

    return _resolver


def _patch_resolve(host: str, results: list[str]):
    """Patch _resolve_hostname (the async wrapper) with an AsyncMock."""
    resolved = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0)) for ip in results]
    return patch("hahobot.security.network._resolve_hostname", AsyncMock(return_value=resolved))


def _patch_resolve_raises(exc: Exception):
    return patch("hahobot.security.network._resolve_hostname", AsyncMock(side_effect=exc))


async def test_empty_resolution_does_not_authorize_a_request():
    with _patch_resolve("media.example.test", []):
        ok, _ = await validate_url_target("https://media.example.test/file")
    assert not ok


# ---------------------------------------------------------------------------
# validate_url_target — scheme / domain basics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rejects_non_http_scheme():
    ok, err = await validate_url_target("ftp://example.com/file")
    assert not ok
    assert "http" in err.lower()


@pytest.mark.asyncio
async def test_rejects_missing_domain():
    ok, err = await validate_url_target("http://")
    assert not ok


# ---------------------------------------------------------------------------
# validate_url_target — blocked private/internal IPs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ip,label",
    [
        ("127.0.0.1", "loopback"),
        ("127.0.0.2", "loopback_alt"),
        ("10.0.0.1", "rfc1918_10"),
        ("172.16.5.1", "rfc1918_172"),
        ("192.168.1.1", "rfc1918_192"),
        ("169.254.169.254", "metadata"),
        ("0.0.0.0", "zero"),
    ],
)
async def test_blocks_private_ipv4(ip: str, label: str):
    with _patch_resolve("evil.com", [ip]):
        ok, err = await validate_url_target("http://evil.com/path")
        assert not ok, f"Should block {label} ({ip})"
        assert "private" in err.lower() or "blocked" in err.lower()


@pytest.mark.asyncio
async def test_blocks_ipv6_loopback():
    resolved = [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::1", 0, 0, 0))]
    with patch("hahobot.security.network._resolve_hostname", AsyncMock(return_value=resolved)):
        ok, err = await validate_url_target("http://evil.com/")
    assert not ok


@pytest.mark.asyncio
async def test_blocks_ipv6_unspecified_address():
    resolved = [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::", 0, 0, 0))]
    with patch("hahobot.security.network._resolve_hostname", AsyncMock(return_value=resolved)):
        ok, _ = await validate_url_target("http://evil.com/")
    assert not ok


@pytest.mark.asyncio
async def test_trusted_proxy_dns_allows_unresolved_public_hostname():
    with _patch_resolve_raises(socket.gaierror("proxy-only hostname")):
        ok, error, resolved = await resolve_url_target(
            "https://proxy-only.example/image.png",
            trust_remote_dns=True,
        )
    assert ok is True
    assert error == ""
    assert resolved == ()


@pytest.mark.parametrize(
    "address",
    [
        "224.0.0.1",
        "240.0.0.1",
        "ff02::1",
        "fec0::1",
        "::2",
        "::ffff:0:0:1",
        "64:ff9b::1",
        "64:ff9b:1::1",
        "2001::1",
        "2002::1",
    ],
)
async def test_special_addresses_block_the_entire_answer_set(address):
    with _patch_resolve("fixture.example", ["93.184.216.34", address]):
        ok, _, ips = await resolve_url_target("https://fixture.example")
        assert not ok and not ips


@pytest.mark.parametrize("hostname", ["123", "unit.999", "0xabcdef", "bad..example"])
async def test_proxy_requires_an_unambiguous_host_even_if_local_dns_succeeds(hostname):
    with _patch_resolve(hostname, ["93.184.216.34"]):
        ok, _, ips = await resolve_url_target(f"https://{hostname}", trust_remote_dns=True)
        assert not ok and not ips


async def test_proxy_allows_explicit_cidr_and_keeps_public_literal():
    configure_ssrf_whitelist(["64:ff9b:1::/96"])
    try:
        for address in ("64:ff9b:1::42", "2606:4700:4700::1111"):
            ok, _, ips = await resolve_url_target(f"https://[{address}]", trust_remote_dns=True)
            assert ok and ips == (address,)
        ok, _, _ = await resolve_url_target("https://[64:ff9b:1:1::42]", trust_remote_dns=True)
        assert not ok
    finally:
        configure_ssrf_whitelist([])


async def test_cross_host_redirect_requires_a_usable_dns_answer():
    with _patch_resolve_raises(socket.gaierror("unresolved")):
        ok, _ = await validate_resolved_url("https://unresolved.example")
        assert not ok


async def test_explicit_loopback_permission_requires_local_resolution_for_localhost():
    options = {"allow_loopback": True, "trust_remote_dns": True}
    with _patch_resolve("localhost", ["127.0.0.1"]):
        ok, _, ips = await resolve_url_target("http://localhost", **options)
        assert ok and ips == ("127.0.0.1",)
    with _patch_resolve_raises(socket.gaierror("unresolved")):
        ok, _, _ = await resolve_url_target("http://localhost", **options)
        assert not ok


@pytest.mark.asyncio
async def test_blocks_ipv4_mapped_ipv6_loopback():
    resolved = [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:127.0.0.1", 0, 0, 0))]
    with patch("hahobot.security.network._resolve_hostname", AsyncMock(return_value=resolved)):
        ok, err = await validate_url_target("http://evil.com/")
    assert not ok
    assert "127.0.0.1" in err


# ---------------------------------------------------------------------------
# validate_url_target — allows public IPs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_allows_public_ip():
    with _patch_resolve("example.com", ["93.184.216.34"]):
        ok, err = await validate_url_target("http://example.com/page")
        assert ok, f"Should allow public IP, got: {err}"


@pytest.mark.asyncio
async def test_allows_normal_https():
    with _patch_resolve("github.com", ["140.82.121.3"]):
        ok, err = await validate_url_target("https://github.com/HKUDS/hahobot")
        assert ok


# ---------------------------------------------------------------------------
# contains_internal_url — shell command scanning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detects_curl_metadata():
    with _patch_resolve("169.254.169.254", ["169.254.169.254"]):
        assert await contains_internal_url("curl -s http://169.254.169.254/computeMetadata/v1/")


@pytest.mark.asyncio
async def test_detects_wget_localhost():
    with _patch_resolve("localhost", ["127.0.0.1"]):
        assert await contains_internal_url("wget http://localhost:8080/secret")


@pytest.mark.asyncio
async def test_allows_normal_curl():
    with _patch_resolve("example.com", ["93.184.216.34"]):
        assert not await contains_internal_url("curl https://example.com/api/data")


@pytest.mark.asyncio
async def test_no_urls_returns_false():
    assert not await contains_internal_url("echo hello && ls -la")


# ---------------------------------------------------------------------------
# SSRF whitelist — allow specific CIDR ranges (#2669)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blocks_cgnat_by_default():
    """100.64.0.0/10 (CGNAT / Tailscale) is blocked by default."""
    with _patch_resolve("ts.local", ["100.100.1.1"]):
        ok, _ = await validate_url_target("http://ts.local/api")
        assert not ok


@pytest.mark.asyncio
async def test_whitelist_allows_cgnat():
    """Whitelisting 100.64.0.0/10 lets Tailscale addresses through."""
    configure_ssrf_whitelist(["100.64.0.0/10"])
    try:
        with _patch_resolve("ts.local", ["100.100.1.1"]):
            ok, err = await validate_url_target("http://ts.local/api")
            assert ok, f"Whitelisted CGNAT should be allowed, got: {err}"
    finally:
        configure_ssrf_whitelist([])


@pytest.mark.asyncio
async def test_whitelist_does_not_affect_other_blocked():
    """Whitelisting CGNAT must not unblock other private ranges."""
    configure_ssrf_whitelist(["100.64.0.0/10"])
    try:
        with _patch_resolve("evil.com", ["10.0.0.1"]):
            ok, _ = await validate_url_target("http://evil.com/secret")
            assert not ok
    finally:
        configure_ssrf_whitelist([])


@pytest.mark.asyncio
async def test_whitelist_invalid_cidr_ignored():
    """Invalid CIDR entries are silently skipped."""
    configure_ssrf_whitelist(["not-a-cidr", "100.64.0.0/10"])
    try:
        with _patch_resolve("ts.local", ["100.100.1.1"]):
            ok, _ = await validate_url_target("http://ts.local/api")
            assert ok
    finally:
        configure_ssrf_whitelist([])


@pytest.mark.asyncio
@pytest.mark.parametrize("encoded_host", [False, True])
async def test_pinned_dns_transport_uses_validated_addresses_during_request(encoded_host):
    """A direct HTTP fetch must not re-resolve the host to an internal address."""
    request_host = "example.com"

    async def validated_resolve(hostname: str) -> list[tuple]:
        assert hostname == request_host
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

    def rebound_getaddrinfo(hostname, port, family=0, type_=0, proto=0, flags=0):
        if hostname == request_host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", port or 0))]
        raise socket.gaierror(f"cannot resolve {hostname}")

    class RecordingTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.seen: list[str] = []

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host.encode("ascii") if encoded_host else request.url.host
            infos = socket.getaddrinfo(host, request.url.port)
            self.seen = [info[4][0] for info in infos]
            return httpx.Response(200, request=request, content=b"ok")

    inner = RecordingTransport()
    transport = PinnedDNSAsyncTransport(inner=inner)

    with (
        patch(
            "hahobot.security.network._resolve_hostname", AsyncMock(side_effect=validated_resolve)
        ),
        patch("hahobot.security.network.socket.getaddrinfo", rebound_getaddrinfo),
    ):
        response = await transport.handle_async_request(
            httpx.Request("GET", "https://example.com/index.html")
        )

    assert response.status_code == 200
    assert inner.seen == ["93.184.216.34"]


def test_httpx_env_proxy_mounts_preserve_standard_proxy_env(monkeypatch: pytest.MonkeyPatch):
    """Pinned direct transports should still let HTTPX honor operator proxy env."""
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:8080")

    mounts = httpx_env_proxy_mounts()

    assert "https://" in mounts


@pytest.mark.parametrize(
    ("exclusion", "direct", "proxied"),
    [
        (
            "example.test",
            ["https://example.test", "https://a.example.test"],
            ["https://notexample.test"],
        ),
        (".example.test", ["https://a.b.example.test"], ["https://example.test"]),
        (
            "*.example.test",
            ["https://a.example.test"],
            ["https://example.test", "https://badexample.test"],
        ),
        (
            "ignored.test, *.EXAMPLE.test:443",
            ["https://a.example.test", "http://a.example.test:443"],
            ["https://a.example.test:8443", "https://example.test"],
        ),
        (
            "example.test:8443",
            ["https://example.test:8443"],
            ["https://example.test", "http://example.test:80"],
        ),
        (
            "example.test:80",
            ["http://example.test", "http://example.test:80"],
            ["https://example.test"],
        ),
        ("192.0.2.42", ["https://192.0.2.42"], ["https://192.0.2.43"]),
        ("[2001:db8::a]:443", ["https://[2001:db8::a]"], ["https://[2001:db8::a]:8443"]),
        ("2001:db8::a", ["https://[2001:db8::a]:8443"], ["https://[2001:db8::ab]"]),
        ("*", ["https://example.test", "https://elsewhere.test"], []),
    ],
)
async def test_webfetch_env_exemptions_use_pinned_direct_transport(
    monkeypatch, exclusion, direct, proxied
):
    from hahobot.agent.tools.web import _fetch_client_kwargs

    for key in (
        "http_proxy",
        "HTTP_PROXY",
        "https_proxy",
        "HTTPS_PROXY",
        "all_proxy",
        "ALL_PROXY",
        "no_proxy",
        "NO_PROXY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("all_proxy", "http://proxy.example:8080")
    monkeypatch.setenv("NO_PROXY", exclusion)

    async def record(_transport, _request):
        return httpx.Response(200, text="proxied")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", record)
    with _patch_resolve("", []):
        async with httpx.AsyncClient(**_fetch_client_kwargs(None, 10)) as client:
            for url in direct:
                with pytest.raises(httpx.RequestError, match="No usable address"):
                    await client.get(url)
            for url in proxied:
                assert (await client.get(url)).text == "proxied"

        async with httpx.AsyncClient(
            **_fetch_client_kwargs("http://configured.example:8888", 10)
        ) as client:
            assert (await client.get(direct[0])).text == "proxied"


async def test_env_proxy_mounts_close_shared_direct_transport_once(monkeypatch):
    from hahobot.agent.tools.web import _fetch_client_kwargs
    from hahobot.security import network

    closed = []
    proxies = {
        "http": "http://plain-proxy.test:8000",
        "https": "http://tls-proxy.test:8000",
        "no": "example.test",
    }

    class Recorder(httpx.AsyncBaseTransport):
        def __init__(self, proxy="direct"):
            self.label = proxy

        async def aclose(self):
            closed.append(self.label)

    monkeypatch.setattr(network, "getproxies", lambda: proxies)
    monkeypatch.setattr(network, "PinnedDNSAsyncTransport", Recorder)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", Recorder)
    async with httpx.AsyncClient(**_fetch_client_kwargs(None, 10)):
        pass
    assert sorted(closed) == sorted(["direct", proxies["http"], proxies["https"]])
