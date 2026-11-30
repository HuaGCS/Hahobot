"""Tests for WhatsApp channel outbound media support."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.whatsapp import (
    WhatsAppChannel,
    _ensure_bridge_setup,
    _load_or_create_bridge_token,
)


def test_bridge_attachment_storage_and_read_boundaries(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("WhatsApp bridge requires Node.js")
    here = Path(__file__).parent
    bridge = here.parents[1] / "bridge"
    supports_typescript = subprocess.check_output(
        [node, "-p", "Boolean(process.features.typescript)"], text=True
    ).strip()
    if supports_typescript == "true":
        module = bridge / "src" / "media.ts"
    else:
        module = bridge / "dist" / "media.js"
        if not module.exists():
            pytest.skip("Build the WhatsApp bridge to test it on this Node.js version")
    subprocess.run(
        [node, str(here / "whatsapp_bridge_media.mjs"), str(module), str(tmp_path)], check=True
    )


def _make_channel(workspace=None) -> WhatsAppChannel:
    bus = MagicMock()
    ch = WhatsAppChannel({"enabled": True}, bus)
    ch._ws = AsyncMock()
    ch._connected = True
    ch._workspace = workspace
    return ch


async def test_saturated_whatsapp_group_keeps_reading_and_deduplicates_busy_notice():
    bus = MessageBus(inbound_maxsize=1)
    channel = WhatsAppChannel({"allowFrom": ["123"], "groupPolicy": "open"}, bus)
    message = {
        "type": "message",
        "sender": "group@g.us",
        "participant": "123@s.whatsapp.net",
    }
    async with asyncio.timeout(1):
        for message_id, content in (("a", "one"), ("b", "two"), ("b", "two"), ("c", "/stop")):
            await channel._handle_bridge_message(
                json.dumps({**message, "id": message_id, "content": content})
            )
        notice = await bus.consume_outbound()
        assert notice.chat_id == "group@g.us" and notice.reply_to == "b"
        assert bus.outbound.empty()
        assert (await bus.consume_inbound()).content == "one"
        assert (await bus.consume_inbound()).is_stop


@pytest.mark.asyncio
async def test_send_text_only():
    ch = _make_channel()
    msg = OutboundMessage(channel="whatsapp", chat_id="123@s.whatsapp.net", content="hello")

    await ch.send(msg)

    ch._ws.send.assert_called_once()
    payload = json.loads(ch._ws.send.call_args[0][0])
    assert payload["type"] == "send"
    assert payload["text"] == "hello"


@pytest.mark.asyncio
async def test_send_media_dispatches_send_media_command(tmp_path):
    ch = _make_channel(tmp_path)
    path = tmp_path / "out" / "photo.jpg"
    path.parent.mkdir()
    path.write_bytes(b"allowed")
    msg = OutboundMessage(
        channel="whatsapp",
        chat_id="123@s.whatsapp.net",
        content="check this out",
        media=["out/photo.jpg"],
    )

    await ch.send(msg)

    assert ch._ws.send.call_count == 2
    text_payload = json.loads(ch._ws.send.call_args_list[0][0][0])
    media_payload = json.loads(ch._ws.send.call_args_list[1][0][0])

    assert text_payload["type"] == "send"
    assert text_payload["text"] == "check this out"

    assert media_payload["type"] == "send_media"
    assert media_payload["filePath"] == str(path)
    assert media_payload["mimetype"] == "image/jpeg"
    assert media_payload["fileName"] == "photo.jpg"


@pytest.mark.asyncio
async def test_send_media_only_no_text(tmp_path):
    ch = _make_channel(tmp_path)
    path = tmp_path / "out" / "doc.pdf"
    path.parent.mkdir()
    path.write_bytes(b"allowed")
    msg = OutboundMessage(
        channel="whatsapp",
        chat_id="123@s.whatsapp.net",
        content="",
        media=[str(path)],
    )

    await ch.send(msg)

    ch._ws.send.assert_called_once()
    payload = json.loads(ch._ws.send.call_args[0][0])
    assert payload["type"] == "send_media"
    assert payload["mimetype"] == "application/pdf"


@pytest.mark.asyncio
async def test_send_multiple_media(tmp_path):
    ch = _make_channel(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    for name in ["a.png", "b.mp4"]:
        (out / name).write_bytes(b"allowed")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"private")
    (out / "link.txt").symlink_to(outside)
    msg = OutboundMessage(
        channel="whatsapp",
        chat_id="123@s.whatsapp.net",
        content="",
        media=[str(out / "a.png"), str(outside), str(out / "link.txt"), str(out / "b.mp4")],
    )

    await ch.send(msg)

    assert ch._ws.send.call_count == 2
    p1 = json.loads(ch._ws.send.call_args_list[0][0][0])
    p2 = json.loads(ch._ws.send.call_args_list[1][0][0])
    assert p1["mimetype"] == "image/png"
    assert p2["mimetype"] == "video/mp4"
    assert [p1["filePath"], p2["filePath"]] == [str(out / "a.png"), str(out / "b.mp4")]


@pytest.mark.asyncio
async def test_send_when_disconnected_raises_retryable_error():
    ch = _make_channel()
    ch._connected = False

    msg = OutboundMessage(
        channel="whatsapp",
        chat_id="123@s.whatsapp.net",
        content="hello",
        media=["/tmp/x.jpg"],
    )
    with pytest.raises(RuntimeError, match="not connected"):
        await ch.send(msg)

    ch._ws.send.assert_not_called()


@pytest.mark.asyncio
async def test_group_policy_mention_skips_unmentioned_group_message():
    ch = WhatsAppChannel(
        {"enabled": True, "groupPolicy": "mention", "allowFrom": ["user"]}, MagicMock()
    )
    ch._handle_message = AsyncMock()

    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "m1",
                "sender": "12345@g.us",
                "participant": "user@s.whatsapp.net",
                "content": "hello group",
                "timestamp": 1,
                "isGroup": True,
                "wasMentioned": False,
            }
        )
    )

    ch._handle_message.assert_not_called()


@pytest.mark.asyncio
async def test_group_policy_mention_accepts_mentioned_group_message():
    ch = WhatsAppChannel(
        {"enabled": True, "groupPolicy": "mention", "allowFrom": ["user"]}, MagicMock()
    )
    ch._handle_message = AsyncMock()

    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "m1",
                "sender": "12345@g.us",
                "participant": "user@s.whatsapp.net",
                "content": "hello @bot",
                "timestamp": 1,
                "isGroup": True,
                "wasMentioned": True,
            }
        )
    )

    ch._handle_message.assert_awaited_once()
    kwargs = ch._handle_message.await_args.kwargs
    assert kwargs["chat_id"] == "12345@g.us"
    assert kwargs["sender_id"] == "user"


@pytest.mark.asyncio
async def test_sender_id_prefers_phone_jid_over_lid():
    """sender_id should resolve to phone number when @s.whatsapp.net JID is present."""
    ch = WhatsAppChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    ch._handle_message = AsyncMock()

    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "lid1",
                "sender": "ABC123@lid.whatsapp.net",
                "pn": "5551234@s.whatsapp.net",
                "content": "hi",
                "timestamp": 1,
            }
        )
    )

    kwargs = ch._handle_message.await_args.kwargs
    assert kwargs["sender_id"] == "5551234"


@pytest.mark.asyncio
async def test_lid_to_phone_cache_resolves_lid_only_messages():
    """When only LID is present, a cached LID→phone mapping should be used."""
    ch = WhatsAppChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    ch._handle_message = AsyncMock()

    # First message: both phone and LID → builds cache
    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "c1",
                "sender": "LID99@lid.whatsapp.net",
                "pn": "5559999@s.whatsapp.net",
                "content": "first",
                "timestamp": 1,
            }
        )
    )
    # Second message: only LID, no phone
    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "c2",
                "sender": "LID99@lid.whatsapp.net",
                "pn": "",
                "content": "second",
                "timestamp": 2,
            }
        )
    )

    second_kwargs = ch._handle_message.await_args_list[1].kwargs
    assert second_kwargs["sender_id"] == "5559999"


@pytest.mark.asyncio
async def test_voice_message_transcription_uses_media_path():
    """Voice messages are transcribed when media path is available."""
    ch = WhatsAppChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    ch.transcription_provider = "openai"
    ch.transcription_api_key = "sk-test"
    ch._handle_message = AsyncMock()
    ch.transcribe_audio = AsyncMock(return_value="Hello world")

    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "v1",
                "sender": "12345@s.whatsapp.net",
                "pn": "",
                "content": "[Voice Message]",
                "timestamp": 1,
                "media": ["/tmp/voice.ogg"],
            }
        )
    )

    ch.transcribe_audio.assert_awaited_once_with("/tmp/voice.ogg")
    kwargs = ch._handle_message.await_args.kwargs
    assert kwargs["content"].startswith("Hello world")


@pytest.mark.asyncio
async def test_voice_message_no_media_shows_not_available():
    """Voice messages without media produce a fallback placeholder."""
    ch = WhatsAppChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    ch._handle_message = AsyncMock()

    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "id": "v2",
                "sender": "12345@s.whatsapp.net",
                "pn": "",
                "content": "[Voice Message]",
                "timestamp": 1,
            }
        )
    )

    kwargs = ch._handle_message.await_args.kwargs
    assert kwargs["content"] == "[Voice Message: Audio not available]"


@pytest.mark.parametrize(
    ("allow_from", "participant", "alternate"),
    [
        (["group"], "44@lid", "55@s.whatsapp.net"),
        (["group"], None, None),
        (["*"], None, None),
        (["*"], "group@g.us", None),
        (["*"], "44", None),
    ],
)
async def test_group_requires_authorized_participant_before_transcription(
    allow_from, participant, alternate
):
    ch = WhatsAppChannel({"allowFrom": allow_from}, MagicMock())
    ch._handle_message = AsyncMock()
    ch.transcribe_audio = AsyncMock()
    await ch._handle_bridge_message(
        json.dumps(
            {
                "type": "message",
                "sender": "group@g.us",
                "pn": "group@s.whatsapp.net",
                "participant": participant,
                "participantAlt": alternate,
                "wasMentioned": True,
                "content": "[Voice Message]",
                "media": ["/tmp/voice.ogg"],
            }
        )
    )
    ch._handle_message.assert_not_called()
    ch.transcribe_audio.assert_not_called()
    assert not ch._lid_to_phone


async def test_group_voice_uses_member_phone_and_replies_to_group_once():
    ch = WhatsAppChannel({"allowFrom": ["55"]}, MagicMock())
    ch._handle_message = AsyncMock()
    ch.transcribe_audio = AsyncMock(return_value="voice text")
    data = {
        "type": "message",
        "sender": "group@g.us",
        "participant": "44:2@lid",
        "participantAlt": "55:1@s.whatsapp.net",
        "id": "voice",
        "wasMentioned": True,
        "content": "[Voice Message]",
        "media": ["/tmp/voice.ogg"],
    }
    await ch._handle_bridge_message(json.dumps(data))
    await ch._handle_bridge_message(json.dumps(data))
    ch.transcribe_audio.assert_awaited_once_with("/tmp/voice.ogg")
    args = ch._handle_message.await_args.kwargs
    assert (args["sender_id"], args["chat_id"]) == ("55", "group@g.us")
    assert args["content"].startswith("voice text")
    assert args["metadata"]["is_group"] is True

    del data["participantAlt"]
    data.update(id="next", content="message", media=[])
    await ch._handle_bridge_message(json.dumps(data))
    assert ch._handle_message.await_count == 2
    assert ch._handle_message.await_args.kwargs["sender_id"] == "55"


def test_load_or_create_bridge_token_persists_generated_secret(tmp_path):
    token_path = tmp_path / "whatsapp-auth" / "bridge-token"

    first = _load_or_create_bridge_token(token_path)
    second = _load_or_create_bridge_token(token_path)

    assert first == second
    assert token_path.read_text(encoding="utf-8") == first
    assert len(first) >= 32
    if os.name != "nt":
        assert token_path.stat().st_mode & 0o777 == 0o600


def test_configured_bridge_token_skips_local_token_file(monkeypatch, tmp_path):
    token_path = tmp_path / "whatsapp-auth" / "bridge-token"
    monkeypatch.setattr("hahobot.channels.whatsapp._bridge_token_path", lambda: token_path)
    ch = WhatsAppChannel({"enabled": True, "bridgeToken": "manual-secret"}, MagicMock())

    assert ch._effective_bridge_token() == "manual-secret"
    assert not token_path.exists()


@pytest.mark.parametrize("stale_marker", [False, True])
def test_login_retries_incomplete_bridge_participant_upgrade(monkeypatch, tmp_path, stale_marker):
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("index.js", "server.js", "whatsapp.js"):
        (dist / name).write_text("// old bridge")
    (dist / ".media-policy-v1-ready").touch()
    ready = dist / ".participant-auth-v2-ready"
    if stale_marker:
        ready.touch()
    else:
        (dist / "media.js").write_text("// complete previous-generation bridge")
    local_note = tmp_path / "local-note"
    local_note.write_text("keep")
    monkeypatch.setattr("hahobot.config.paths.get_bridge_install_dir", lambda: tmp_path)
    monkeypatch.setattr("hahobot.channels.whatsapp.shutil.which", lambda _: "/test/npm")
    builds = 0

    def fake_run(cmd, **kwargs):
        nonlocal builds
        if cmd[1:] == ["run", "build"]:
            builds += 1
            (dist / "media.js").write_text("// compiler output")
            if builds == 1:
                raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr("hahobot.channels.whatsapp.subprocess.run", fake_run)

    with pytest.raises(subprocess.CalledProcessError):
        _ensure_bridge_setup()
    assert not ready.exists()
    assert (dist / "media.js").is_file()
    assert _ensure_bridge_setup() == tmp_path
    assert ready.is_file()
    assert _ensure_bridge_setup() == tmp_path
    assert builds == 2
    assert (tmp_path / "src" / "media.ts").is_file()
    assert local_note.read_text() == "keep"


def test_cli_login_uses_configured_delivery_workspace(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from hahobot.cli.commands import app
    from hahobot.config.schema import Config

    config = Config()
    config.agents.defaults.workspace = str(tmp_path)
    seen = []

    async def fake_login(channel, force=False):
        seen.extend(channel.outbound_media_roots)
        return True

    monkeypatch.setattr("hahobot.config.loader.load_config", lambda _: config)
    monkeypatch.setattr(
        "hahobot.channels.registry.discover_all", lambda: {"whatsapp": WhatsAppChannel}
    )
    monkeypatch.setattr(WhatsAppChannel, "login", fake_login)
    result = CliRunner().invoke(app, ["channels", "login", "whatsapp"])
    assert result.exit_code == 0, result.exception
    assert seen == [tmp_path / "out"]


@pytest.mark.asyncio
async def test_login_exports_effective_bridge_token(monkeypatch, tmp_path):
    token_path = tmp_path / "whatsapp-auth" / "bridge-token"
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()
    calls = []

    monkeypatch.setattr("hahobot.channels.whatsapp._bridge_token_path", lambda: token_path)
    monkeypatch.setattr("hahobot.channels.whatsapp._ensure_bridge_setup", lambda: bridge_dir)
    monkeypatch.setattr("hahobot.channels.whatsapp.shutil.which", lambda _: "/usr/bin/npm")

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return MagicMock()

    monkeypatch.setattr("hahobot.channels.whatsapp.subprocess.run", fake_run)
    ch = WhatsAppChannel({"enabled": True}, MagicMock())
    ch._workspace = tmp_path / "custom-workspace"

    assert await ch.login() is True
    assert len(calls) == 1

    _, kwargs = calls[0]
    assert kwargs["cwd"] == bridge_dir
    assert kwargs["env"]["AUTH_DIR"] == str(token_path.parent)
    assert kwargs["env"]["BRIDGE_TOKEN"] == token_path.read_text(encoding="utf-8")
    assert json.loads(kwargs["env"]["BRIDGE_MEDIA_ROOTS"]) == [str(ch._workspace / "out")]


@pytest.mark.asyncio
async def test_start_sends_auth_message_with_generated_token(monkeypatch, tmp_path):
    token_path = tmp_path / "whatsapp-auth" / "bridge-token"
    sent_messages: list[str] = []

    class FakeWS:
        def __init__(self) -> None:
            self.close = AsyncMock()

        async def send(self, message: str) -> None:
            sent_messages.append(message)
            ch._running = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class FakeConnect:
        def __init__(self, ws):
            self.ws = ws

        async def __aenter__(self):
            return self.ws

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr("hahobot.channels.whatsapp._bridge_token_path", lambda: token_path)
    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda url: FakeConnect(FakeWS())),
    )

    ch = WhatsAppChannel({"enabled": True, "bridgeUrl": "ws://localhost:3001"}, MagicMock())
    await ch.start()

    assert sent_messages == [
        json.dumps({"type": "auth", "token": token_path.read_text(encoding="utf-8")})
    ]
