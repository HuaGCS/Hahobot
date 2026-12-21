import asyncio
import logging
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

# Check optional Telegram dependencies before running tests
try:
    import telegram  # noqa: F401
except ImportError:
    pytest.skip(
        "Telegram dependencies not installed (python-telegram-bot)", allow_module_level=True
    )

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.manager import ChannelManager
from hahobot.channels.telegram import (
    APP_RESTART_SEND_WAIT_SECONDS,
    POLL_STALE_SECONDS,
    TEARDOWN_STEP_TIMEOUT_SECONDS,
    TELEGRAM_HTML_MAX_LEN,
    TELEGRAM_REPLY_CONTEXT_MAX_LEN,
    TelegramChannel,
    _LivenessTrackedRequest,
    _markdown_to_telegram_html,
    _StreamBuf,
)
from hahobot.config.schema import Config, TelegramConfig


class _FakeHTTPXRequest:
    instances: list["_FakeHTTPXRequest"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.read_timeout = kwargs.get("read_timeout")
        self.initialize_calls = 0
        self.shutdown_calls = 0
        self.__class__.instances.append(self)

    async def initialize(self) -> None:
        self.initialize_calls += 1

    async def shutdown(self) -> None:
        self.shutdown_calls += 1

    async def do_request(self, *args, **kwargs):
        return 200, b"{}"

    @classmethod
    def clear(cls) -> None:
        cls.instances.clear()


class _FakeUpdater:
    def __init__(self, on_start_polling) -> None:
        self._on_start_polling = on_start_polling
        self.start_polling_kwargs = None
        self.stop_calls = 0

    async def start_polling(self, **kwargs) -> None:
        self.start_polling_kwargs = kwargs
        self._on_start_polling()

    async def stop(self) -> None:
        self.stop_calls += 1


class _FakeBot:
    def __init__(self) -> None:
        self.sent_messages: list[dict] = []
        self.sent_media: list[dict] = []
        self.get_me_calls = 0
        self.command_calls: list[tuple[list, str | None]] = []
        self.shutdown_calls = 0

    async def get_me(self):
        self.get_me_calls += 1
        return SimpleNamespace(id=999, username="hahobot_test")

    async def set_my_commands(self, commands, language_code=None) -> None:
        self.commands = commands
        self.command_calls.append((commands, language_code))

    async def shutdown(self) -> None:
        self.shutdown_calls += 1

    async def send_message(self, **kwargs):
        self.sent_messages.append(kwargs)
        return SimpleNamespace(message_id=len(self.sent_messages))

    async def send_photo(self, **kwargs) -> None:
        self.sent_media.append({"kind": "photo", **kwargs})

    async def send_voice(self, **kwargs) -> None:
        self.sent_media.append({"kind": "voice", **kwargs})

    async def send_audio(self, **kwargs) -> None:
        self.sent_media.append({"kind": "audio", **kwargs})

    async def send_document(self, **kwargs) -> None:
        self.sent_media.append({"kind": "document", **kwargs})

    async def send_chat_action(self, **kwargs) -> None:
        pass

    async def get_file(self, file_id: str):
        """Return a fake file that 'downloads' to a path (for reply-to-media tests)."""

        async def _fake_download(path) -> None:
            pass

        return SimpleNamespace(download_to_drive=_fake_download)


class _FakeApp:
    def __init__(self, on_start_polling) -> None:
        self.bot = _FakeBot()
        self.updater = _FakeUpdater(on_start_polling)
        self.handlers = []
        self.error_handlers = []
        self.initialize_calls = 0
        self.start_calls = 0
        self.stop_calls = 0
        self.shutdown_calls = 0

    def add_error_handler(self, handler) -> None:
        self.error_handlers.append(handler)

    def add_handler(self, handler) -> None:
        self.handlers.append(handler)

    async def initialize(self) -> None:
        self.initialize_calls += 1

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1

    async def shutdown(self) -> None:
        self.shutdown_calls += 1


class _FakeBuilder:
    def __init__(self, app: _FakeApp) -> None:
        self.app = app
        self.token_value = None
        self.request_value = None
        self.get_updates_request_value = None

    def token(self, token: str):
        self.token_value = token
        return self

    def request(self, request):
        self.request_value = request
        return self

    def get_updates_request(self, request):
        self.get_updates_request_value = request
        return self

    def proxy(self, _proxy):
        raise AssertionError("builder.proxy should not be called when request is set")

    def get_updates_proxy(self, _proxy):
        raise AssertionError("builder.get_updates_proxy should not be called when request is set")

    def build(self):
        return self.app


def _set_ready_app(channel: TelegramChannel, app: _FakeApp | None = None) -> _FakeApp:
    app = app or _FakeApp(lambda: None)
    channel._app = app
    channel._app_ready.set()
    return app


@pytest.mark.asyncio
async def test_send_raises_when_bot_is_not_running() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )

    with pytest.raises(RuntimeError, match="bot is not running"):
        await channel.send(OutboundMessage(channel="telegram", chat_id="123", content="hello"))


def _make_telegram_update(
    *,
    chat_type: str = "group",
    text: str | None = None,
    caption: str | None = None,
    entities=None,
    caption_entities=None,
    reply_to_message=None,
    location=None,
):
    user = SimpleNamespace(id=12345, username="alice", first_name="Alice")
    message = SimpleNamespace(
        chat=SimpleNamespace(type=chat_type, is_forum=False),
        chat_id=-100123,
        text=text,
        caption=caption,
        entities=entities or [],
        caption_entities=caption_entities or [],
        reply_to_message=reply_to_message,
        photo=None,
        voice=None,
        audio=None,
        document=None,
        location=location,
        media_group_id=None,
        message_thread_id=None,
        message_id=1,
    )
    return SimpleNamespace(message=message, effective_user=user)


async def test_denied_sender_has_no_media_command_or_callback_side_effects() -> None:
    channel = TelegramChannel(TelegramConfig(allow_from=["bob"]), MessageBus())
    app = _set_ready_app(channel)
    app.bot.get_file = AsyncMock()
    channel.transcribe_audio = AsyncMock()
    channel._add_reaction = AsyncMock()
    update = _make_telegram_update(chat_type="private", text="/help")
    update.message.voice = SimpleNamespace(file_id="sample")
    update.message.message_thread_id = 7
    update.message.reply_text = AsyncMock()
    update.message.edit_reply_markup = AsyncMock()
    update.callback_query = SimpleNamespace(
        message=update.message, data="yes", id="one", answer=AsyncMock()
    )
    for handler in (
        channel._on_message,
        channel._on_start,
        channel._on_help,
        channel._forward_command,
        channel._on_callback_query,
    ):
        await handler(update, None)

    app.bot.get_file.assert_not_awaited()
    channel.transcribe_audio.assert_not_awaited()
    channel._add_reaction.assert_not_awaited()
    update.message.reply_text.assert_not_awaited()
    update.message.edit_reply_markup.assert_not_awaited()
    update.callback_query.answer.assert_not_awaited()
    assert channel.bus.inbound_size == 0
    assert not channel._message_threads and not channel._chat_ids and not channel._typing_tasks


async def test_typing_starts_after_successful_dispatch_and_expires_without_reply(monkeypatch):
    channel = TelegramChannel(TelegramConfig(allow_from=["alice"]), MessageBus())
    app = _set_ready_app(channel)
    app.bot.send_chat_action = AsyncMock()
    update = _make_telegram_update(chat_type="private", text="hello")
    publish = channel.bus.publish_inbound
    channel.bus.publish_inbound = AsyncMock(side_effect=RuntimeError("queue failed"))
    with pytest.raises(RuntimeError, match="queue failed"):
        await channel._on_message(update, None)
    assert not channel._typing_tasks

    channel.bus.publish_inbound = publish
    monkeypatch.setattr("hahobot.channels.telegram.TYPING_MAX_SECONDS", 0)
    await channel._on_message(update, None)
    assert channel.bus.inbound.get_nowait().sender_id == "12345|alice"
    await asyncio.wait_for(channel._typing_tasks[str(update.message.chat_id)], timeout=1)
    app.bot.send_chat_action.assert_awaited_once()
    assert not channel._typing_tasks


