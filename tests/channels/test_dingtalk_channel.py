import asyncio
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

# Check optional dingtalk dependencies before running tests
try:
    from hahobot.channels import dingtalk

    DINGTALK_AVAILABLE = getattr(dingtalk, "DINGTALK_AVAILABLE", False)
except ImportError:
    DINGTALK_AVAILABLE = False

if not DINGTALK_AVAILABLE:
    pytest.skip("DingTalk dependencies not installed (dingtalk-stream)", allow_module_level=True)

import hahobot.channels.dingtalk as dingtalk_module
from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.dingtalk import DingTalkChannel, NanobotDingTalkHandler
from hahobot.config.schema import DingTalkConfig


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_body: dict | None = None) -> None:
        self.status_code = status_code
        self._json_body = json_body or {}
        self.text = "{}"
        self.content = b""
        self.headers = {"content-type": "application/json"}

    def json(self) -> dict:
        return self._json_body


class _FakeHttp:
    def __init__(self, responses: list[_FakeResponse] | None = None) -> None:
        self.calls: list[dict] = []
        self._responses = list(responses) if responses else []

    def _next_response(self) -> _FakeResponse:
        if self._responses:
            return self._responses.pop(0)
        return _FakeResponse()

    async def post(self, url: str, json=None, headers=None, **kwargs):
        self.calls.append({"method": "POST", "url": url, "json": json, "headers": headers})
        return self._next_response()

    async def get(self, url: str, **kwargs):
        self.calls.append({"method": "GET", "url": url})
        return self._next_response()


@pytest.mark.asyncio
async def test_send_raises_when_access_token_is_unavailable(monkeypatch) -> None:
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    async def no_token():
        return None

    monkeypatch.setattr(channel, "_get_access_token", no_token)

    with pytest.raises(RuntimeError, match="access token unavailable"):
        await channel.send(OutboundMessage(channel="dingtalk", chat_id="user123", content="hello"))


@pytest.mark.asyncio
async def test_send_raises_when_text_is_not_delivered(monkeypatch) -> None:
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    async def token():
        return "token"

    async def failed_send(*_args, **_kwargs):
        return False

    monkeypatch.setattr(channel, "_get_access_token", token)
    monkeypatch.setattr(channel, "_send_markdown_text", failed_send)

    with pytest.raises(RuntimeError, match="text message was not delivered"):
        await channel.send(OutboundMessage(channel="dingtalk", chat_id="user123", content="hello"))


@pytest.mark.asyncio
async def test_send_raises_when_media_and_visible_fallback_both_fail(monkeypatch) -> None:
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    async def token():
        return "token"

    async def failed_media(*_args, **_kwargs):
        return False

    async def failed_fallback(*_args, **_kwargs):
        return False

    monkeypatch.setattr(channel, "_get_access_token", token)
    monkeypatch.setattr(channel, "_send_media_ref", failed_media)
    monkeypatch.setattr(channel, "_send_markdown_text", failed_fallback)

    with pytest.raises(RuntimeError, match="attachment failure fallback"):
        await channel.send(
            OutboundMessage(
                channel="dingtalk",
                chat_id="user123",
                content="",
                media=["missing.png"],
            )
        )


@pytest.mark.asyncio
async def test_group_message_keeps_sender_id_and_routes_chat_id() -> None:
    config = DingTalkConfig(client_id="app", client_secret="secret", allow_from=["user1"])
    bus = MessageBus()
    channel = DingTalkChannel(config, bus)

    await channel._on_message(
        "hello",
        sender_id="user1",
        sender_name="Alice",
        conversation_type="2",
        conversation_id="conv123",
    )

    msg = await bus.consume_inbound()
    assert msg.sender_id == "user1"
    assert msg.chat_id == "group:conv123"
    assert msg.metadata["conversation_type"] == "2"


@pytest.mark.asyncio
async def test_group_send_uses_group_messages_api() -> None:
    config = DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"])
    channel = DingTalkChannel(config, MessageBus())
    channel._http = _FakeHttp()

    ok = await channel._send_batch_message(
        "token",
        "group:conv123",
        "sampleMarkdown",
        {"text": "hello", "title": "Hahobot Reply"},
    )

    assert ok is True
    call = channel._http.calls[0]
    assert call["url"] == "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
    assert call["json"]["openConversationId"] == "conv123"
    assert call["json"]["msgKey"] == "sampleMarkdown"


