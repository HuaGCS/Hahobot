"""Tests for Feishu message reply (quote) feature."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Check optional Feishu dependencies before running tests
try:
    from hahobot.channels import feishu

    FEISHU_AVAILABLE = getattr(feishu, "FEISHU_AVAILABLE", False)
except ImportError:
    FEISHU_AVAILABLE = False

if not FEISHU_AVAILABLE:
    pytest.skip("Feishu dependencies not installed (lark-oapi)", allow_module_level=True)

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.feishu import FeishuChannel, FeishuConfig

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_feishu_channel(reply_to_message: bool = False) -> FeishuChannel:
    config = FeishuConfig(
        enabled=True,
        app_id="cli_test",
        app_secret="secret",
        allow_from=["*"],
        reply_to_message=reply_to_message,
    )
    channel = FeishuChannel(config, MessageBus())
    channel._client = MagicMock()
    # _loop is only used by the WebSocket thread bridge; not needed for unit tests
    channel._loop = None

    # Keep unit tests deterministic: MagicMock calls can hang when wrapped in asyncio.to_thread.
    async def _run_inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    channel._run_blocking = _run_inline  # type: ignore[method-assign]
    return channel


def _make_feishu_event(
    *,
    message_id: str = "om_001",
    chat_id: str = "oc_abc",
    chat_type: str = "p2p",
    msg_type: str = "text",
    content: str = '{"text": "hello"}',
    sender_open_id: str = "ou_alice",
    parent_id: str | None = None,
    root_id: str | None = None,
):
    message = SimpleNamespace(
        message_id=message_id,
        chat_id=chat_id,
        chat_type=chat_type,
        message_type=msg_type,
        content=content,
        parent_id=parent_id,
        root_id=root_id,
        mentions=[],
    )
    sender = SimpleNamespace(
        sender_type="user",
        sender_id=SimpleNamespace(open_id=sender_open_id),
    )
    return SimpleNamespace(event=SimpleNamespace(message=message, sender=sender))


def _make_get_message_response(text: str, msg_type: str = "text", success: bool = True):
    """Build a fake im.v1.message.get response object."""
    body = SimpleNamespace(content=json.dumps({"text": text}))
    item = SimpleNamespace(msg_type=msg_type, body=body)
    data = SimpleNamespace(items=[item])
    resp = MagicMock()
    resp.success.return_value = success
    resp.data = data
    resp.code = 0
    resp.msg = "ok"
    return resp


# ---------------------------------------------------------------------------
# Config tests
# ---------------------------------------------------------------------------


def test_feishu_config_reply_to_message_defaults_false() -> None:
    assert FeishuConfig().reply_to_message is False


def test_feishu_config_reply_to_message_can_be_enabled() -> None:
    config = FeishuConfig(reply_to_message=True)
    assert config.reply_to_message is True


# ---------------------------------------------------------------------------
# _get_message_content_sync tests
# ---------------------------------------------------------------------------


def test_get_message_content_sync_returns_reply_prefix() -> None:
    channel = _make_feishu_channel()
    channel._client.im.v1.message.get.return_value = _make_get_message_response("what time is it?")

    result = channel._get_message_content_sync("om_parent")

    assert result == "[Reply to: what time is it?]"


def test_get_message_content_sync_truncates_long_text() -> None:
    channel = _make_feishu_channel()
    long_text = "x" * (FeishuChannel._REPLY_CONTEXT_MAX_LEN + 50)
    channel._client.im.v1.message.get.return_value = _make_get_message_response(long_text)

    result = channel._get_message_content_sync("om_parent")

    assert result is not None
    assert result.endswith("...]")
    inner = result[len("[Reply to: ") : -1]
    assert len(inner) == FeishuChannel._REPLY_CONTEXT_MAX_LEN + len("...")


def test_get_message_content_sync_returns_none_on_api_failure() -> None:
    channel = _make_feishu_channel()
    resp = MagicMock()
    resp.success.return_value = False
    resp.code = 230002
    resp.msg = "bot not in group"
    channel._client.im.v1.message.get.return_value = resp

    result = channel._get_message_content_sync("om_parent")

    assert result is None


def test_get_message_content_sync_returns_none_for_non_text_type() -> None:
    channel = _make_feishu_channel()
    body = SimpleNamespace(content=json.dumps({"image_key": "img_1"}))
    item = SimpleNamespace(msg_type="image", body=body)
    data = SimpleNamespace(items=[item])
    resp = MagicMock()
    resp.success.return_value = True
    resp.data = data
    channel._client.im.v1.message.get.return_value = resp

    result = channel._get_message_content_sync("om_parent")

    assert result is None


def test_get_message_content_sync_returns_none_when_empty_text() -> None:
    channel = _make_feishu_channel()
    channel._client.im.v1.message.get.return_value = _make_get_message_response("   ")

    result = channel._get_message_content_sync("om_parent")

    assert result is None


# ---------------------------------------------------------------------------
# _reply_message_sync tests
# ---------------------------------------------------------------------------


def test_reply_message_sync_returns_true_on_success() -> None:
    channel = _make_feishu_channel()
    resp = MagicMock()
    resp.success.return_value = True
    channel._client.im.v1.message.reply.return_value = resp

    ok = channel._reply_message_sync("om_parent", "text", '{"text":"hi"}')

    assert ok is True
    channel._client.im.v1.message.reply.assert_called_once()


def test_reply_message_sync_returns_false_on_api_error() -> None:
    channel = _make_feishu_channel()
    resp = MagicMock()
    resp.success.return_value = False
    resp.code = 400
    resp.msg = "bad request"
    resp.get_log_id.return_value = "log_x"
    channel._client.im.v1.message.reply.return_value = resp

    ok = channel._reply_message_sync("om_parent", "text", '{"text":"hi"}')

    assert ok is False


def test_reply_message_sync_returns_false_on_exception() -> None:
    channel = _make_feishu_channel()
    channel._client.im.v1.message.reply.side_effect = RuntimeError("network error")

    ok = channel._reply_message_sync("om_parent", "text", '{"text":"hi"}')

    assert ok is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "expected_msg_type"),
    [
        ("voice.opus", "audio"),
        ("clip.mp4", "video"),
        ("report.pdf", "file"),
    ],
)
async def test_send_uses_expected_feishu_msg_type_for_uploaded_files(
    tmp_path: Path, filename: str, expected_msg_type: str
) -> None:
    channel = _make_feishu_channel()
    channel._workspace = tmp_path
    (tmp_path / "out").mkdir()
    file_path = tmp_path / "out" / filename
    file_path.write_bytes(b"demo")
    outside = tmp_path / filename
    outside.write_bytes(b"private")

    send_calls: list[tuple[str, str, str, str]] = []

    def _record_send(receive_id_type: str, receive_id: str, msg_type: str, content: str) -> str:
        send_calls.append((receive_id_type, receive_id, msg_type, content))
        return "om_test"

    with (
        patch.object(channel, "_upload_file_sync", return_value="file-key") as upload,
        patch.object(channel, "_send_message_sync", side_effect=_record_send),
    ):
        await channel.send(
            OutboundMessage(
                channel="feishu",
                chat_id="oc_test",
                content="",
                media=[str(outside), str(file_path)],
                metadata={},
            )
        )

    upload.assert_called_once_with(str(file_path))
    assert len(send_calls) == 1
    receive_id_type, receive_id, msg_type, content = send_calls[0]
    assert receive_id_type == "chat_id"
    assert receive_id == "oc_test"
    assert msg_type == expected_msg_type
    assert json.loads(content) == {"file_key": "file-key"}


# ---------------------------------------------------------------------------
# send() — reply routing tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["photo.png", "notes.txt"])
async def test_attachment_only_upload_failure_raises(tmp_path, filename):
    channel = _make_feishu_channel()
    channel._workspace = tmp_path
    file = tmp_path / "out" / filename
    file.parent.mkdir()
    file.write_bytes(b"fixture")
    message = OutboundMessage("feishu", "oc_test", "", media=[str(file)])
    with (
        patch.object(channel, "_upload_image_sync", return_value=None),
        patch.object(channel, "_upload_file_sync", return_value=None),
        patch.object(channel, "_send_message_sync") as send,
        pytest.raises(RuntimeError, match="failed to upload"),
    ):
        await channel.send(message)
    send.assert_not_called()


@pytest.mark.asyncio
async def test_unavailable_attachment_without_body_is_nonretriable(tmp_path):
    from hahobot.channels.base import NonRetriableSendError

    channel = _make_feishu_channel()
    channel._workspace = tmp_path
    with pytest.raises(NonRetriableSendError, match="available for delivery"):
        await channel.send(OutboundMessage("feishu", "oc_test", "", media=["missing.txt"]))


@pytest.mark.asyncio
async def test_manager_retries_only_unacknowledged_feishu_parts(tmp_path, monkeypatch):
    from hahobot.channels.manager import ChannelManager
    from hahobot.config.schema import Config

    channel = _make_feishu_channel(reply_to_message=True)
    channel._workspace = tmp_path
    artifact_dir = tmp_path / "out"
    artifact_dir.mkdir()
    files = [artifact_dir / name for name in ("one.txt", "two.txt")]
    for file in files:
        file.write_text("fixture")
    original_meta = {"message_id": "om_parent"}
    message = OutboundMessage(
        "feishu", "oc_test", "caption", media=list(map(str, files)), metadata=original_meta
    )
    manager = ChannelManager(Config(), MessageBus())
    manager.config.channels.send_max_retries = 2
    monkeypatch.setattr("hahobot.channels.manager._SEND_RETRY_DELAYS", (0,))
    with (
        patch.object(channel, "_upload_file_sync", side_effect=[None, "second", "first"]) as upload,
        patch.object(channel, "_reply_message_sync", return_value=True) as reply,
        patch.object(channel, "_send_message_sync", return_value="om_sent") as send,
    ):
        await manager._send_with_retry(channel, message)

    assert [c.args[0] for c in upload.call_args_list] == [
        str(files[0]),
        str(files[1]),
        str(files[0]),
    ]
    assert [json.loads(c.args[2]) for c in reply.call_args_list] == [{"file_key": "second"}]
    assert [json.loads(c.args[3]) for c in send.call_args_list] == [
        {"text": "caption"},
        {"file_key": "first"},
    ]
    assert message.metadata == original_meta == {"message_id": "om_parent"}


@pytest.mark.asyncio
async def test_card_retry_resumes_at_first_unacknowledged_chunk():
    channel = _make_feishu_channel()
    message = OutboundMessage("feishu", "oc_test", "| A |\n| --- |\n| 1 |\n\n| B |\n| --- |\n| 2 |")
    with patch.object(channel, "_send_message_sync", side_effect=["first", None, "second"]) as send:
        with pytest.raises(RuntimeError, match="not delivered"):
            await channel.send(message)
        await channel.send(message)
    cards = [call.args[3] for call in send.call_args_list]
    assert len(cards) == 3 and cards[0] != cards[1] == cards[2]


@pytest.mark.asyncio
async def test_send_uses_reply_api_when_configured() -> None:
    channel = _make_feishu_channel(reply_to_message=True)

    reply_resp = MagicMock()
    reply_resp.success.return_value = True
    channel._client.im.v1.message.reply.return_value = reply_resp

    await channel.send(
        OutboundMessage(
            channel="feishu",
            chat_id="oc_abc",
            content="hello",
            metadata={"message_id": "om_001"},
        )
    )

    channel._client.im.v1.message.reply.assert_called_once()
    channel._client.im.v1.message.create.assert_not_called()


@pytest.mark.asyncio
async def test_send_uses_create_api_when_reply_disabled() -> None:
    channel = _make_feishu_channel(reply_to_message=False)

    create_resp = MagicMock()
    create_resp.success.return_value = True
    channel._client.im.v1.message.create.return_value = create_resp

    await channel.send(
        OutboundMessage(
            channel="feishu",
            chat_id="oc_abc",
            content="hello",
            metadata={"message_id": "om_001"},
        )
    )

    channel._client.im.v1.message.create.assert_called_once()
    channel._client.im.v1.message.reply.assert_not_called()


@pytest.mark.asyncio
async def test_send_uses_create_api_when_no_message_id() -> None:
    channel = _make_feishu_channel(reply_to_message=True)

    create_resp = MagicMock()
    create_resp.success.return_value = True
    channel._client.im.v1.message.create.return_value = create_resp

    await channel.send(
        OutboundMessage(
            channel="feishu",
            chat_id="oc_abc",
            content="hello",
            metadata={},
        )
    )

    channel._client.im.v1.message.create.assert_called_once()
    channel._client.im.v1.message.reply.assert_not_called()


@pytest.mark.asyncio
async def test_send_skips_reply_for_progress_messages() -> None:
    channel = _make_feishu_channel(reply_to_message=True)

    create_resp = MagicMock()
    create_resp.success.return_value = True
    channel._client.im.v1.message.create.return_value = create_resp

    await channel.send(
        OutboundMessage(
            channel="feishu",
            chat_id="oc_abc",
            content="thinking...",
            metadata={"message_id": "om_001", "_progress": True},
        )
    )

    channel._client.im.v1.message.create.assert_called_once()
    channel._client.im.v1.message.reply.assert_not_called()


@pytest.mark.asyncio
async def test_send_fallback_to_create_when_reply_fails() -> None:
    channel = _make_feishu_channel(reply_to_message=True)

    reply_resp = MagicMock()
    reply_resp.success.return_value = False
    reply_resp.code = 400
    reply_resp.msg = "error"
    reply_resp.get_log_id.return_value = "log_x"
    channel._client.im.v1.message.reply.return_value = reply_resp

    create_resp = MagicMock()
    create_resp.success.return_value = True
    channel._client.im.v1.message.create.return_value = create_resp

    await channel.send(
        OutboundMessage(
            channel="feishu",
            chat_id="oc_abc",
            content="hello",
            metadata={"message_id": "om_001"},
        )
    )

    # reply attempted first, then falls back to create
    channel._client.im.v1.message.reply.assert_called_once()
    channel._client.im.v1.message.create.assert_called_once()


@pytest.mark.asyncio
async def test_send_raises_when_create_api_does_not_deliver() -> None:
    channel = _make_feishu_channel()

    with patch.object(channel, "_send_message_sync", return_value=None):
        with pytest.raises(RuntimeError, match="message was not delivered"):
            await channel.send(
                OutboundMessage(
                    channel="feishu",
                    chat_id="oc_abc",
                    content="hello",
                    metadata={},
                )
            )


@pytest.mark.asyncio
async def test_send_replies_every_part_in_topic_thread() -> None:
    channel = _make_feishu_channel(reply_to_message=False)

    reply_calls: list[tuple[str, str, str]] = []
    create_calls: list[tuple[str, str, str, str]] = []

    def _record_reply(parent_message_id: str, msg_type: str, content: str) -> bool:
        reply_calls.append((parent_message_id, msg_type, content))
        return True

    def _record_create(receive_id_type: str, receive_id: str, msg_type: str, content: str) -> str:
        create_calls.append((receive_id_type, receive_id, msg_type, content))
        return "om_created"

    content = "\n\n".join(
        [
            "| A |\n| --- |\n| 1 |",
            "| B |\n| --- |\n| 2 |",
        ]
    )

    with (
        patch.object(channel, "_reply_message_sync", side_effect=_record_reply),
        patch.object(channel, "_send_message_sync", side_effect=_record_create),
    ):
        await channel.send(
            OutboundMessage(
                channel="feishu",
                chat_id="oc_abc",
                content=content,
                metadata={
                    "message_id": "om_child",
                    "root_id": "om_root",
                    "thread_id": "omt_topic",
                },
            )
        )

    assert len(reply_calls) == 2
    assert {parent for parent, _, _ in reply_calls} == {"om_root"}
    assert [msg_type for _, msg_type, _ in reply_calls] == ["interactive", "interactive"]
    assert create_calls == []


# ---------------------------------------------------------------------------
# _on_message — parent_id / root_id metadata tests
# ---------------------------------------------------------------------------


async def test_voice_checks_open_id_before_reaction_download_and_transcription(tmp_path) -> None:
    channel = _make_feishu_channel()
    channel.config.allow_from = ["ou_alice"]
    event = _make_feishu_event(msg_type="audio", sender_open_id="ou_other", parent_id="om_parent")
    channel._add_reaction = AsyncMock()
    audio = tmp_path / "audio.opus"
    channel._download_and_save_media = AsyncMock(return_value=(str(audio), "[audio]"))
    channel.transcribe_audio = AsyncMock(return_value="hello")

    await channel._on_message(event)

    assert not channel._processed_message_ids
    assert channel.bus.inbound_size == 0
    channel._add_reaction.assert_not_awaited()
    channel._download_and_save_media.assert_not_awaited()
    channel.transcribe_audio.assert_not_awaited()
    channel._client.im.v1.message.get.assert_not_called()

    event.event.sender.sender_id.open_id = "ou_alice"
    event.event.message.parent_id = None
    await channel._on_message(event)
    message = channel.bus.inbound.get_nowait()
    assert (message.sender_id, message.media, message.content) == (
        "ou_alice",
        [str(audio)],
        "[transcription: hello]",
    )


@pytest.mark.asyncio
async def test_on_message_captures_parent_and_root_id_in_metadata() -> None:
    channel = _make_feishu_channel()
    channel._processed_message_ids.clear()
    channel._client.im.v1.message.react.return_value = MagicMock(success=lambda: True)

    captured = []

    async def _capture(**kwargs):
        captured.append(kwargs)

    channel._handle_message = _capture

    with patch.object(channel, "_add_reaction", return_value=None):
        await channel._on_message(
            _make_feishu_event(
                parent_id="om_parent",
                root_id="om_root",
            )
        )

    assert len(captured) == 1
    meta = captured[0]["metadata"]
    assert meta["parent_id"] == "om_parent"
    assert meta["root_id"] == "om_root"
    assert meta["message_id"] == "om_001"


@pytest.mark.asyncio
async def test_on_message_parent_and_root_id_none_when_absent() -> None:
    channel = _make_feishu_channel()
    channel._processed_message_ids.clear()

    captured = []

    async def _capture(**kwargs):
        captured.append(kwargs)

    channel._handle_message = _capture

    with patch.object(channel, "_add_reaction", return_value=None):
        await channel._on_message(_make_feishu_event())

    assert len(captured) == 1
    meta = captured[0]["metadata"]
    assert meta["parent_id"] is None
    assert meta["root_id"] is None


@pytest.mark.asyncio
async def test_on_message_prepends_reply_context_when_parent_id_present() -> None:
    channel = _make_feishu_channel()
    channel._processed_message_ids.clear()
    channel._client.im.v1.message.get.return_value = _make_get_message_response("original question")

    captured = []

    async def _capture(**kwargs):
        captured.append(kwargs)

    channel._handle_message = _capture

    with patch.object(channel, "_add_reaction", return_value=None):
        await channel._on_message(
            _make_feishu_event(
                content='{"text": "my answer"}',
                parent_id="om_parent",
            )
        )

    assert len(captured) == 1
    content = captured[0]["content"]
    assert content.startswith("[Reply to: original question]")
    assert "my answer" in content


@pytest.mark.asyncio
async def test_on_message_no_extra_api_call_when_no_parent_id() -> None:
    channel = _make_feishu_channel()
    channel._processed_message_ids.clear()

    captured = []

    async def _capture(**kwargs):
        captured.append(kwargs)

    channel._handle_message = _capture

    with patch.object(channel, "_add_reaction", return_value=None):
        await channel._on_message(_make_feishu_event())

    channel._client.im.v1.message.get.assert_not_called()
    assert len(captured) == 1


@pytest.mark.parametrize("delivered", [True, False])
async def test_proactive_thread_reply_uses_saved_parent_without_room_fallback(delivered):
    from hahobot.session.origin import TurnOrigin

    channel = _make_feishu_channel(reply_to_message=True)
    api = channel._client.im.v1.message
    api.reply.return_value.success.return_value = delivered
    origin = TurnOrigin(
        "feishu:topic",
        "feishu",
        "oc_room",
        "Aria",
        "zh",
        "group",
        thread="omt_topic",
        thread_parent="om_saved_root",
    )
    msg = TurnOrigin.from_dict(origin.to_dict()).outbound(OutboundMessage("cli", "direct", "hello"))
    if delivered:
        await channel.send(msg)
    else:
        with pytest.raises(RuntimeError, match="thread reply was not delivered"):
            await channel.send(msg)
    request = api.reply.call_args.args[0]
    assert request.message_id == "om_saved_root"
    assert request.request_body.reply_in_thread is True
    api.create.assert_not_called()