async def test_buffered_album_rechecks_acl_before_forwarding_or_typing() -> None:
    channel = TelegramChannel(TelegramConfig(allow_from=["alice"]), MessageBus())
    _set_ready_app(channel)
    channel._add_reaction = AsyncMock()
    update = _make_telegram_update(chat_type="private", caption="album")
    update.message.media_group_id = "album"
    await channel._on_message(update, None)
    channel.config.allow_from = ["bob"]
    await asyncio.gather(*channel._media_group_tasks.values())
    channel._add_reaction.assert_not_awaited()
    assert channel.bus.inbound_size == 0
    assert not channel._media_group_tasks and not channel._media_group_buffers
    assert not channel._typing_tasks


@pytest.mark.parametrize("album", [False, True])
async def test_ack_only_after_successful_admission(album):
    bus = MessageBus(inbound_maxsize=1)
    channel = TelegramChannel(TelegramConfig(allow_from=["alice"]), bus)
    _set_ready_app(channel)
    channel._start_typing = Mock()
    acks = []

    async def ack(_chat_id, message_id, _emoji):
        assert bus.inbound_size == 1
        acks.append(message_id)

    channel._add_reaction = ack
    for msg_id in (1, 2):
        update = _make_telegram_update(chat_type="private", text="hello")
        update.message.message_id = msg_id
        if album:
            update.message.media_group_id = str(msg_id)
        await channel._on_message(update, None)
        await asyncio.gather(*channel._media_group_tasks.values())
    assert acks == [1]
    channel._start_typing.assert_called_once()
    notice = bus.outbound.get_nowait()
    channel._stop_typing = Mock()
    channel._remove_reaction = AsyncMock()
    await channel.send(notice)
    channel._stop_typing.assert_not_called()
    channel._remove_reaction.assert_not_awaited()


async def test_send_only_uploads_permitted_local_file_and_preserves_caption(tmp_path) -> None:
    channel = TelegramChannel(TelegramConfig(allow_from=["alice"]), MessageBus())
    app = _set_ready_app(channel)
    channel._workspace = tmp_path
    (tmp_path / "out").mkdir()
    inside = tmp_path / "out" / "note.txt"
    inside.write_text("note")
    outside = tmp_path / "draft.txt"
    outside.write_text("draft")

    await channel.send(
        OutboundMessage(
            channel="telegram", chat_id="123", content="hello", media=[str(outside), str(inside)]
        )
    )

    assert [part["document"].name for part in app.bot.sent_media] == [str(inside)]
    assert [part["text"] for part in app.bot.sent_messages] == [
        "[Failed to send: draft.txt]",
        "hello",
    ]


@pytest.mark.asyncio
async def test_start_creates_separate_pools_with_proxy(monkeypatch) -> None:
    _FakeHTTPXRequest.clear()
    config = TelegramConfig(
        enabled=True,
        token="123:abc",
        allow_from=["*"],
        proxy="http://127.0.0.1:7890",
    )
    bus = MessageBus()
    channel = TelegramChannel(config, bus)
    app = _FakeApp(lambda: setattr(channel, "_running", False))
    builder = _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: builder),
    )

    await channel.start()

    assert len(_FakeHTTPXRequest.instances) == 2
    api_req, poll_req = _FakeHTTPXRequest.instances
    assert api_req.kwargs["proxy"] == config.proxy
    assert poll_req.kwargs["proxy"] == config.proxy
    assert api_req.kwargs["connection_pool_size"] == 32
    assert poll_req.kwargs["connection_pool_size"] == 4
    assert builder.request_value is api_req
    assert isinstance(builder.get_updates_request_value, _LivenessTrackedRequest)
    assert builder.get_updates_request_value.inner is poll_req
    assert callable(app.updater.start_polling_kwargs["error_callback"])
    assert any(cmd.command == "status" for cmd in app.bot.commands)
    assert any(cmd.command == "dream" for cmd in app.bot.commands)
    # /dream-log and /dream-restore folded into /dream subcommands;
    # the legacy menu entries are intentionally hidden.
    assert not any(cmd.command == "dream_log" for cmd in app.bot.commands)
    assert not any(cmd.command == "dream_restore" for cmd in app.bot.commands)
    assert any(cmd.command == "update" for cmd in app.bot.commands)
    assert any(cmd.command == "stchar" for cmd in app.bot.commands)
    assert any(cmd.command == "preset" for cmd in app.bot.commands)
    assert any(cmd.command == "scene" for cmd in app.bot.commands)


@pytest.mark.asyncio
async def test_start_respects_custom_pool_config(monkeypatch) -> None:
    _FakeHTTPXRequest.clear()
    config = TelegramConfig(
        enabled=True,
        token="123:abc",
        allow_from=["*"],
        connection_pool_size=32,
        pool_timeout=10.0,
    )
    bus = MessageBus()
    channel = TelegramChannel(config, bus)
    app = _FakeApp(lambda: setattr(channel, "_running", False))
    builder = _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: builder),
    )

    await channel.start()

    api_req = _FakeHTTPXRequest.instances[0]
    poll_req = _FakeHTTPXRequest.instances[1]
    assert api_req.kwargs["connection_pool_size"] == 32
    assert api_req.kwargs["pool_timeout"] == 10.0
    assert poll_req.kwargs["pool_timeout"] == 10.0


@pytest.mark.asyncio
async def test_start_enables_callback_updates_for_inline_keyboards(monkeypatch) -> None:
    _FakeHTTPXRequest.clear()
    config = TelegramConfig(
        enabled=True,
        token="123:abc",
        allow_from=["*"],
        inline_keyboards=True,
    )
    bus = MessageBus()
    channel = TelegramChannel(config, bus)
    app = _FakeApp(lambda: setattr(channel, "_running", False))
    builder = _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: builder),
    )

    await channel.start()

    assert app.updater.start_polling_kwargs["allowed_updates"] == ["message", "callback_query"]


@pytest.mark.asyncio
async def test_liveness_tracked_request_stamps_completed_round_trip() -> None:
    _FakeHTTPXRequest.clear()
    inner = _FakeHTTPXRequest(read_timeout=5.0)
    stamps: list[int] = []
    wrapped = _LivenessTrackedRequest(inner, lambda: stamps.append(1))

    await wrapped.initialize()
    assert await wrapped.do_request(url="https://example.org", method="POST") == (200, b"{}")
    await wrapped.shutdown()

    assert wrapped.read_timeout == 5.0
    assert stamps == [1]
    assert inner.initialize_calls == 1
    assert inner.shutdown_calls == 1


@pytest.mark.asyncio
async def test_stalled_polling_rebuilds_pools_menu_and_preserves_streams(monkeypatch) -> None:
    from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY

    _FakeHTTPXRequest.clear()
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
        command_capabilities={SHARED_MEMORY_BACKFILL_CAPABILITY},
    )
    buffered = _StreamBuf(text="partial", message_id=7)
    channel._stream_bufs[("123", "stream-1", None)] = buffered
    apps: list[_FakeApp] = []

    def on_start_polling() -> None:
        if len(apps) >= 2:
            channel._running = False

    def make_builder():
        app = _FakeApp(on_start_polling)
        apps.append(app)
        return _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=make_builder),
    )
    monkeypatch.setattr("hahobot.channels.telegram.POLL_STALE_SECONDS", -1.0)
    monkeypatch.setattr("hahobot.channels.telegram.POLL_WATCH_INTERVAL", 0.0)

    await channel.start()

    assert POLL_STALE_SECONDS == 120.0
    assert len(apps) == 2
    assert len(_FakeHTTPXRequest.instances) == 4
    assert all(app.updater.start_polling_kwargs is not None for app in apps)
    assert all("memory" in {command.command for command in app.bot.commands} for app in apps)
    assert all(len(app.bot.command_calls) == 2 for app in apps)
    assert channel._stream_bufs[("123", "stream-1", None)] is buffered


@pytest.mark.asyncio
async def test_transient_startup_backoff_grows_from_five_seconds_to_cap(monkeypatch) -> None:
    from telegram.error import NetworkError

    _FakeHTTPXRequest.clear()
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    apps: list[_FakeApp] = []
    delays: list[float] = []
    transient_failures = 8

    def make_builder():
        app = _FakeApp(lambda: setattr(channel, "_running", False))
        if len(apps) < transient_failures:

            async def fail_initialize() -> None:
                raise NetworkError("connect failed")

            app.initialize = fail_initialize
        apps.append(app)
        return _FakeBuilder(app)

    async def record_idle(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=make_builder),
    )
    monkeypatch.setattr(channel, "_idle", record_idle)

    await channel.start()

    assert delays == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
    assert len(apps) == transient_failures + 1
    assert all(app.bot.shutdown_calls == 1 for app in apps)


