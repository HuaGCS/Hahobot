import asyncio
from types import SimpleNamespace

from hahobot.agent.i18n import text
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import BaseChannel


class _DummyChannel(BaseChannel):
    name = "dummy"

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send(self, msg: OutboundMessage) -> None:
        return None


def test_is_allowed_requires_exact_match() -> None:
    channel = _DummyChannel(SimpleNamespace(allow_from=["allow@email.com"]), MessageBus())

    assert channel.is_allowed("allow@email.com") is True
    assert channel.is_allowed("attacker|allow@email.com") is False


def test_default_config_returns_none_by_default() -> None:
    assert _DummyChannel.default_config() is None


async def test_busy_channel_refuses_authorized_message_with_threaded_notice_and_accepts_stop():
    bus = MessageBus(inbound_maxsize=1)
    channel = _DummyChannel(SimpleNamespace(allow_from=["member"]), bus)
    channel.name = "dummy/account"
    meta = {"language_code": "zh", "message_id": 42, "thread_id": "topic", "_stream_end": True}
    async with asyncio.timeout(1):
        assert await channel._handle_message("member", "chat", "first")
        assert not await channel._handle_message("outsider", "chat", "/stop")
        assert bus.outbound.empty()
        assert not await channel._handle_message("member", "chat", "overflow", metadata=meta)
        assert await channel._handle_message("member", "chat", "/STOP", session_key="dummy:one")
        notice = await bus.consume_outbound()
        assert notice.channel == "dummy/account" and notice.chat_id == "chat"
        assert notice.reply_to == "42" and notice.metadata["thread_id"] == "topic"
        assert "_stream_end" not in notice.metadata
        assert notice.content == text("zh", "channel_inbound_busy")
        assert (await bus.consume_inbound()).content == "first"
        stop = await bus.consume_inbound()
        assert stop.is_stop and stop.session_key == "dummy:one"
        assert bus.inbound.empty() and bus.outbound.empty()


async def test_full_outbox_does_not_stall_reader_before_stop():
    bus = MessageBus(inbound_maxsize=1, outbound_maxsize=1)
    channel = _DummyChannel(SimpleNamespace(allow_from=["*"]), bus)
    queued = OutboundMessage("dummy", "chat", "in delivery")
    await bus.publish_outbound(queued)
    async with asyncio.timeout(1):
        assert await channel._handle_message("member", "chat", "first")
        assert not await channel._handle_message("member", "chat", "overflow")
        assert await channel._handle_message("member", "chat", "/stop")
        assert await bus.consume_outbound() is queued
        assert bus.outbound.empty()


async def test_email_waits_for_capacity_after_accepting_imap_uid():
    from hahobot.channels.email import EmailChannel
    from hahobot.config.schema import EmailConfig

    bus = MessageBus(inbound_maxsize=1)
    channel = EmailChannel(EmailConfig(allow_from=["*"]), bus)
    await bus.publish_inbound(InboundMessage("email", "sender", "sender", "first"))
    async with asyncio.timeout(1):
        publish = asyncio.create_task(channel._handle_message("sender", "sender", "next"))
        await asyncio.sleep(0)
        assert not publish.done()
        assert (await bus.consume_inbound()).content == "first"
        assert await publish
        assert (await bus.consume_inbound()).content == "next"
        assert bus.outbound.empty()


def test_channel_resolves_only_regular_delivery_files(delivery_dir) -> None:
    channel = _DummyChannel(SimpleNamespace(), MessageBus())
    channel._workspace = delivery_dir.parent
    nested = delivery_dir / "reports"
    nested.mkdir()
    report = nested / "report.txt"
    report.write_text("report")
    draft = channel._workspace / "draft.txt"
    draft.write_text("draft")
    (delivery_dir / "draft-link").symlink_to(draft)
    (delivery_dir / "report-link").symlink_to(report)

    assert channel.resolve_outbound_media("out/reports/report.txt") == report
    assert channel.resolve_outbound_media(delivery_dir / "report-link") == report
    for denied in (draft, delivery_dir / "draft-link", nested, delivery_dir / "missing"):
        assert channel.resolve_outbound_media(denied) is None


def test_channel_rejects_redirected_delivery_root(tmp_path) -> None:
    channel = _DummyChannel(SimpleNamespace(), MessageBus())
    channel._workspace = tmp_path / "workspace"
    channel._workspace.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "report.txt").write_text("private")
    (channel._workspace / "out").symlink_to(unrelated, target_is_directory=True)

    assert channel.resolve_outbound_media("out/report.txt") is None


def test_regular_file_cannot_be_its_own_delivery_directory(tmp_path) -> None:
    channel = _DummyChannel(SimpleNamespace(), MessageBus())
    channel._workspace = tmp_path
    (tmp_path / "out").write_text("a file")
    assert channel.resolve_outbound_media("out") is None
