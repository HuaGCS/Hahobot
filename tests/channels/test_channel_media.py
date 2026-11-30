"""Exercise attachment URL policy using synthetic DNS and an in-memory transport."""

import socket
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from hahobot.bus.queue import MessageBus
from hahobot.channels.dingtalk import DingTalkChannel
from hahobot.channels.weixin import WeixinChannel, WeixinConfig
from hahobot.config.schema import DingTalkConfig
from hahobot.security import network
from hahobot.utils import channel_media


@pytest.mark.parametrize("adapter", ["dingtalk_in", "dingtalk_out", "weixin"])
@pytest.mark.parametrize("route", ["allowed", "private", "redirect_private"])
async def test_channel_remote_media_checks_each_destination(tmp_path, monkeypatch, adapter, route):
    async def resolve(host):
        ip = "127.0.0.1" if host == "local.example.test" else "203.0.113.25"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    sent = []

    def receive(request):
        assert "authorization" not in request.headers
        assert "x-acs-dingtalk-access-token" not in request.headers
        sent.append(request.url.host)
        if request.url.host == "start.example.test":
            next_host = "local.example.test" if route == "redirect_private" else "cdn.example.test"
            return httpx.Response(302, headers={"Location": f"https://{next_host}/file"})
        return httpx.Response(200, content=b"test attachment")

    monkeypatch.setattr(network, "_resolve_hostname", resolve)
    monkeypatch.setattr(
        channel_media,
        "PinnedDNSAsyncTransport",
        lambda: network.PinnedDNSAsyncTransport(inner=httpx.MockTransport(receive)),
    )
    host = "local.example.test" if route == "private" else "start.example.test"
    url = f"https://{host}/file"
    if adapter == "weixin":
        monkeypatch.setattr("hahobot.channels.weixin.get_media_dir", lambda _: tmp_path)
        channel = WeixinChannel(WeixinConfig(allow_from=["member"]), MessageBus())
        channel._client = object()
        path = await channel._download_media_item({"media": {"full_url": url}}, "image")
        content = Path(path).read_bytes() if path else None
    elif adapter == "dingtalk_in":
        monkeypatch.setattr("hahobot.config.paths.get_media_dir", lambda _: tmp_path)
        channel = DingTalkChannel(DingTalkConfig(allow_from=["member"]), MessageBus())
        channel._get_access_token = AsyncMock(return_value="test-token")
        channel._http = AsyncMock()
        channel._http.post.return_value = httpx.Response(200, json={"downloadUrl": url})
        path = await channel._download_dingtalk_file("code", "file", "member")
        content = Path(path).read_bytes() if path else None
    else:
        channel = DingTalkChannel(DingTalkConfig(allow_from=["member"]), MessageBus())
        content, _, _ = await channel._read_media_bytes(url)

    if route == "allowed":
        assert content == b"test attachment"
        assert sent == ["start.example.test", "cdn.example.test"]
    else:
        assert content is None
        assert sent == (["start.example.test"] if route == "redirect_private" else [])
        assert not list(tmp_path.iterdir())


def test_inbound_media_preserves_long_duplicate_names_and_owner_isolation(tmp_path):
    from hashlib import sha256

    name = "a" * 245 + ".txt"
    first_owner = "../reader"
    literal_owner = "%" + sha256(first_owner.encode()).hexdigest()
    first = channel_media.save_inbound_media(tmp_path, name, b"first", first_owner)
    second = channel_media.save_inbound_media(tmp_path, name, b"second", first_owner)
    third = channel_media.save_inbound_media(tmp_path, name, b"third", literal_owner)
    assert first.name == second.name == third.name == name
    assert [p.read_bytes() for p in (first, second, third)] == [b"first", b"second", b"third"]
    assert second.is_relative_to(first.parent)
    assert third.parent != first.parent


def test_inbound_media_rejects_linked_base(tmp_path):
    real = tmp_path / "existing"
    real.mkdir()
    base = tmp_path / "media"
    base.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        channel_media.save_inbound_media(base, "file.txt", b"data")
    assert not list(real.iterdir())