@pytest.mark.asyncio
async def test_startup_retry_after_is_transient_and_respected(monkeypatch) -> None:
    from telegram.error import RetryAfter

    monkeypatch.setenv("PTB_TIMEDELTA", "1")
    _FakeHTTPXRequest.clear()
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    apps: list[_FakeApp] = []
    delays: list[float] = []

    def make_builder():
        app = _FakeApp(lambda: setattr(channel, "_running", False))
        if not apps:

            async def rate_limited_initialize() -> None:
                raise RetryAfter(37)

            app.initialize = rate_limited_initialize
        apps.append(app)
        return _FakeBuilder(app)

    async def record_idle(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=make_builder),
    )
    monkeypatch.setattr(channel, "_idle", record_idle)

    await channel.start()

    assert delays == [37.5]
    assert len(apps) == 2


def test_retry_after_normalizes_timedelta() -> None:
    assert TelegramChannel._retry_after_seconds(timedelta(seconds=12.5)) == 12.5


def test_startup_suppresses_dependency_logs_with_token_urls(caplog) -> None:
    from telegram.ext import Application as PTBApplication

    token = "123:super-secret"
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token=token, allow_from=["*"]),
        MessageBus(),
    )
    old_levels = {
        name: logging.getLogger(name).level
        for name in ("telegram.Bot", "telegram.ext.ExtBot", "httpx", "httpcore")
    }
    try:
        caplog.set_level(logging.DEBUG)
        for name in old_levels:
            logging.getLogger(name).setLevel(logging.DEBUG)

        channel._suppress_sensitive_library_logs()
        PTBApplication.builder().token(token).build()

        assert token not in caplog.text
        assert logging.getLogger("telegram.Bot").getEffectiveLevel() >= logging.INFO
        assert logging.getLogger("telegram.ext.ExtBot").getEffectiveLevel() >= logging.INFO
        assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
        assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    finally:
        for name, level in old_levels.items():
            logging.getLogger(name).setLevel(level)


@pytest.mark.asyncio
async def test_terminal_startup_error_keeps_type_logs_safely_and_does_not_retry(
    monkeypatch,
) -> None:
    token = "123:super-secret"
    proxy = "http://alice:proxy-password@proxy.test:8080"
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token=token, proxy=proxy, allow_from=["*"]),
        MessageBus(),
    )
    apps: list[_FakeApp] = []
    errors: list[str] = []

    def make_builder():
        app = _FakeApp(lambda: None)

        async def fail_initialize() -> None:
            raise ValueError(f"invalid proxy URL {proxy} for token {token}")

        app.initialize = fail_initialize
        apps.append(app)
        return _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=make_builder),
    )
    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.error",
        lambda message, *args: errors.append(message.format(*args)),
    )

    with pytest.raises(ValueError, match="invalid proxy URL") as exc_info:
        await channel.start()

    assert len(apps) == 1
    assert channel._app is None
    assert channel.is_running is False
    assert apps[0].bot.shutdown_calls == 1
    assert all(token not in error for error in errors)
    assert all("proxy-password" not in error for error in errors)
    assert all("alice:" not in error for error in errors)
    assert token not in str(exc_info.value)
    assert "proxy-password" not in str(exc_info.value)
    assert "alice:" not in str(exc_info.value)

    # ChannelManager logs terminal channel exceptions a second time.  The
    # propagated exception must therefore be sanitized too, not only the first
    # Telegram-local log line.
    from hahobot.channels.manager import ChannelManager

    manager_errors: list[str] = []
    monkeypatch.setattr(
        "hahobot.channels.manager.logger.error",
        lambda message, *args: manager_errors.append(message.format(*args)),
    )
    await ChannelManager._start_channel(object(), "telegram", channel)

    assert manager_errors
    assert all(token not in error for error in manager_errors)
    assert all("proxy-password" not in error for error in manager_errors)
    assert all("alice:" not in error for error in manager_errors)


@pytest.mark.asyncio
async def test_schemeless_proxy_credentials_are_redacted_from_real_constructor_error(
    monkeypatch,
) -> None:
    proxy = "alice:proxy-password@proxy.test:8080"
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", proxy=proxy, allow_from=["*"]),
        MessageBus(),
    )
    errors: list[str] = []
    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.error",
        lambda message, *args: errors.append(message.format(*args)),
    )

    with pytest.raises(ValueError) as exc_info:
        await channel.start()

    assert errors
    assert "proxy-password" not in str(exc_info.value)
    assert "alice:" not in str(exc_info.value)
    assert all("proxy-password" not in error for error in errors)
    assert all("alice:" not in error for error in errors)


@pytest.mark.asyncio
async def test_invalid_token_fails_fast_without_exposing_token(monkeypatch) -> None:
    from telegram.error import InvalidToken

    token = "123:super-secret"
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token=token, allow_from=["*"]),
        MessageBus(),
    )
    apps: list[_FakeApp] = []

    def make_builder():
        app = _FakeApp(lambda: None)

        async def reject_token() -> None:
            raise InvalidToken(f"Telegram rejected {token}")

        app.initialize = reject_token
        apps.append(app)
        return _FakeBuilder(app)

    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=make_builder),
    )

    with pytest.raises(RuntimeError, match="token was rejected") as exc_info:
        await channel.start()

    assert len(apps) == 1
    assert channel._app is None
    assert channel.is_running is False
    assert apps[0].bot.shutdown_calls == 1
    assert token not in str(exc_info.value)


@pytest.mark.asyncio
async def test_builder_token_rejection_closes_unowned_request_pools(monkeypatch) -> None:
    from telegram.error import InvalidToken

    token = "not-a-valid-token"
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token=token, allow_from=["*"]),
        MessageBus(),
    )
    builder = _FakeBuilder(_FakeApp(lambda: None))
    _FakeHTTPXRequest.clear()

    def reject_build():
        raise InvalidToken(f"Invalid token {token}")

    builder.build = reject_build
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: builder),
    )

    with pytest.raises(RuntimeError, match="token was rejected") as exc_info:
        await channel.start()

    assert token not in str(exc_info.value)
    assert len(_FakeHTTPXRequest.instances) == 2
    assert all(request.shutdown_calls == 1 for request in _FakeHTTPXRequest.instances)
    assert channel._app is None


@pytest.mark.asyncio
async def test_builder_failure_bounds_unowned_request_shutdown(monkeypatch) -> None:
    release_shutdown = asyncio.Event()

    class HangingShutdownRequest(_FakeHTTPXRequest):
        async def shutdown(self) -> None:
            self.shutdown_calls += 1
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await release_shutdown.wait()

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    builder = _FakeBuilder(_FakeApp(lambda: None))

    def reject_build():
        raise ValueError("builder rejected configuration")

    builder.build = reject_build
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", HangingShutdownRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: builder),
    )
    monkeypatch.setattr("hahobot.channels.telegram.TEARDOWN_STEP_TIMEOUT_SECONDS", 0.01)

    with pytest.raises(ValueError, match="builder rejected"):
        await asyncio.wait_for(channel.start(), timeout=1)

    assert channel._app is None
    release_shutdown.set()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_second_request_constructor_failure_closes_first_pool(monkeypatch) -> None:
    first_request = _FakeHTTPXRequest()
    construction_calls = 0

    def request_factory(**_kwargs):
        nonlocal construction_calls
        construction_calls += 1
        if construction_calls == 1:
            return first_request
        raise ValueError("poll request construction failed")

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", request_factory)

    with pytest.raises(ValueError, match="poll request construction failed"):
        await channel.start()

    assert first_request.shutdown_calls == 1
    assert channel._app_requests == []


@pytest.mark.asyncio
async def test_send_during_rebuild_raises_before_mutating_stream_buffer(monkeypatch) -> None:
    monkeypatch.setattr("hahobot.channels.telegram.APP_RESTART_SEND_WAIT_SECONDS", 0.0)
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    channel._running = True
    buffered = _StreamBuf(text="partial", message_id=7)
    channel._stream_bufs[("existing", "stream-1", None)] = buffered

    with pytest.raises(RuntimeError, match="restarting"):
        await channel.send(OutboundMessage(channel="telegram", chat_id="123", content="hello"))
    with pytest.raises(RuntimeError, match="restarting"):
        await channel.send_delta(
            "123",
            "hello",
            {"_stream_delta": True, "_stream_id": "stream-2"},
        )

    assert APP_RESTART_SEND_WAIT_SECONDS == 2.0
    assert channel._stream_bufs == {("existing", "stream-1", None): buffered}


