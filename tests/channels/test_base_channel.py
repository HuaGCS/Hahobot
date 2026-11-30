from types import SimpleNamespace

from hahobot.bus.events import OutboundMessage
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