@pytest.mark.asyncio
async def test_handler_uses_voice_recognition_text_when_text_is_empty(monkeypatch) -> None:
    bus = MessageBus()
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["user1"]),
        bus,
    )
    handler = NanobotDingTalkHandler(channel)

    class _FakeChatbotMessage:
        text = None
        extensions = {"content": {"recognition": "voice transcript"}}
        sender_staff_id = "user1"
        sender_id = "fallback-user"
        sender_nick = "Alice"
        message_type = "audio"

        @staticmethod
        def from_dict(_data):
            return _FakeChatbotMessage()

    monkeypatch.setattr(dingtalk_module, "ChatbotMessage", _FakeChatbotMessage)
    monkeypatch.setattr(dingtalk_module, "AckMessage", SimpleNamespace(STATUS_OK="OK"))

    status, body = await handler.process(
        SimpleNamespace(
            data={
                "conversationType": "2",
                "conversationId": "conv123",
                "text": {"content": ""},
            }
        )
    )

    await asyncio.gather(*list(channel._background_tasks))
    msg = await bus.consume_inbound()

    assert (status, body) == ("OK", "OK")
    assert msg.content == "voice transcript"
    assert msg.sender_id == "user1"
    assert msg.chat_id == "group:conv123"


@pytest.mark.asyncio
async def test_handler_processes_file_message(monkeypatch) -> None:
    """Test that file messages are handled and forwarded with downloaded path."""
    bus = MessageBus()
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["user1"]),
        bus,
    )
    handler = NanobotDingTalkHandler(channel)

    class _FakeFileChatbotMessage:
        text = None
        extensions = {}
        image_content = None
        rich_text_content = None
        sender_staff_id = "user1"
        sender_id = "fallback-user"
        sender_nick = "Alice"
        message_type = "file"

        @staticmethod
        def from_dict(_data):
            return _FakeFileChatbotMessage()

    async def fake_download(download_code, filename, sender_id):
        return f"/tmp/hahobot_dingtalk/{sender_id}/{filename}"

    monkeypatch.setattr(dingtalk_module, "ChatbotMessage", _FakeFileChatbotMessage)
    monkeypatch.setattr(dingtalk_module, "AckMessage", SimpleNamespace(STATUS_OK="OK"))
    monkeypatch.setattr(channel, "_download_dingtalk_file", fake_download)

    status, body = await handler.process(
        SimpleNamespace(
            data={
                "conversationType": "1",
                "content": {"downloadCode": "abc123", "fileName": "report.xlsx"},
                "text": {"content": ""},
            }
        )
    )

    await asyncio.gather(*list(channel._background_tasks))
    msg = await bus.consume_inbound()

    assert (status, body) == ("OK", "OK")
    assert "[File]" in msg.content
    assert "/tmp/hahobot_dingtalk/user1/report.xlsx" in msg.content


@pytest.mark.asyncio
async def test_download_dingtalk_file(tmp_path, monkeypatch) -> None:
    """Test the two-step file download flow (get URL then download content)."""
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    # Mock access token
    async def fake_get_token():
        return "test-token"

    monkeypatch.setattr(channel, "_get_access_token", fake_get_token)

    # Keep the authenticated API exchange separate from the credential-free media GET.
    file_content = b"fake file content"
    url = "https://cdn.example.test/tmpfile"
    channel._http = _FakeHttp([_FakeResponse(200, {"downloadUrl": url})])
    fetch = AsyncMock(return_value=SimpleNamespace(content=file_content))
    monkeypatch.setattr(dingtalk_module, "fetch_external_media", fetch)

    # Redirect media dir to tmp_path
    monkeypatch.setattr(
        "hahobot.config.paths.get_media_dir",
        lambda channel_name=None: tmp_path / channel_name if channel_name else tmp_path,
    )

    result = await channel._download_dingtalk_file("code123", "test.xlsx", "user1")

    assert result is not None
    assert result.endswith("test.xlsx")
    assert (tmp_path / "dingtalk" / "user1" / "test.xlsx").read_bytes() == file_content

    # Verify API calls
    assert channel._http.calls[0]["method"] == "POST"
    assert "messageFiles/download" in channel._http.calls[0]["url"]
    assert channel._http.calls[0]["json"]["downloadCode"] == "code123"
    assert len(channel._http.calls) == 1
    fetch.assert_awaited_once_with(url)


def test_normalize_upload_payload_zips_html_attachment() -> None:
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    data, filename, content_type = channel._normalize_upload_payload(
        "report.html",
        b"<html><body>Hello</body></html>",
        "text/html",
    )

    assert filename == "report.zip"
    assert content_type == "application/zip"

    archive = zipfile.ZipFile(BytesIO(data))
    assert archive.namelist() == ["report.html"]
    assert archive.read("report.html") == b"<html><body>Hello</body></html>"