@pytest.mark.asyncio
async def test_send_waits_for_rebuild_to_finish(monkeypatch) -> None:
    monkeypatch.setattr("hahobot.channels.telegram.APP_RESTART_SEND_WAIT_SECONDS", 5.0)
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    channel._running = True
    app = _FakeApp(lambda: None)

    async def finish_rebuild() -> None:
        await asyncio.sleep(0)
        channel._app = app
        channel._app_ready.set()

    rebuild = asyncio.create_task(finish_rebuild())
    await channel.send(OutboundMessage(channel="telegram", chat_id="123", content="hello"))
    await rebuild

    assert [message["text"] for message in app.bot.sent_messages] == ["hello"]


@pytest.mark.asyncio
async def test_send_waits_for_partially_initialized_app(monkeypatch) -> None:
    monkeypatch.setattr("hahobot.channels.telegram.APP_RESTART_SEND_WAIT_SECONDS", 5.0)
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    channel._running = True
    app = _FakeApp(lambda: None)
    channel._app = app

    send_task = asyncio.create_task(
        channel.send(OutboundMessage(channel="telegram", chat_id="123", content="hello"))
    )
    await asyncio.sleep(0)
    assert not send_task.done()

    channel._app_ready.set()
    await send_task

    assert [message["text"] for message in app.bot.sent_messages] == ["hello"]


@pytest.mark.asyncio
async def test_stop_bounds_inflight_watchdog_teardown(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    teardown_started = asyncio.Event()
    teardown_cancelled = asyncio.Event()
    app = _FakeApp(lambda: None)

    async def slow_updater_stop() -> None:
        teardown_started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            teardown_cancelled.set()
            raise

    app.updater.stop = slow_updater_stop
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: _FakeBuilder(app)),
    )
    monkeypatch.setattr("hahobot.channels.telegram.POLL_STALE_SECONDS", -1.0)
    monkeypatch.setattr("hahobot.channels.telegram.POLL_WATCH_INTERVAL", 0.0)
    monkeypatch.setattr("hahobot.channels.telegram.TEARDOWN_STEP_TIMEOUT_SECONDS", 0.01)

    start_task = asyncio.create_task(channel.start())
    await teardown_started.wait()
    assert channel._app is None

    await asyncio.wait_for(channel.stop(), timeout=1)
    await asyncio.wait_for(start_task, timeout=1)

    assert TEARDOWN_STEP_TIMEOUT_SECONDS == 5.0
    assert teardown_cancelled.is_set()
    assert app.bot.shutdown_calls == 1


@pytest.mark.asyncio
async def test_stop_joins_healthy_supervisor_before_immediate_restart(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    first_watch_started = asyncio.Event()
    second_watch_started = asyncio.Event()
    active_watchers = 0
    max_active_watchers = 0
    watch_calls = 0
    original_watch = channel._watch_polling

    async def _ready_app() -> None:
        channel._last_poll_ok = time.monotonic()
        channel._app_ready.set()

    async def _tracked_watch() -> bool:
        nonlocal active_watchers, max_active_watchers, watch_calls
        watch_calls += 1
        active_watchers += 1
        max_active_watchers = max(max_active_watchers, active_watchers)
        (first_watch_started if watch_calls == 1 else second_watch_started).set()
        try:
            return await original_watch()
        finally:
            active_watchers -= 1

    monkeypatch.setattr(channel, "_start_app", _ready_app)
    monkeypatch.setattr(channel, "_watch_polling", _tracked_watch)
    monkeypatch.setattr("hahobot.channels.telegram.POLL_WATCH_INTERVAL", 300.0)

    first_start = asyncio.create_task(channel.start())
    await first_watch_started.wait()
    await asyncio.wait_for(channel.stop(), timeout=1)
    await asyncio.wait_for(first_start, timeout=1)

    assert active_watchers == 0

    second_start = asyncio.create_task(channel.start())
    await asyncio.wait_for(second_watch_started.wait(), timeout=1)

    assert max_active_watchers == 1

    await asyncio.wait_for(channel.stop(), timeout=1)
    await asyncio.wait_for(second_start, timeout=1)


@pytest.mark.asyncio
async def test_teardown_is_best_effort_and_preserves_stream_buffer() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    app = _set_ready_app(channel)
    buffered = _StreamBuf(text="partial", message_id=7)
    channel._stream_bufs[("123", "stream-1", None)] = buffered
    app.updater.stop = AsyncMock(side_effect=RuntimeError("updater stop failed"))
    app.stop = AsyncMock(side_effect=RuntimeError("app stop failed"))
    app.shutdown = AsyncMock(side_effect=RuntimeError("app shutdown failed"))
    app.bot.shutdown = AsyncMock()

    await channel._teardown_app()

    app.updater.stop.assert_awaited_once()
    app.stop.assert_awaited_once()
    app.shutdown.assert_awaited_once()
    app.bot.shutdown.assert_awaited_once()
    assert channel._app is None
    assert not channel._app_ready.is_set()
    assert channel._stream_bufs[("123", "stream-1", None)] is buffered


@pytest.mark.asyncio
async def test_teardown_cancels_old_menu_refresh_before_rebuild(monkeypatch) -> None:
    from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    old_app = _set_ready_app(channel)
    channel._running = True
    channel._command_menu_registered = True
    refresh_started = asyncio.Event()
    refresh_cancelled = asyncio.Event()

    async def blocked_set_my_commands(*args, **kwargs) -> None:
        refresh_started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            refresh_cancelled.set()
            raise

    async def assert_refresh_stopped_before_updater() -> None:
        assert refresh_cancelled.is_set()

    old_app.bot.set_my_commands = blocked_set_my_commands
    old_app.updater.stop = assert_refresh_stopped_before_updater
    channel.set_command_capabilities({SHARED_MEMORY_BACKFILL_CAPABILITY})
    refresh_task = channel._command_refresh_task
    assert refresh_task is not None
    await refresh_started.wait()

    await channel._teardown_app()

    assert refresh_task.cancelled()
    assert channel._command_refresh_task is None
    assert channel._app is None

    _FakeHTTPXRequest.clear()
    new_app = _FakeApp(lambda: None)
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: _FakeBuilder(new_app)),
    )
    channel._running = True
    await channel._start_app()

    assert channel._app_ready.is_set()
    assert "memory" in {command.command for command in new_app.bot.commands}
    await channel.stop()


@pytest.mark.asyncio
async def test_stop_during_partial_initialize_closes_app_request_pools(monkeypatch) -> None:
    _FakeHTTPXRequest.clear()
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    initialize_started = asyncio.Event()
    finish_initialize = asyncio.Event()
    app = _FakeApp(lambda: None)

    async def blocked_initialize() -> None:
        initialize_started.set()
        await finish_initialize.wait()

    app.initialize = blocked_initialize
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: _FakeBuilder(app)),
    )

    start_task = asyncio.create_task(channel.start())
    await initialize_started.wait()
    await channel.stop()

    assert channel._app is None
    assert not channel._app_ready.is_set()
    assert app.bot.shutdown_calls == 1
    assert len(_FakeHTTPXRequest.instances) == 2
    assert all(request.shutdown_calls == 1 for request in _FakeHTTPXRequest.instances)
    assert app.updater.start_polling_kwargs is None

    finish_initialize.set()
    await start_task
    assert app.bot.shutdown_calls == 1


@pytest.mark.asyncio
async def test_cancelling_start_cleans_partially_initialized_app(monkeypatch) -> None:
    _FakeHTTPXRequest.clear()
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    initialize_started = asyncio.Event()
    app = _FakeApp(lambda: None)

    async def blocked_initialize() -> None:
        initialize_started.set()
        await asyncio.Future()

    app.initialize = blocked_initialize
    monkeypatch.setattr("hahobot.channels.telegram.HTTPXRequest", _FakeHTTPXRequest)
    monkeypatch.setattr(
        "hahobot.channels.telegram.Application",
        SimpleNamespace(builder=lambda: _FakeBuilder(app)),
    )

    start_task = asyncio.create_task(channel.start())
    await initialize_started.wait()
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    assert channel.is_running is False
    assert channel._app is None
    assert not channel._app_ready.is_set()
    assert app.bot.shutdown_calls == 1
    assert len(_FakeHTTPXRequest.instances) == 2
    assert all(request.shutdown_calls == 1 for request in _FakeHTTPXRequest.instances)


