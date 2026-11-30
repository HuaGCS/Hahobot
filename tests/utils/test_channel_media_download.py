import asyncio
import gzip

import httpx
import pytest

from hahobot.utils import channel_media


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes):
        self.chunks = chunks
        self.reads = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("declared", [False, True])
async def test_download_aborts_oversized_body(monkeypatch, declared):
    stream = _Chunks(b"12", b"345", b"6")
    headers = {"Content-Length": "6"} if declared else {}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
    monkeypatch.setattr(channel_media, "PinnedDNSAsyncTransport", lambda: transport)

    with pytest.raises(ValueError, match="size limit"):
        await channel_media.fetch_external_media("https://media.example/file", max_bytes=4)
    assert stream.reads == (0 if declared else 2)
    assert stream.closed


@pytest.mark.parametrize("declared", ["", "-1", "none"])
async def test_download_rejects_invalid_declared_lengths(monkeypatch, declared):
    stream = _Chunks(b"memo")
    headers = {"Content-Length": declared}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
    monkeypatch.setattr(channel_media, "PinnedDNSAsyncTransport", lambda: transport)
    with pytest.raises(ValueError, match="Content-Length"):
        await channel_media.fetch_external_media("https://media.example/file")
    assert stream.closed and stream.reads == 0


async def test_download_caps_decoded_size_with_a_small_encoded_length(monkeypatch):
    first_member = gzip.compress(b"memo" * 32)
    stream = _Chunks(first_member, gzip.compress(b"end"))
    headers = {"Content-Encoding": "gzip", "Content-Length": str(sum(map(len, stream.chunks)))}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
    monkeypatch.setattr(channel_media, "PinnedDNSAsyncTransport", lambda: transport)
    with pytest.raises(ValueError, match="size limit"):
        await channel_media.fetch_external_media("https://media.example/file", max_bytes=64)
    assert stream.closed and stream.reads == 1


async def test_download_skips_redirect_body_and_returns_decoded_content(monkeypatch):
    redirect_body = _Chunks(b"redirect message")
    blob = b"hello" * 32
    file_body = _Chunks(gzip.compress(blob[:32]) + gzip.compress(blob[32:]))

    def receive(request):
        assert request.headers["Accept-Encoding"] == "gzip, identity"
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/file"}, stream=redirect_body)
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "audio/webm"},
            stream=file_body,
        )

    monkeypatch.setattr(
        channel_media, "PinnedDNSAsyncTransport", lambda: httpx.MockTransport(receive)
    )
    result = await channel_media.fetch_external_media(
        "https://media.example/start", max_bytes=len(blob)
    )
    assert redirect_body.closed and redirect_body.reads == 0
    assert file_body.closed
    assert result.content == blob and result.headers["content-type"] == "audio/webm"
    assert result.url.path == "/file"


async def test_download_deadline_applies_while_reading(monkeypatch):
    class WaitForData(_Chunks):
        async def __aiter__(self):
            yield b"first"
            await asyncio.Future()

    stream = WaitForData()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
    monkeypatch.setattr(channel_media, "PinnedDNSAsyncTransport", lambda: transport)
    async with asyncio.timeout(2):
        with pytest.raises(TimeoutError):
            await channel_media.fetch_external_media("https://media.example/file", timeout=0)
    assert stream.closed