@pytest.mark.asyncio
async def test_send_media_ref_zips_html_before_upload(tmp_path, monkeypatch) -> None:
    channel = DingTalkChannel(
        DingTalkConfig(client_id="app", client_secret="secret", allow_from=["*"]),
        MessageBus(),
    )

    channel._workspace = tmp_path
    (tmp_path / "out").mkdir()
    html_path = tmp_path / "out" / "report.html"
    html_path.write_text("<html><body>Hello</body></html>", encoding="utf-8")

    captured: dict[str, object] = {}

    async def fake_upload_media(*, token, data, media_type, filename, content_type):
        captured.update(
            {
                "token": token,
                "data": data,
                "media_type": media_type,
                "filename": filename,
                "content_type": content_type,
            }
        )
        return "media-123"

    async def fake_send_batch_message(token, chat_id, msg_key, msg_param):
        captured.update(
            {
                "sent_token": token,
                "chat_id": chat_id,
                "msg_key": msg_key,
                "msg_param": msg_param,
            }
        )
        return True

    monkeypatch.setattr(channel, "_upload_media", fake_upload_media)
    monkeypatch.setattr(channel, "_send_batch_message", fake_send_batch_message)

    ok = await channel._send_media_ref("token-123", "user-1", str(html_path))

    assert ok is True
    assert captured["media_type"] == "file"
    assert captured["filename"] == "report.zip"
    assert captured["content_type"] == "application/zip"
    assert captured["msg_key"] == "sampleFile"
    assert captured["msg_param"] == {
        "mediaId": "media-123",
        "fileName": "report.zip",
        "fileType": "zip",
    }

    archive = zipfile.ZipFile(BytesIO(captured["data"]))
    assert archive.namelist() == ["report.html"]


@pytest.mark.parametrize("message_type", ["picture", "file", "richText"])
async def test_denied_dingtalk_message_starts_no_work(monkeypatch, message_type):
    channel = DingTalkChannel(DingTalkConfig(allow_from=["staff"]), MessageBus())
    handler = NanobotDingTalkHandler(channel)
    incoming = SimpleNamespace(
        message_type=message_type,
        sender_staff_id="guest",
        sender_id="staff",
        text=None,
        extensions={},
        image_content=SimpleNamespace(download_code="media"),
        rich_text_content=SimpleNamespace(rich_text_list=[{"downloadCode": "media"}]),
    )
    monkeypatch.setattr(
        dingtalk_module, "ChatbotMessage", SimpleNamespace(from_dict=lambda _: incoming)
    )
    monkeypatch.setattr(dingtalk_module, "AckMessage", SimpleNamespace(STATUS_OK="OK"))
    download = AsyncMock()
    monkeypatch.setattr(channel, "_download_dingtalk_file", download)
    await handler.process(SimpleNamespace(data={"content": {"downloadCode": "media"}}))
    download.assert_not_awaited()
    assert not channel._background_tasks
    assert channel.bus.inbound_size == 0


async def test_dingtalk_confines_inbound_filename_and_sender(tmp_path, monkeypatch):
    from pathlib import Path

    from hahobot.config.schema import DingTalkInstanceConfig

    channel = DingTalkChannel(DingTalkInstanceConfig(name="office", allow_from=["*"]), MessageBus())
    monkeypatch.setattr(channel, "_get_access_token", AsyncMock(return_value="token"))
    exchange = _FakeResponse(200, {"downloadUrl": "https://cdn.example.test/file"})
    channel._http = _FakeHttp([exchange, exchange, exchange])
    monkeypatch.setattr(
        dingtalk_module,
        "fetch_external_media",
        AsyncMock(return_value=SimpleNamespace(content=b"report")),
    )
    root = tmp_path / "dingtalk"
    monkeypatch.setattr("hahobot.config.paths.get_media_dir", lambda _: root)

    for sender in ("../reader", "reader"):
        saved = Path(
            await channel._download_dingtalk_file("media", "../nested\\report\x00.txt", sender)
        )
        assert saved.is_relative_to(root / "office")
        assert saved.name == "report_.txt"
        assert saved.read_bytes() == b"report"
    assert len(list((root / "office").iterdir())) == 2

    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "office" / "linked").symlink_to(outside, target_is_directory=True)
    assert await channel._download_dingtalk_file("media", "report.txt", "linked") is None
    assert not list(outside.iterdir())


async def test_dingtalk_local_media_and_file_uri_respect_delivery_root(tmp_path):
    channel = DingTalkChannel(DingTalkConfig(), MessageBus())
    channel._workspace = tmp_path
    (tmp_path / "out").mkdir()
    allowed = tmp_path / "out" / "file name.txt"
    other = tmp_path / "private.txt"
    allowed.write_bytes(b"allowed")
    other.write_bytes(b"private")
    assert (await channel._read_media_bytes(allowed.as_uri()))[0] == b"allowed"
    for path in (other.as_uri(), str(other)):
        assert await channel._read_media_bytes(path) == (None, None, None)