@pytest.mark.asyncio
async def test_manager_owns_telegram_delivery_attempt_budget(monkeypatch) -> None:
    from telegram.error import TimedOut

    config = Config()
    config.channels.send_max_retries = 3
    manager = ChannelManager(config, MessageBus())
    channel = TelegramChannel(TelegramConfig(allow_from=["*"]), manager.bus)
    _set_ready_app(channel)
    channel._app.bot.send_message = AsyncMock(side_effect=TimedOut())
    monkeypatch.setattr("hahobot.channels.manager._SEND_RETRY_DELAYS", (0,))

    await manager._send_with_retry(channel, OutboundMessage("telegram", "123", "hello"))

    assert channel._app.bot.send_message.await_count == 3


@pytest.mark.asyncio
async def test_send_retry_after_accepts_timedelta(monkeypatch) -> None:
    from telegram.error import RetryAfter

    monkeypatch.setenv("PTB_TIMEDELTA", "1")
    manager = ChannelManager(Config(), MessageBus())
    channel = TelegramChannel(TelegramConfig(allow_from=["*"]), manager.bus)
    _set_ready_app(channel)
    channel._app.bot.send_message = AsyncMock(
        side_effect=[RetryAfter(timedelta(seconds=2.5)), None]
    )
    sleep = AsyncMock()
    monkeypatch.setattr("hahobot.channels.manager.asyncio.sleep", sleep)

    await manager._send_with_retry(channel, OutboundMessage("telegram", "123", "hello"))

    assert channel._app.bot.send_message.await_count == 2
    sleep.assert_awaited_once_with(2.5)


@pytest.mark.asyncio
async def test_send_renders_inline_keyboard_when_enabled() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], inline_keyboards=True),
        MessageBus(),
    )
    _set_ready_app(channel)

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="Choose",
            buttons=[["Yes", "No"]],
        )
    )

    sent = channel._app.bot.sent_messages[0]
    assert sent["text"] == "Choose"
    assert sent["reply_markup"] is not None


@pytest.mark.asyncio
async def test_send_falls_back_to_button_text_when_keyboard_disabled() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], inline_keyboards=False),
        MessageBus(),
    )
    _set_ready_app(channel)

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="Choose",
            buttons=[["Yes", "No"]],
        )
    )

    sent = channel._app.bot.sent_messages[0]
    assert "[Yes] [No]" in sent["text"]
    assert sent["reply_markup"] is None


def test_safe_callback_data_stays_under_telegram_limit() -> None:
    data = TelegramChannel._safe_callback_data("选项" * 40)
    assert len(data.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_callback_query_forwards_button_label() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], inline_keyboards=True),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    channel._start_typing = lambda _chat_id: None
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    query = SimpleNamespace(
        id="cb1",
        data="Yes",
        message=SimpleNamespace(chat_id=123, edit_reply_markup=AsyncMock()),
        answer=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=12345, username="alice", first_name="Alice"),
    )

    await channel._on_callback_query(update, None)

    query.answer.assert_awaited_once()
    query.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    assert handled[0]["content"] == "Yes"
    assert handled[0]["metadata"]["is_callback"] is True
    assert handled[0]["metadata"]["is_group"] is False
    channel.name = "telegram/work"
    query.message.chat_id = -100123
    query.message.message_thread_id = 9
    await channel._on_callback_query(update, None)
    assert handled[1]["metadata"]["is_group"] is True
    assert handled[1]["session_key"] == "telegram/work:-100123:topic:9"


async def test_overloaded_callback_uses_user_language():
    from hahobot.agent.i18n import text

    bus = MessageBus(inbound_maxsize=1)
    channel = TelegramChannel(TelegramConfig(allow_from=["*"]), bus)
    _set_ready_app(channel)
    update = _make_telegram_update(chat_type="private", text="/help")
    await channel._forward_command(update, None)
    update.effective_user.language_code = "zh-CN"
    update.message.edit_reply_markup = AsyncMock()
    update.callback_query = SimpleNamespace(
        id="cb", message=update.message, data="yes", answer=AsyncMock()
    )
    await channel._on_callback_query(update, None)
    notice = bus.outbound.get_nowait()
    assert notice.content == text("zh", "channel_inbound_busy")
    assert notice.metadata["language_code"] == "zh-CN"


@pytest.mark.asyncio
async def test_send_text_propagates_timeout_without_replaying_as_plain_text() -> None:
    from telegram.error import TimedOut

    channel = TelegramChannel(TelegramConfig(allow_from=["*"]), MessageBus())
    _set_ready_app(channel)
    channel._app.bot.send_message = AsyncMock(side_effect=TimedOut())

    with pytest.raises(TimedOut):
        await channel._send_text(123, "hello", None, {})

    assert channel._app.bot.send_message.await_count == 1


@pytest.mark.asyncio
async def test_on_error_logs_network_issues_as_warning(monkeypatch) -> None:
    from telegram.error import NetworkError

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    recorded: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.warning",
        lambda message, error: recorded.append(("warning", message.format(error))),
    )
    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.error",
        lambda message, error: recorded.append(("error", message.format(error))),
    )

    await channel._on_error(object(), SimpleNamespace(error=NetworkError("proxy disconnected")))

    assert recorded == [("warning", "Telegram network issue: proxy disconnected")]


@pytest.mark.asyncio
async def test_on_error_summarizes_empty_network_error(monkeypatch) -> None:
    from telegram.error import NetworkError

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    recorded: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.warning",
        lambda message, error: recorded.append(("warning", message.format(error))),
    )

    await channel._on_error(object(), SimpleNamespace(error=NetworkError("")))

    assert recorded == [("warning", "Telegram network issue: NetworkError")]


@pytest.mark.asyncio
async def test_on_error_keeps_non_network_exceptions_as_error(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    recorded: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.warning",
        lambda message, error: recorded.append(("warning", message.format(error))),
    )
    monkeypatch.setattr(
        "hahobot.channels.telegram.logger.error",
        lambda message, error: recorded.append(("error", message.format(error))),
    )

    await channel._on_error(object(), SimpleNamespace(error=RuntimeError("boom")))

    assert recorded == [("error", "Telegram error: boom")]


@pytest.mark.asyncio
async def test_send_delta_stream_end_raises_and_keeps_buffer_on_failure() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock(side_effect=RuntimeError("boom"))
    channel._stream_bufs[("123", None, None)] = _StreamBuf(
        text="hello", message_id=7, last_edit=0.0
    )

    with pytest.raises(RuntimeError, match="boom"):
        await channel.send_delta("123", "", {"_stream_end": True})

    assert ("123", None, None) in channel._stream_bufs


@pytest.mark.asyncio
async def test_send_delta_stream_end_treats_not_modified_as_success() -> None:
    from telegram.error import BadRequest

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock(
        side_effect=BadRequest("Message is not modified")
    )
    channel._stream_bufs[("123", "s:0", None)] = _StreamBuf(
        text="hello", message_id=7, last_edit=0.0
    )

    await channel.send_delta("123", "", {"_stream_end": True, "_stream_id": "s:0"})

    assert ("123", "s:0", None) not in channel._stream_bufs


@pytest.mark.asyncio
async def test_send_delta_stream_end_splits_oversized_reply() -> None:
    """Final streamed reply exceeding Telegram limit is split into chunks."""
    from hahobot.channels.telegram import TELEGRAM_MAX_MESSAGE_LEN

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock()
    channel._app.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=99))

    oversized = "x" * (TELEGRAM_MAX_MESSAGE_LEN + 500)
    channel._stream_bufs[("123", None, None)] = _StreamBuf(
        text=oversized, message_id=7, last_edit=0.0
    )

    await channel.send_delta("123", "", {"_stream_end": True})

    channel._app.bot.edit_message_text.assert_called_once()
    edit_text = channel._app.bot.edit_message_text.call_args.kwargs.get("text", "")
    assert len(edit_text) <= TELEGRAM_MAX_MESSAGE_LEN

    channel._app.bot.send_message.assert_called_once()
    assert ("123", None, None) not in channel._stream_bufs


@pytest.mark.asyncio
async def test_send_delta_retry_does_not_append_same_delivery_twice() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.send_message = AsyncMock(
        side_effect=[RuntimeError("temporary"), SimpleNamespace(message_id=7)]
    )
    metadata = {"_stream_delta": True, "_stream_id": "s:0", "_delivery_id": "delivery-1"}

    with pytest.raises(RuntimeError, match="temporary"):
        await channel.send_delta("123", "hello", metadata)
    await channel.send_delta("123", "hello", metadata)

    assert channel._stream_bufs[("123", "s:0", None)].text == "hello"


@pytest.mark.asyncio
async def test_stream_end_not_modified_still_flushes_overflow_followup() -> None:
    from telegram.error import BadRequest

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock(
        side_effect=BadRequest("Message is not modified")
    )
    channel._app.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=99))
    channel._stream_bufs[("123", None, None)] = _StreamBuf(text="x" * 4500, message_id=7)

    await channel.send_delta("123", "", {"_stream_end": True})

    channel._app.bot.send_message.assert_awaited_once()
    assert ("123", None, None) not in channel._stream_bufs


@pytest.mark.asyncio
async def test_overflow_retry_resumes_after_last_successful_followup(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock()
    chunks = [("first", "first"), ("middle", "middle"), ("tail", "tail")]
    monkeypatch.setattr(
        "hahobot.channels.telegram._split_telegram_markdown_html_chunks",
        lambda *_args: chunks,
    )
    channel._send_stream_chunk = AsyncMock(
        side_effect=[
            SimpleNamespace(message_id=8),
            RuntimeError("tail failed"),
            SimpleNamespace(message_id=9),
        ]
    )
    buf = _StreamBuf(text="all", message_id=7)

    with pytest.raises(RuntimeError, match="tail failed"):
        await channel._flush_stream_overflow(123, buf, {})
    await channel._flush_stream_overflow(123, buf, {})

    assert [call.args[1] for call in channel._send_stream_chunk.await_args_list] == [
        "middle",
        "tail",
        "tail",
    ]
    assert buf.message_id == 9
    assert buf.text == "tail"


@pytest.mark.asyncio
async def test_send_delta_incremental_overflow_reanchors_raw_markdown_tail() -> None:
    """Mid-stream overflow flushes bounded HTML and preserves raw Markdown state."""
    from hahobot.channels.telegram import TELEGRAM_MAX_MESSAGE_LEN

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock()
    channel._app.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=99))

    first_chunk = f"**{'x' * 3900}**\n"
    tail = "**tail** " * 50
    oversized = first_chunk + tail
    assert len(oversized) > TELEGRAM_MAX_MESSAGE_LEN
    channel._stream_bufs[("123", "s:0", None)] = _StreamBuf(
        text=oversized,
        message_id=7,
        last_edit=0.0,
    )

    await channel.send_delta("123", "y", {"_stream_delta": True, "_stream_id": "s:0"})

    edit_kwargs = channel._app.bot.edit_message_text.call_args.kwargs
    assert edit_kwargs["parse_mode"] == "HTML"
    assert len(edit_kwargs["text"]) <= TELEGRAM_HTML_MAX_LEN

    send_kwargs = channel._app.bot.send_message.call_args.kwargs
    assert send_kwargs["parse_mode"] == "HTML"
    assert len(send_kwargs["text"]) <= TELEGRAM_HTML_MAX_LEN
    buf = channel._stream_bufs[("123", "s:0", None)]
    assert buf.message_id == 99
    assert buf.text == tail + "y"
    assert send_kwargs["text"] == _markdown_to_telegram_html(buf.text)
    assert "<b>" not in buf.text


@pytest.mark.asyncio
async def test_send_delta_incremental_overflow_html_failure_falls_back_to_plain() -> None:
    """Telegram HTML rejections retry overflow chunks as raw Markdown."""
    from telegram.error import BadRequest

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock(
        side_effect=[BadRequest("Can't parse entities"), None]
    )
    channel._app.bot.send_message = AsyncMock(
        side_effect=[BadRequest("Can't parse entities"), SimpleNamespace(message_id=99)]
    )

    first_chunk = f"**{'x' * 3900}**\n"
    tail = "**tail** " * 50
    channel._stream_bufs[("123", "s:0", None)] = _StreamBuf(
        text=first_chunk + tail,
        message_id=7,
        last_edit=0.0,
    )

    await channel.send_delta("123", "y", {"_stream_delta": True, "_stream_id": "s:0"})

    edit_calls = channel._app.bot.edit_message_text.call_args_list
    assert edit_calls[0].kwargs["parse_mode"] == "HTML"
    assert edit_calls[1].kwargs["text"] == first_chunk.rstrip()
    assert "parse_mode" not in edit_calls[1].kwargs

    send_calls = channel._app.bot.send_message.call_args_list
    assert send_calls[0].kwargs["parse_mode"] == "HTML"
    assert send_calls[1].kwargs["text"] == tail + "y"
    assert "parse_mode" not in send_calls[1].kwargs
    assert channel._stream_bufs[("123", "s:0", None)].text == tail + "y"


@pytest.mark.asyncio
async def test_send_delta_new_stream_id_preserves_other_active_buffer() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock()
    channel._stream_bufs[("123", "old:0", None)] = _StreamBuf(
        text="hello",
        message_id=7,
        last_edit=0.0,
    )

    await channel.send_delta("123", "world", {"_stream_delta": True, "_stream_id": "new:0"})

    buf = channel._stream_bufs[("123", "new:0", None)]
    assert buf.text == "world"
    assert channel._stream_bufs[("123", "old:0", None)].text == "hello"
    await channel.send_delta("123", "", {"_stream_end": True, "_stream_id": "old:0"})
    assert list(channel._stream_bufs.values()) == [buf]
    assert buf.message_id == 1


@pytest.mark.asyncio
async def test_send_delta_incremental_edit_treats_not_modified_as_success() -> None:
    from telegram.error import BadRequest

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._stream_bufs[("123", "s:0", None)] = _StreamBuf(
        text="hello", message_id=7, last_edit=0.0
    )
    channel._app.bot.edit_message_text = AsyncMock(
        side_effect=BadRequest("Message is not modified")
    )

    await channel.send_delta("123", "", {"_stream_delta": True, "_stream_id": "s:0"})

    assert channel._stream_bufs[("123", "s:0", None)].last_edit > 0.0


@pytest.mark.asyncio
async def test_send_delta_initial_send_keeps_message_in_thread() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)

    await channel.send_delta(
        "123",
        "hello",
        {"_stream_delta": True, "_stream_id": "s:0", "message_thread_id": 42},
    )

    assert channel._app.bot.sent_messages[0]["message_thread_id"] == 42


@pytest.mark.asyncio
async def test_send_delta_uses_configured_stream_edit_interval(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(
            enabled=True,
            token="123:abc",
            allow_from=["*"],
            stream_edit_interval=10.0,
        ),
        MessageBus(),
    )
    _set_ready_app(channel)
    channel._app.bot.edit_message_text = AsyncMock()

    times = iter([1.0, 2.0])
    monkeypatch.setattr("hahobot.channels.telegram.time.monotonic", lambda: next(times, 2.0))

    await channel.send_delta("123", "hello", {"_stream_delta": True, "_stream_id": "s:0"})
    await channel.send_delta("123", " world", {"_stream_delta": True, "_stream_id": "s:0"})

    channel._app.bot.edit_message_text.assert_not_called()


def test_derive_topic_session_key_uses_thread_id() -> None:
    message = SimpleNamespace(
        chat=SimpleNamespace(type="supergroup"),
        chat_id=-100123,
        message_thread_id=42,
    )

    assert TelegramChannel._derive_topic_session_key(message) == "telegram:-100123:topic:42"


def test_derive_topic_session_key_private_dm_thread() -> None:
    """Private DM threads (Telegram Threaded Mode) must get their own session key."""
    message = SimpleNamespace(
        chat=SimpleNamespace(type="private"),
        chat_id=999,
        message_thread_id=7,
    )
    assert TelegramChannel._derive_topic_session_key(message) == "telegram:999:topic:7"


def test_derive_topic_session_key_none_without_thread() -> None:
    """No thread id → no topic session key, regardless of chat type."""
    for chat_type in ("private", "supergroup", "group"):
        message = SimpleNamespace(
            chat=SimpleNamespace(type=chat_type),
            chat_id=123,
            message_thread_id=None,
        )
        assert TelegramChannel._derive_topic_session_key(message) is None


def test_get_extension_falls_back_to_original_filename() -> None:
    channel = TelegramChannel(TelegramConfig(), MessageBus())

    assert channel._get_extension("file", None, "report.pdf") == ".pdf"
    assert channel._get_extension("file", None, "archive.tar.gz") == ".tar.gz"


def test_telegram_group_policy_defaults_to_mention() -> None:
    assert TelegramConfig().group_policy == "mention"


def test_is_allowed_accepts_legacy_telegram_id_username_formats() -> None:
    channel = TelegramChannel(
        TelegramConfig(allow_from=["12345", "alice", "67890|bob"]), MessageBus()
    )

    assert channel.is_allowed("12345|carol") is True
    assert channel.is_allowed("99999|alice") is True
    assert channel.is_allowed("67890|bob") is True


def test_is_allowed_rejects_invalid_legacy_telegram_sender_shapes() -> None:
    channel = TelegramChannel(TelegramConfig(allow_from=["alice"]), MessageBus())

    assert channel.is_allowed("attacker|alice|extra") is False
    assert channel.is_allowed("not-a-number|alice") is False


def test_build_bot_commands_includes_mcp() -> None:
    commands = TelegramChannel._build_bot_commands("en")
    descriptions = {command.command: command.description for command in commands}

    assert descriptions["mcp"] == "List MCP servers and tools"


def test_build_bot_commands_gates_memory_backfill_by_runtime_capability() -> None:
    from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY

    def description(capabilities):
        return next(
            cmd.description
            for cmd in TelegramChannel._build_bot_commands("en", capabilities=capabilities)
            if cmd.command == "memory"
        )

    assert description(set()) == "Inspect or edit local memory"
    assert "backfill" in description({SHARED_MEMORY_BACKFILL_CAPABILITY})


@pytest.mark.asyncio
async def test_command_capabilities_hot_reload_refreshes_native_menu() -> None:
    from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    channel._running = True
    channel._command_menu_registered = True

    channel.set_command_capabilities({SHARED_MEMORY_BACKFILL_CAPABILITY})
    refresh = channel._command_refresh_task
    assert refresh is not None
    await refresh
    assert (
        next(c.description for c in channel._app.bot.commands if c.command == "memory")
        == "查看、修订或回填记忆"
    )

    channel.set_command_capabilities(set())
    refresh = channel._command_refresh_task
    assert refresh is not None
    await refresh
    assert (
        next(c.description for c in channel._app.bot.commands if c.command == "memory")
        == "查看或修订本地记忆"
    )


@pytest.mark.asyncio
async def test_send_progress_keeps_message_in_topic() -> None:
    config = TelegramConfig(enabled=True, token="123:abc", allow_from=["*"])
    channel = TelegramChannel(config, MessageBus())
    _set_ready_app(channel)

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="hello",
            metadata={"_progress": True, "message_thread_id": 42},
        )
    )

    assert channel._app.bot.sent_messages[0]["message_thread_id"] == 42


@pytest.mark.asyncio
async def test_send_reply_infers_topic_from_message_id_cache() -> None:
    config = TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], reply_to_message=True)
    channel = TelegramChannel(config, MessageBus())
    _set_ready_app(channel)
    channel._message_threads[("123", 10)] = 42

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="hello",
            metadata={"message_id": 10},
        )
    )

    assert channel._app.bot.sent_messages[0]["message_thread_id"] == 42
    assert channel._app.bot.sent_messages[0]["reply_parameters"].message_id == 10


@pytest.mark.asyncio
async def test_send_remote_media_url_after_security_validation(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    monkeypatch.setattr(
        "hahobot.channels.telegram.validate_url_target",
        AsyncMock(return_value=(True, "")),
    )

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="",
            media=["https://example.com/cat.jpg"],
        )
    )

    assert channel._app.bot.sent_media == [
        {
            "kind": "photo",
            "chat_id": 123,
            "photo": "https://example.com/cat.jpg",
            "reply_parameters": None,
        }
    ]


@pytest.mark.asyncio
async def test_send_blocks_unsafe_remote_media_url(monkeypatch) -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    _set_ready_app(channel)
    monkeypatch.setattr(
        "hahobot.channels.telegram.validate_url_target",
        AsyncMock(
            return_value=(
                False,
                "Blocked: example.com resolves to private/internal address 127.0.0.1",
            )
        ),
    )

    await channel.send(
        OutboundMessage(
            channel="telegram",
            chat_id="123",
            content="",
            media=["http://example.com/internal.jpg"],
        )
    )

    assert channel._app.bot.sent_media == []
    assert channel._app.bot.sent_messages == [
        {
            "chat_id": 123,
            "text": "[Failed to send: internal.jpg]",
            "reply_parameters": None,
        }
    ]


@pytest.mark.asyncio
async def test_group_policy_mention_ignores_unmentioned_group_message() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="mention"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)

    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    await channel._on_message(_make_telegram_update(text="hello everyone"), None)

    assert handled == []
    assert channel._app.bot.get_me_calls == 1


@pytest.mark.asyncio
async def test_group_policy_mention_accepts_text_mention_and_caches_bot_identity() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="mention"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)

    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    mention = SimpleNamespace(type="mention", offset=0, length=13)
    await channel._on_message(
        _make_telegram_update(text="@hahobot_test hi", entities=[mention]), None
    )
    await channel._on_message(
        _make_telegram_update(text="@hahobot_test again", entities=[mention]), None
    )

    assert len(handled) == 2
    assert channel._app.bot.get_me_calls == 1


@pytest.mark.asyncio
async def test_group_policy_mention_accepts_caption_mention() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="mention"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)

    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    mention = SimpleNamespace(type="mention", offset=0, length=13)
    await channel._on_message(
        _make_telegram_update(caption="@hahobot_test photo", caption_entities=[mention]),
        None,
    )

    assert len(handled) == 1
    assert handled[0]["content"] == "@hahobot_test photo"


@pytest.mark.asyncio
async def test_group_policy_mention_accepts_reply_to_bot() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="mention"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)

    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    reply = SimpleNamespace(from_user=SimpleNamespace(id=999))
    await channel._on_message(_make_telegram_update(text="reply", reply_to_message=reply), None)

    assert len(handled) == 1


@pytest.mark.asyncio
async def test_group_policy_open_accepts_plain_group_message() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)

    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    await channel._on_message(_make_telegram_update(text="hello group"), None)

    assert len(handled) == 1
    assert channel._app.bot.get_me_calls == 0


@pytest.mark.asyncio
async def test_extract_reply_context_no_reply() -> None:
    """When there is no reply_to_message, _extract_reply_context returns None."""
    channel = TelegramChannel(TelegramConfig(enabled=True, token="123:abc"), MessageBus())
    message = SimpleNamespace(reply_to_message=None)
    assert await channel._extract_reply_context(message) is None


@pytest.mark.asyncio
async def test_extract_reply_context_with_text() -> None:
    """When reply has text, return prefixed string."""
    channel = TelegramChannel(TelegramConfig(enabled=True, token="123:abc"), MessageBus())
    channel._app = _FakeApp(lambda: None)
    reply = SimpleNamespace(
        text="Hello world",
        caption=None,
        from_user=SimpleNamespace(id=2, username="testuser", first_name="Test"),
    )
    message = SimpleNamespace(reply_to_message=reply)
    assert await channel._extract_reply_context(message) == "[Reply to @testuser: Hello world]"


@pytest.mark.asyncio
async def test_extract_reply_context_with_caption_only() -> None:
    """When reply has only caption (no text), caption is used."""
    channel = TelegramChannel(TelegramConfig(enabled=True, token="123:abc"), MessageBus())
    channel._app = _FakeApp(lambda: None)
    reply = SimpleNamespace(
        text=None,
        caption="Photo caption",
        from_user=SimpleNamespace(id=2, username=None, first_name="Test"),
    )
    message = SimpleNamespace(reply_to_message=reply)
    assert await channel._extract_reply_context(message) == "[Reply to Test: Photo caption]"


@pytest.mark.asyncio
async def test_extract_reply_context_truncation() -> None:
    """Reply text is truncated at TELEGRAM_REPLY_CONTEXT_MAX_LEN."""
    channel = TelegramChannel(TelegramConfig(enabled=True, token="123:abc"), MessageBus())
    channel._app = _FakeApp(lambda: None)
    long_text = "x" * (TELEGRAM_REPLY_CONTEXT_MAX_LEN + 100)
    reply = SimpleNamespace(
        text=long_text,
        caption=None,
        from_user=SimpleNamespace(id=2, username=None, first_name=None),
    )
    message = SimpleNamespace(reply_to_message=reply)
    result = await channel._extract_reply_context(message)
    assert result is not None
    assert result.startswith("[Reply to: ")
    assert result.endswith("...]")
    assert len(result) == len("[Reply to: ]") + TELEGRAM_REPLY_CONTEXT_MAX_LEN + len("...")


@pytest.mark.asyncio
async def test_extract_reply_context_no_text_returns_none() -> None:
    """When reply has no text/caption, _extract_reply_context returns None (media handled separately)."""
    channel = TelegramChannel(TelegramConfig(enabled=True, token="123:abc"), MessageBus())
    reply = SimpleNamespace(text=None, caption=None)
    message = SimpleNamespace(reply_to_message=reply)
    assert await channel._extract_reply_context(message) is None


@pytest.mark.asyncio
async def test_on_message_includes_reply_context() -> None:
    """When user replies to a message, content passed to bus starts with reply context."""
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    reply = SimpleNamespace(text="Hello", message_id=2, from_user=SimpleNamespace(id=1))
    update = _make_telegram_update(text="translate this", reply_to_message=reply)
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert handled[0]["content"].startswith("[Reply to: Hello]")
    assert "translate this" in handled[0]["content"]


@pytest.mark.asyncio
async def test_download_message_media_returns_path_when_download_succeeds(
    monkeypatch, tmp_path
) -> None:
    """_download_message_media returns (paths, content_parts) when bot.get_file and download succeed."""
    media_dir = tmp_path / "media" / "telegram"
    media_dir.mkdir(parents=True)
    monkeypatch.setattr(
        "hahobot.channels.telegram.get_media_dir",
        lambda channel=None: media_dir if channel else tmp_path / "media",
    )

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"]),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    channel._app.bot.get_file = AsyncMock(
        return_value=SimpleNamespace(download_to_drive=AsyncMock(return_value=None))
    )

    msg = SimpleNamespace(
        photo=[SimpleNamespace(file_id="fid123", mime_type="image/jpeg")],
        voice=None,
        audio=None,
        document=None,
        video=None,
        video_note=None,
        animation=None,
    )
    paths, parts = await channel._download_message_media(msg)
    assert len(paths) == 1
    assert len(parts) == 1
    assert "fid123" in paths[0]
    assert "[image:" in parts[0]


@pytest.mark.asyncio
async def test_on_message_attaches_reply_to_media_when_available(monkeypatch, tmp_path) -> None:
    """When user replies to a message with media, that media is downloaded and attached to the turn."""
    media_dir = tmp_path / "media" / "telegram"
    media_dir.mkdir(parents=True)
    monkeypatch.setattr(
        "hahobot.channels.telegram.get_media_dir",
        lambda channel=None: media_dir if channel else tmp_path / "media",
    )

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    app = _FakeApp(lambda: None)
    app.bot.get_file = AsyncMock(
        return_value=SimpleNamespace(download_to_drive=AsyncMock(return_value=None))
    )
    channel._app = app
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    reply_with_photo = SimpleNamespace(
        text=None,
        caption=None,
        photo=[SimpleNamespace(file_id="reply_photo_fid", mime_type="image/jpeg")],
        document=None,
        voice=None,
        audio=None,
        video=None,
        video_note=None,
        animation=None,
    )
    update = _make_telegram_update(
        text="what is the image?",
        reply_to_message=reply_with_photo,
    )
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert handled[0]["content"].startswith("[Reply to: [image:")
    assert "what is the image?" in handled[0]["content"]
    assert len(handled[0]["media"]) == 1
    assert "reply_photo_fid" in handled[0]["media"][0]


@pytest.mark.asyncio
async def test_on_message_reply_to_media_fallback_when_download_fails() -> None:
    """When reply has media but download fails, no media attached and no reply tag."""
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    channel._app.bot.get_file = None
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    reply_with_photo = SimpleNamespace(
        text=None,
        caption=None,
        photo=[SimpleNamespace(file_id="x", mime_type="image/jpeg")],
        document=None,
        voice=None,
        audio=None,
        video=None,
        video_note=None,
        animation=None,
    )
    update = _make_telegram_update(text="what is this?", reply_to_message=reply_with_photo)
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert "what is this?" in handled[0]["content"]
    assert handled[0]["media"] == []


@pytest.mark.asyncio
async def test_on_message_reply_to_caption_and_media(monkeypatch, tmp_path) -> None:
    """When replying to a message with caption + photo, both text context and media are included."""
    media_dir = tmp_path / "media" / "telegram"
    media_dir.mkdir(parents=True)
    monkeypatch.setattr(
        "hahobot.channels.telegram.get_media_dir",
        lambda channel=None: media_dir if channel else tmp_path / "media",
    )

    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    app = _FakeApp(lambda: None)
    app.bot.get_file = AsyncMock(
        return_value=SimpleNamespace(download_to_drive=AsyncMock(return_value=None))
    )
    channel._app = app
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    reply_with_caption_and_photo = SimpleNamespace(
        text=None,
        caption="A cute cat",
        photo=[SimpleNamespace(file_id="cat_fid", mime_type="image/jpeg")],
        document=None,
        voice=None,
        audio=None,
        video=None,
        video_note=None,
        animation=None,
    )
    update = _make_telegram_update(
        text="what breed is this?",
        reply_to_message=reply_with_caption_and_photo,
    )
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert "[Reply to: A cute cat]" in handled[0]["content"]
    assert "what breed is this?" in handled[0]["content"]
    assert len(handled[0]["media"]) == 1
    assert "cat_fid" in handled[0]["media"][0]


@pytest.mark.asyncio
async def test_forward_command_does_not_inject_reply_context() -> None:
    """Slash commands forwarded via _forward_command must not include reply context."""
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle

    reply = SimpleNamespace(text="some old message", message_id=2, from_user=SimpleNamespace(id=1))
    update = _make_telegram_update(text="/new", reply_to_message=reply)
    await channel._forward_command(update, None)

    assert len(handled) == 1
    assert handled[0]["content"] == "/new"


@pytest.mark.asyncio
async def test_forward_command_preserves_dream_log_args_and_strips_bot_suffix() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    update = _make_telegram_update(text="/dream-log@hahobot_test deadbeef", reply_to_message=None)

    await channel._forward_command(update, None)

    assert len(handled) == 1
    assert handled[0]["content"] == "/dream-log deadbeef"


@pytest.mark.asyncio
async def test_forward_command_normalizes_telegram_safe_dream_aliases() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    update = _make_telegram_update(
        text="/dream_restore@hahobot_test deadbeef", reply_to_message=None
    )

    await channel._forward_command(update, None)

    assert len(handled) == 1
    assert handled[0]["content"] == "/dream-restore deadbeef"


@pytest.mark.asyncio
async def test_on_help_includes_restart_command() -> None:
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    update = _make_telegram_update(text="/help", chat_type="private")
    update.message.reply_text = AsyncMock()

    await channel._on_help(update, None)

    update.message.reply_text.assert_awaited_once()
    help_text = update.message.reply_text.await_args.args[0]
    assert "/restart" in help_text
    assert "/update" in help_text
    assert "/status" in help_text
    assert "/dream" in help_text
    assert "/dream log" in help_text
    assert "/dream restore" in help_text
    assert "/dream-log" not in help_text
    assert "/dream-restore" not in help_text


@pytest.mark.asyncio
async def test_on_message_location_content() -> None:
    """Location messages are forwarded as [location: lat, lon] content."""
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    location = SimpleNamespace(latitude=48.8566, longitude=2.3522)
    update = _make_telegram_update(location=location)
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert handled[0]["content"] == "[location: 48.8566, 2.3522]"


@pytest.mark.asyncio
async def test_on_message_location_with_text() -> None:
    """Location messages with accompanying text include both in content."""
    channel = TelegramChannel(
        TelegramConfig(enabled=True, token="123:abc", allow_from=["*"], group_policy="open"),
        MessageBus(),
    )
    channel._app = _FakeApp(lambda: None)
    handled = []

    async def capture_handle(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = capture_handle
    channel._start_typing = lambda _chat_id: None

    location = SimpleNamespace(latitude=51.5074, longitude=-0.1278)
    update = _make_telegram_update(text="meet me here", location=location)
    await channel._on_message(update, None)

    assert len(handled) == 1
    assert "meet me here" in handled[0]["content"]
    assert "[location: 51.5074, -0.1278]" in handled[0]["content"]
