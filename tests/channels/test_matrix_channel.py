import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import unquote

import pytest

pytest.importorskip("nio")
pytest.importorskip("nh3")
pytest.importorskip("mistune")
from nio import JoinResponse, RoomSendResponse

import hahobot.channels.matrix as matrix_module
from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.matrix import (
    MATRIX_HTML_FORMAT,
    TYPING_NOTICE_TIMEOUT_MS,
    MatrixChannel,
    _build_matrix_text_content,
)
from hahobot.config.schema import MatrixConfig

_ROOM_SEND_UNSET = object()


class _DummyTask:
    def __init__(self) -> None:
        self.cancelled = False

    def done(self) -> bool:
        return False

    def cancel(self) -> None:
        self.cancelled = True

    def __await__(self):
        async def _done():
            return None

        return _done().__await__()


class _FakeAsyncClient:
    def __init__(self, homeserver, user, store_path, config) -> None:
        self.homeserver = homeserver
        self.user = user
        self.store_path = store_path
        self.config = config
        self.user_id: str | None = None
        self.access_token: str | None = None
        self.device_id: str | None = None
        self.load_store_called = False
        self.stop_sync_forever_called = False
        self.join_calls: list[str] = []
        self.callbacks: list[tuple[object, object]] = []
        self.response_callbacks: list[tuple[object, object]] = []
        self.rooms: dict[str, object] = {}
        self.room_send_calls: list[dict[str, object]] = []
        self.typing_calls: list[tuple[str, bool, int]] = []
        self.typing_started = asyncio.Event()
        self.download_calls: list[dict[str, object]] = []
        self.upload_calls: list[dict[str, object]] = []
        self.download_response: object | None = None
        self.download_bytes: bytes = b"media"
        self.download_content_type: str = "application/octet-stream"
        self.download_filename: str | None = None
        self.upload_response: object | None = None
        self.content_repository_config_response: object = SimpleNamespace(upload_size=None)
        self.raise_on_send = False
        self.raise_on_typing = False
        self.raise_on_upload = False
        self.room_send_response: RoomSendResponse | None = RoomSendResponse(event_id="", room_id="")

    def add_event_callback(self, callback, event_type) -> None:
        self.callbacks.append((callback, event_type))

    def add_response_callback(self, callback, response_type) -> None:
        self.response_callbacks.append((callback, response_type))

    async def list_direct_rooms(self):
        return SimpleNamespace(rooms={})

    def load_store(self) -> None:
        self.load_store_called = True

    def stop_sync_forever(self) -> None:
        self.stop_sync_forever_called = True

    async def join(self, room_id: str) -> None:
        self.join_calls.append(room_id)

    async def _send(self, response_class, method, path, data=None, **kwargs):
        if response_class is JoinResponse and method == "POST" and "/join/" in path:
            encoded = path.split("/join/", 1)[1].split("?", 1)[0]
            room_id = unquote(encoded)
            assert data == "{}"
            self.join_calls.append(room_id)
            return JoinResponse(room_id=room_id)
        return response_class()

    async def room_send(
        self,
        room_id: str,
        message_type: str,
        content: dict[str, object],
        ignore_unverified_devices: object = _ROOM_SEND_UNSET,
    ) -> RoomSendResponse:
        call: dict[str, object] = {
            "room_id": room_id,
            "message_type": message_type,
            "content": content,
        }
        if ignore_unverified_devices is not _ROOM_SEND_UNSET:
            call["ignore_unverified_devices"] = ignore_unverified_devices
        self.room_send_calls.append(call)
        if self.raise_on_send:
            raise RuntimeError("send failed")
        return self.room_send_response

    async def room_typing(
        self,
        room_id: str,
        typing_state: bool = True,
        timeout: int = 30_000,
    ) -> None:
        self.typing_calls.append((room_id, typing_state, timeout))
        if typing_state:
            self.typing_started.set()
        if self.raise_on_typing:
            raise RuntimeError("typing failed")

    async def download(self, **kwargs):
        self.download_calls.append(kwargs)
        if self.download_response is not None:
            return self.download_response
        return matrix_module.MemoryDownloadResponse(
            body=self.download_bytes,
            content_type=self.download_content_type,
            filename=self.download_filename,
        )

    async def upload(
        self,
        data_provider,
        content_type: str | None = None,
        filename: str | None = None,
        filesize: int | None = None,
        encrypt: bool = False,
    ):
        if self.raise_on_upload:
            raise RuntimeError("upload failed")
        if isinstance(data_provider, (bytes, bytearray)):
            raise TypeError(
                f"data_provider type {type(data_provider)!r} is not of a usable type "
                "(Callable, IOBase)"
            )
        self.upload_calls.append(
            {
                "data_provider": data_provider,
                "content_type": content_type,
                "filename": filename,
                "filesize": filesize,
                "encrypt": encrypt,
            }
        )
        if self.upload_response is not None:
            return self.upload_response
        if encrypt:
            return (
                SimpleNamespace(content_uri="mxc://example.org/uploaded"),
                {
                    "v": "v2",
                    "iv": "iv",
                    "hashes": {"sha256": "hash"},
                    "key": {"alg": "A256CTR", "k": "key"},
                },
            )
        return SimpleNamespace(content_uri="mxc://example.org/uploaded"), None

    async def content_repository_config(self):
        return self.content_repository_config_response

    async def close(self) -> None:
        return None


def _make_config(**kwargs) -> MatrixConfig:
    kwargs.setdefault("allow_from", ["*"])
    return MatrixConfig(
        enabled=True,
        homeserver="https://matrix.org",
        access_token="token",
        user_id="@bot:matrix.org",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_start_skips_load_store_when_device_id_missing(monkeypatch, tmp_path) -> None:
    clients: list[_FakeAsyncClient] = []

    def _fake_client(*args, **kwargs) -> _FakeAsyncClient:
        client = _FakeAsyncClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "hahobot.channels.matrix.AsyncClientConfig",
        lambda **kwargs: SimpleNamespace(**kwargs),
    )
    monkeypatch.setattr("hahobot.channels.matrix.AsyncClient", _fake_client)

    channel = MatrixChannel(_make_config(device_id=""), MessageBus())
    await channel.start()

    assert len(clients) == 1
    assert clients[0].config.encryption_enabled is True
    assert clients[0].load_store_called is False
    assert len(clients[0].callbacks) == 3
    assert len(clients[0].response_callbacks) == 4

    await channel.stop()


@pytest.mark.asyncio
async def test_register_event_callbacks_uses_media_base_filter() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    channel._register_event_callbacks()

    assert len(client.callbacks) == 3
    assert client.callbacks[1][0] == channel._on_media_message
    assert client.callbacks[1][1] == matrix_module.MATRIX_MEDIA_EVENT_FILTER


def test_media_event_filter_does_not_match_text_events() -> None:
    assert not issubclass(matrix_module.RoomMessageText, matrix_module.MATRIX_MEDIA_EVENT_FILTER)


@pytest.mark.asyncio
async def test_start_disables_e2ee_when_configured(monkeypatch, tmp_path) -> None:
    clients: list[_FakeAsyncClient] = []

    def _fake_client(*args, **kwargs) -> _FakeAsyncClient:
        client = _FakeAsyncClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "hahobot.channels.matrix.AsyncClientConfig",
        lambda **kwargs: SimpleNamespace(**kwargs),
    )
    monkeypatch.setattr("hahobot.channels.matrix.AsyncClient", _fake_client)

    channel = MatrixChannel(_make_config(device_id="", e2ee_enabled=False), MessageBus())
    await channel.start()

    assert len(clients) == 1
    assert clients[0].config.encryption_enabled is False

    await channel.stop()


@pytest.mark.asyncio
async def test_stop_stops_sync_forever_before_close(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(device_id="DEVICE"), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    task = _DummyTask()

    channel.client = client
    channel._sync_task = task
    channel._running = True

    await channel.stop()

    assert channel._running is False
    assert client.stop_sync_forever_called is True
    assert task.cancelled is False


@pytest.mark.asyncio
async def test_room_invite_ignores_when_allow_list_is_empty() -> None:
    channel = MatrixChannel(_make_config(allow_from=[]), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    room = SimpleNamespace(room_id="!room:matrix.org")
    event = SimpleNamespace(sender="@alice:matrix.org")

    await channel._on_room_invite(room, event)

    assert client.join_calls == []


@pytest.mark.asyncio
async def test_room_invite_joins_when_sender_allowed() -> None:
    channel = MatrixChannel(_make_config(allow_from=["@alice:matrix.org"]), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    room = SimpleNamespace(room_id="!room:matrix.org")
    event = SimpleNamespace(sender="@alice:matrix.org")

    await channel._on_room_invite(room, event)

    assert client.join_calls == ["!room:matrix.org"]


@pytest.mark.asyncio
async def test_room_invite_respects_allow_list_when_configured() -> None:
    channel = MatrixChannel(_make_config(allow_from=["@bob:matrix.org"]), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    room = SimpleNamespace(room_id="!room:matrix.org")
    event = SimpleNamespace(sender="@alice:matrix.org")

    await channel._on_room_invite(room, event)

    assert client.join_calls == []


@pytest.mark.asyncio
async def test_sync_invite_fallback_joins_allowed_pending_invite() -> None:
    channel = MatrixChannel(_make_config(allow_from=["@alice:matrix.org"]), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    response = SimpleNamespace(
        rooms=SimpleNamespace(
            invite={
                "!room:matrix.org": SimpleNamespace(
                    invite_state=[SimpleNamespace(sender="@alice:matrix.org")]
                )
            }
        )
    )

    await channel._on_sync_invite_fallback(response)

    assert client.join_calls == ["!room:matrix.org"]


@pytest.mark.asyncio
async def test_on_message_sets_typing_for_allowed_sender() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs["sender_id"])
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room")
    event = SimpleNamespace(sender="@alice:matrix.org", body="Hello", source={})

    await channel._on_message(room, event)

    assert handled == ["@alice:matrix.org"]
    assert client.typing_calls == [
        ("!room:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS),
    ]


@pytest.mark.parametrize("media", [False, True])
async def test_saturated_inbound_preserves_previous_matrix_typing_owner(media):
    bus = MessageBus(inbound_maxsize=1)
    channel = MatrixChannel(_make_config(), bus)
    channel.client = _FakeAsyncClient("", "", "", None)
    channel._running = True
    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room")
    first = SimpleNamespace(sender="@alice:matrix.org", body="first", source={})
    second = SimpleNamespace(sender=first.sender, body="overflow", source={})
    await channel._on_message(room, first)
    try:
        owner = channel._typing_tasks[room.room_id]
        await asyncio.wait_for(channel.client.typing_started.wait(), 1)
        if media:
            channel._fetch_media_attachment = AsyncMock(return_value=(None, "[attachment]"))
            await channel._on_media_message(room, second)
        else:
            await channel._on_message(room, second)
        notice = bus.outbound.get_nowait()
        assert "/stop" in notice.content
        await channel.send(notice)
        assert channel.client.room_send_calls
        assert channel._typing_tasks[room.room_id] is owner
        assert channel.client.typing_calls == [(room.room_id, True, TYPING_NOTICE_TIMEOUT_MS)]
        await channel.send(OutboundMessage("matrix", room.room_id, "done"))
        assert room.room_id not in channel._typing_tasks
        assert channel.client.typing_calls[-1][1] is False
    finally:
        await channel._stop_typing_keepalive(room.room_id, clear_typing=False)


async def test_final_reply_while_first_matrix_typing_request_is_pending():
    channel = MatrixChannel(_make_config(), MessageBus())
    channel.client = _FakeAsyncClient("", "", "", None)
    channel._running = True
    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room")
    event = SimpleNamespace(sender="@alice:matrix.org", body="first", source={})
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def set_typing(_room_id, typing):
        if typing:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    channel._set_typing = set_typing
    inbound = asyncio.create_task(channel._on_message(room, event))
    try:
        async with asyncio.timeout(2):
            await started.wait()
            await channel.send(OutboundMessage("matrix", room.room_id, "done"))
            await inbound
        assert cancelled.is_set() and not channel._typing_tasks
    finally:
        inbound.cancel()
        await asyncio.gather(inbound, return_exceptions=True)
        await channel._stop_typing_keepalive(room.room_id, clear_typing=False)


@pytest.mark.asyncio
async def test_typing_keepalive_refreshes_periodically(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._running = True

    monkeypatch.setattr(matrix_module, "TYPING_KEEPALIVE_INTERVAL_MS", 10)

    await channel._start_typing_keepalive("!room:matrix.org")
    await asyncio.sleep(0.03)
    await channel._stop_typing_keepalive("!room:matrix.org", clear_typing=True)

    true_updates = [call for call in client.typing_calls if call[1] is True]
    assert len(true_updates) >= 2
    assert client.typing_calls[-1] == ("!room:matrix.org", False, TYPING_NOTICE_TIMEOUT_MS)


@pytest.mark.asyncio
async def test_on_message_skips_typing_for_self_message() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room")
    event = SimpleNamespace(sender="@bot:matrix.org", body="Hello", source={})

    await channel._on_message(room, event)

    assert client.typing_calls == []


@pytest.mark.asyncio
async def test_on_message_skips_typing_for_denied_sender() -> None:
    channel = MatrixChannel(_make_config(allow_from=["@bob:matrix.org"]), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs["sender_id"])

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room")
    event = SimpleNamespace(sender="@alice:matrix.org", body="Hello", source={})

    await channel._on_message(room, event)

    assert handled == []
    assert client.typing_calls == []


@pytest.mark.asyncio
async def test_on_message_mention_policy_requires_mx_mentions() -> None:
    channel = MatrixChannel(_make_config(group_policy="mention"), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs["sender_id"])

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)
    event = SimpleNamespace(sender="@alice:matrix.org", body="Hello", source={"content": {}})

    await channel._on_message(room, event)

    assert handled == []
    assert client.typing_calls == []


@pytest.mark.asyncio
async def test_on_message_mention_policy_accepts_bot_user_mentions() -> None:
    channel = MatrixChannel(_make_config(group_policy="mention"), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs["sender_id"])
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="Hello",
        source={"content": {"m.mentions": {"user_ids": ["@bot:matrix.org"]}}},
    )

    await channel._on_message(room, event)

    assert handled == ["@alice:matrix.org"]
    assert client.typing_calls == [("!room:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)]


@pytest.mark.asyncio
async def test_on_message_mention_policy_allows_direct_room_without_mentions() -> None:
    channel = MatrixChannel(_make_config(group_policy="mention"), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs["sender_id"])
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!dm:matrix.org", display_name="DM", member_count=2)
    event = SimpleNamespace(sender="@alice:matrix.org", body="Hello", source={"content": {}})

    await channel._on_message(room, event)

    assert handled == ["@alice:matrix.org"]
    assert client.typing_calls == [("!dm:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)]


@pytest.mark.asyncio
async def test_on_message_allowlist_policy_requires_room_id() -> None:
    channel = MatrixChannel(
        _make_config(group_policy="allowlist", group_allow_from=["!allowed:matrix.org"]),
        MessageBus(),
    )
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs["chat_id"])
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    denied_room = SimpleNamespace(
        room_id="!denied:matrix.org", display_name="Denied", member_count=3
    )
    event = SimpleNamespace(sender="@alice:matrix.org", body="Hello", source={"content": {}})
    await channel._on_message(denied_room, event)

    allowed_room = SimpleNamespace(
        room_id="!allowed:matrix.org",
        display_name="Allowed",
        member_count=3,
    )
    await channel._on_message(allowed_room, event)

    assert handled == ["!allowed:matrix.org"]
    assert client.typing_calls == [("!allowed:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)]


@pytest.mark.asyncio
async def test_on_message_room_mention_requires_opt_in() -> None:
    channel = MatrixChannel(_make_config(group_policy="mention"), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[str] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs["sender_id"])
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)
    room_mention_event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="Hello everyone",
        source={"content": {"m.mentions": {"room": True}}},
    )

    channel.config.allow_room_mentions = False
    await channel._on_message(room, room_mention_event)
    assert handled == []
    assert client.typing_calls == []

    channel.config.allow_room_mentions = True
    await channel._on_message(room, room_mention_event)
    assert handled == ["@alice:matrix.org"]
    assert client.typing_calls == [("!room:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)]


@pytest.mark.asyncio
async def test_on_message_sets_thread_metadata_when_threaded_event() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="Hello",
        event_id="$reply1",
        source={
            "content": {
                "m.relates_to": {
                    "rel_type": "m.thread",
                    "event_id": "$root1",
                }
            }
        },
    )

    await channel._on_message(room, event)

    assert len(handled) == 1
    metadata = handled[0]["metadata"]
    assert metadata["thread_root_event_id"] == "$root1"
    assert metadata["thread_reply_to_event_id"] == "$reply1"
    assert metadata["event_id"] == "$reply1"
    assert handled[0]["session_key"] == "matrix:!room:matrix.org:thread:$root1"


@pytest.mark.asyncio
async def test_on_message_keeps_matrix_thread_sessions_independent() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)

    def _thread_event(body: str, event_id: str, root_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            sender="@alice:matrix.org",
            body=body,
            event_id=event_id,
            source={
                "content": {
                    "m.relates_to": {
                        "rel_type": "m.thread",
                        "event_id": root_id,
                    }
                }
            },
        )

    await channel._on_message(room, _thread_event("Plan the wedding", "$reply1", "$root1"))
    await channel._on_message(room, _thread_event("Pick a gift", "$reply2", "$root1"))
    await channel._on_message(room, _thread_event("/new", "$reply3", "$root2"))

    assert [message["chat_id"] for message in handled] == [
        "!room:matrix.org",
        "!room:matrix.org",
        "!room:matrix.org",
    ]
    assert [message["session_key"] for message in handled] == [
        "matrix:!room:matrix.org:thread:$root1",
        "matrix:!room:matrix.org:thread:$root1",
        "matrix:!room:matrix.org:thread:$root2",
    ]
    assert handled[2]["content"] == "/new"


@pytest.mark.asyncio
async def test_on_message_keeps_non_threaded_room_session() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=3)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="Hello",
        event_id="$event1",
        source={"content": {}},
    )

    await channel._on_message(room, event)

    assert len(handled) == 1
    assert handled[0]["session_key"] is None


@pytest.mark.asyncio
async def test_on_media_message_downloads_attachment_and_sets_metadata(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.download_bytes = b"image"
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> bool:
        handled.append(kwargs)
        return True

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="photo.png",
        url="mxc://example.org/mediaid",
        event_id="$event1",
        source={
            "content": {
                "msgtype": "m.image",
                "info": {"mimetype": "image/png", "size": 5},
            }
        },
    )

    await channel._on_media_message(room, event)

    assert len(client.download_calls) == 1
    assert len(handled) == 1
    assert client.typing_calls == [("!room:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)]

    media_paths = handled[0]["media"]
    assert isinstance(media_paths, list) and len(media_paths) == 1
    media_path = Path(media_paths[0])
    assert media_path.is_file()
    assert media_path.read_bytes() == b"image"

    metadata = handled[0]["metadata"]
    attachments = metadata["attachments"]
    assert isinstance(attachments, list) and len(attachments) == 1
    assert attachments[0]["type"] == "image"
    assert attachments[0]["mxc_url"] == "mxc://example.org/mediaid"
    assert attachments[0]["path"] == str(media_path)
    assert "[attachment: " in handled[0]["content"]


@pytest.mark.asyncio
async def test_on_media_message_sets_thread_metadata_when_threaded_event(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.download_bytes = b"image"
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="photo.png",
        url="mxc://example.org/mediaid",
        event_id="$event1",
        source={
            "content": {
                "msgtype": "m.image",
                "info": {"mimetype": "image/png", "size": 5},
                "m.relates_to": {
                    "rel_type": "m.thread",
                    "event_id": "$root1",
                },
            }
        },
    )

    await channel._on_media_message(room, event)

    assert len(handled) == 1
    metadata = handled[0]["metadata"]
    assert metadata["thread_root_event_id"] == "$root1"
    assert metadata["thread_reply_to_event_id"] == "$event1"
    assert metadata["event_id"] == "$event1"
    assert handled[0]["session_key"] == "matrix:!room:matrix.org:thread:$root1"


@pytest.mark.asyncio
async def test_on_media_message_respects_declared_size_limit(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    channel = MatrixChannel(_make_config(max_media_bytes=3), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="large.bin",
        url="mxc://example.org/large",
        event_id="$event2",
        source={"content": {"msgtype": "m.file", "info": {"size": 10}}},
    )

    await channel._on_media_message(room, event)

    assert client.download_calls == []
    assert len(handled) == 1
    assert handled[0]["media"] == []
    assert handled[0]["metadata"]["attachments"] == []
    assert "[attachment: large.bin - too large]" in handled[0]["content"]


@pytest.mark.asyncio
async def test_on_media_message_uses_server_limit_when_smaller_than_local_limit(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    channel = MatrixChannel(_make_config(max_media_bytes=10), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.content_repository_config_response = SimpleNamespace(upload_size=3)
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="large.bin",
        url="mxc://example.org/large",
        event_id="$event2_server",
        source={"content": {"msgtype": "m.file", "info": {"size": 5}}},
    )

    await channel._on_media_message(room, event)

    assert client.download_calls == []
    assert len(handled) == 1
    assert handled[0]["media"] == []
    assert handled[0]["metadata"]["attachments"] == []
    assert "[attachment: large.bin - too large]" in handled[0]["content"]


@pytest.mark.asyncio
async def test_on_media_message_handles_download_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.download_response = matrix_module.DownloadError("download failed")
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="photo.png",
        url="mxc://example.org/mediaid",
        event_id="$event3",
        source={"content": {"msgtype": "m.image"}},
    )

    await channel._on_media_message(room, event)

    assert len(client.download_calls) == 1
    assert len(handled) == 1
    assert handled[0]["media"] == []
    assert handled[0]["metadata"]["attachments"] == []
    assert "[attachment: photo.png - download failed]" in handled[0]["content"]


@pytest.mark.asyncio
async def test_on_media_message_decrypts_encrypted_media(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        matrix_module,
        "decrypt_attachment",
        lambda ciphertext, key, sha256, iv: b"plain",
    )

    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.download_bytes = b"cipher"
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="secret.txt",
        url="mxc://example.org/encrypted",
        event_id="$event4",
        key={"k": "key"},
        hashes={"sha256": "hash"},
        iv="iv",
        source={"content": {"msgtype": "m.file", "info": {"size": 6}}},
    )

    await channel._on_media_message(room, event)

    assert len(handled) == 1
    media_path = Path(handled[0]["media"][0])
    assert media_path.read_bytes() == b"plain"
    attachment = handled[0]["metadata"]["attachments"][0]
    assert attachment["encrypted"] is True
    assert attachment["size_bytes"] == 5


@pytest.mark.asyncio
async def test_on_media_message_handles_decrypt_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("hahobot.channels.matrix.get_data_dir", lambda: tmp_path)

    def _raise(*args, **kwargs):
        raise matrix_module.EncryptionError("boom")

    monkeypatch.setattr(matrix_module, "decrypt_attachment", _raise)

    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.download_bytes = b"cipher"
    channel.client = client

    handled: list[dict[str, object]] = []

    async def _fake_handle_message(**kwargs) -> None:
        handled.append(kwargs)

    channel._handle_message = _fake_handle_message  # type: ignore[method-assign]

    room = SimpleNamespace(room_id="!room:matrix.org", display_name="Test room", member_count=2)
    event = SimpleNamespace(
        sender="@alice:matrix.org",
        body="secret.txt",
        url="mxc://example.org/encrypted",
        event_id="$event5",
        key={"k": "key"},
        hashes={"sha256": "hash"},
        iv="iv",
        source={"content": {"msgtype": "m.file"}},
    )

    await channel._on_media_message(room, event)

    assert len(handled) == 1
    assert handled[0]["media"] == []
    assert handled[0]["metadata"]["attachments"] == []
    assert "[attachment: secret.txt - download failed]" in handled[0]["content"]


@pytest.mark.asyncio
async def test_send_clears_typing_after_send() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    await channel.send(OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content="Hi"))

    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"] == {
        "msgtype": "m.text",
        "body": "Hi",
        "m.mentions": {},
    }
    assert client.room_send_calls[0]["ignore_unverified_devices"] is True
    assert client.typing_calls[-1] == ("!room:matrix.org", False, TYPING_NOTICE_TIMEOUT_MS)


@pytest.mark.asyncio
async def test_send_uploads_media_and_sends_file_event(delivery_dir) -> None:
    channel = MatrixChannel(_make_config(), MessageBus(), workspace=delivery_dir.parent)
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    file_path = delivery_dir / "test.txt"
    file_path.write_text("hello", encoding="utf-8")

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="Please review.",
            media=[str(file_path)],
        )
    )

    assert len(client.upload_calls) == 1
    assert not isinstance(client.upload_calls[0]["data_provider"], (bytes, bytearray))
    assert hasattr(client.upload_calls[0]["data_provider"], "read")
    assert client.upload_calls[0]["filename"] == "test.txt"
    assert client.upload_calls[0]["filesize"] == 5
    assert len(client.room_send_calls) == 2
    assert client.room_send_calls[0]["content"]["msgtype"] == "m.file"
    assert client.room_send_calls[0]["content"]["url"] == "mxc://example.org/uploaded"
    assert client.room_send_calls[1]["content"]["body"] == "Please review."


@pytest.mark.asyncio
async def test_send_adds_thread_relates_to_for_thread_metadata() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    metadata = {
        "thread_root_event_id": "$root1",
        "thread_reply_to_event_id": "$reply1",
    }
    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="Hi",
            metadata=metadata,
        )
    )

    content = client.room_send_calls[0]["content"]
    assert content["m.relates_to"] == {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }


@pytest.mark.asyncio
async def test_send_uses_encrypted_media_payload_in_encrypted_room(delivery_dir) -> None:
    channel = MatrixChannel(
        _make_config(e2ee_enabled=True), MessageBus(), workspace=delivery_dir.parent
    )
    client = _FakeAsyncClient("", "", "", None)
    client.rooms["!encrypted:matrix.org"] = SimpleNamespace(encrypted=True)
    channel.client = client

    file_path = delivery_dir / "secret.txt"
    file_path.write_text("topsecret", encoding="utf-8")

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!encrypted:matrix.org",
            content="",
            media=[str(file_path)],
        )
    )

    assert len(client.upload_calls) == 1
    assert client.upload_calls[0]["encrypt"] is True
    assert len(client.room_send_calls) == 1
    content = client.room_send_calls[0]["content"]
    assert content["msgtype"] == "m.file"
    assert "file" in content
    assert "url" not in content
    assert content["file"]["url"] == "mxc://example.org/uploaded"
    assert content["file"]["hashes"]["sha256"] == "hash"


@pytest.mark.asyncio
async def test_send_does_not_parse_attachment_marker_without_media(tmp_path) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    missing_path = tmp_path / "missing.txt"
    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content=f"[attachment: {missing_path}]",
        )
    )

    assert client.upload_calls == []
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == f"[attachment: {missing_path}]"


@pytest.mark.asyncio
async def test_send_passes_thread_relates_to_to_attachment_upload(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._server_upload_limit_checked = True
    channel._server_upload_limit_bytes = None

    captured: dict[str, object] = {}

    async def _fake_upload_and_send_attachment(
        *,
        room_id: str,
        path: Path,
        limit_bytes: int,
        relates_to: dict[str, object] | None = None,
    ) -> str | None:
        captured["relates_to"] = relates_to
        return None

    monkeypatch.setattr(channel, "_upload_and_send_attachment", _fake_upload_and_send_attachment)

    metadata = {
        "thread_root_event_id": "$root1",
        "thread_reply_to_event_id": "$reply1",
    }
    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="Hi",
            media=["/tmp/fake.txt"],
            metadata=metadata,
        )
    )

    assert captured["relates_to"] == {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }


@pytest.mark.asyncio
async def test_send_workspace_restriction_blocks_external_attachment(tmp_path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    file_path = tmp_path / "external.txt"
    file_path.write_text("outside", encoding="utf-8")

    channel = MatrixChannel(
        _make_config(),
        MessageBus(),
        restrict_to_workspace=True,
        workspace=workspace,
    )
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="",
            media=[str(file_path)],
        )
    )

    assert client.upload_calls == []
    assert len(client.room_send_calls) == 1
    assert (
        client.room_send_calls[0]["content"]["body"] == "[attachment: external.txt - upload failed]"
    )


@pytest.mark.asyncio
async def test_send_handles_upload_exception_and_reports_failure(delivery_dir) -> None:
    channel = MatrixChannel(_make_config(), MessageBus(), workspace=delivery_dir.parent)
    client = _FakeAsyncClient("", "", "", None)
    client.raise_on_upload = True
    channel.client = client

    file_path = delivery_dir / "broken.txt"
    file_path.write_text("hello", encoding="utf-8")

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="Please review.",
            media=[str(file_path)],
        )
    )

    assert len(client.upload_calls) == 0
    assert len(client.room_send_calls) == 1
    assert (
        client.room_send_calls[0]["content"]["body"]
        == "Please review.\n[attachment: broken.txt - upload failed]"
    )


@pytest.mark.asyncio
async def test_send_uses_server_upload_limit_when_smaller_than_local_limit(delivery_dir) -> None:
    channel = MatrixChannel(
        _make_config(max_media_bytes=10), MessageBus(), workspace=delivery_dir.parent
    )
    client = _FakeAsyncClient("", "", "", None)
    client.content_repository_config_response = SimpleNamespace(upload_size=3)
    channel.client = client

    file_path = delivery_dir / "tiny.txt"
    file_path.write_text("hello", encoding="utf-8")

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="",
            media=[str(file_path)],
        )
    )

    assert client.upload_calls == []
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == "[attachment: tiny.txt - too large]"


@pytest.mark.asyncio
async def test_send_blocks_all_outbound_media_when_limit_is_zero(delivery_dir) -> None:
    channel = MatrixChannel(
        _make_config(max_media_bytes=0), MessageBus(), workspace=delivery_dir.parent
    )
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    file_path = delivery_dir / "empty.txt"
    file_path.write_bytes(b"")

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="",
            media=[str(file_path)],
        )
    )

    assert client.upload_calls == []
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == "[attachment: empty.txt - too large]"


@pytest.mark.asyncio
async def test_send_omits_ignore_unverified_devices_when_e2ee_disabled() -> None:
    channel = MatrixChannel(_make_config(e2ee_enabled=False), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    await channel.send(OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content="Hi"))

    assert len(client.room_send_calls) == 1
    assert "ignore_unverified_devices" not in client.room_send_calls[0]


@pytest.mark.asyncio
async def test_send_stops_typing_keepalive_task() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._running = True

    await channel._start_typing_keepalive("!room:matrix.org")
    assert "!room:matrix.org" in channel._typing_tasks

    await channel.send(OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content="Hi"))

    assert "!room:matrix.org" not in channel._typing_tasks
    assert client.typing_calls[-1] == ("!room:matrix.org", False, TYPING_NOTICE_TIMEOUT_MS)


@pytest.mark.asyncio
async def test_send_progress_keeps_typing_keepalive_running() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._running = True

    await channel._start_typing_keepalive("!room:matrix.org")
    await asyncio.wait_for(client.typing_started.wait(), 1)
    assert "!room:matrix.org" in channel._typing_tasks

    await channel.send(
        OutboundMessage(
            channel="matrix",
            chat_id="!room:matrix.org",
            content="working...",
            metadata={"_progress": True, "_progress_kind": "reasoning"},
        )
    )

    assert "!room:matrix.org" in channel._typing_tasks
    assert client.typing_calls[-1] == ("!room:matrix.org", True, TYPING_NOTICE_TIMEOUT_MS)

    await channel.stop()


@pytest.mark.asyncio
async def test_send_clears_typing_when_send_fails() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.raise_on_send = True
    channel.client = client

    with pytest.raises(RuntimeError, match="send failed"):
        await channel.send(
            OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content="Hi")
        )

    assert client.typing_calls[-1] == ("!room:matrix.org", False, TYPING_NOTICE_TIMEOUT_MS)


@pytest.mark.asyncio
async def test_send_adds_formatted_body_for_markdown() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    markdown_text = "# Headline\n\n- [x] done\n\n| A | B |\n| - | - |\n| 1 | 2 |"
    await channel.send(
        OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=markdown_text)
    )

    content = client.room_send_calls[0]["content"]
    assert content["msgtype"] == "m.text"
    assert content["body"] == markdown_text
    assert content["m.mentions"] == {}
    assert content["format"] == MATRIX_HTML_FORMAT
    assert "<h1>Headline</h1>" in str(content["formatted_body"])
    assert "<table>" in str(content["formatted_body"])
    assert "<li>[x] done</li>" in str(content["formatted_body"])


@pytest.mark.asyncio
async def test_send_adds_formatted_body_for_inline_url_superscript_subscript() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    markdown_text = "Visit https://example.com and x^2^ plus H~2~O."
    await channel.send(
        OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=markdown_text)
    )

    content = client.room_send_calls[0]["content"]
    assert content["msgtype"] == "m.text"
    assert content["body"] == markdown_text
    assert content["m.mentions"] == {}
    assert content["format"] == MATRIX_HTML_FORMAT
    assert '<a href="https://example.com" rel="noopener noreferrer">' in str(
        content["formatted_body"]
    )
    assert "<sup>2</sup>" in str(content["formatted_body"])
    assert "<sub>2</sub>" in str(content["formatted_body"])


@pytest.mark.asyncio
async def test_send_sanitizes_disallowed_link_scheme() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    markdown_text = "[click](javascript:alert(1))"
    await channel.send(
        OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=markdown_text)
    )

    formatted_body = str(client.room_send_calls[0]["content"]["formatted_body"])
    assert "javascript:" not in formatted_body
    assert "<a" in formatted_body
    assert "href=" not in formatted_body


def test_matrix_html_cleaner_strips_event_handlers_and_script_tags() -> None:
    dirty_html = '<a href="https://example.com" onclick="evil()">x</a><script>alert(1)</script>'
    cleaned_html = matrix_module.MATRIX_HTML_CLEANER.clean(dirty_html)

    assert "<script" not in cleaned_html
    assert "onclick=" not in cleaned_html
    assert '<a href="https://example.com"' in cleaned_html


@pytest.mark.asyncio
async def test_send_keeps_only_mxc_image_sources() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    markdown_text = "![ok](mxc://example.org/mediaid) ![no](https://example.com/a.png)"
    await channel.send(
        OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=markdown_text)
    )

    formatted_body = str(client.room_send_calls[0]["content"]["formatted_body"])
    assert 'src="mxc://example.org/mediaid"' in formatted_body
    assert 'src="https://example.com/a.png"' not in formatted_body


@pytest.mark.asyncio
async def test_send_falls_back_to_plaintext_when_markdown_render_fails(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    def _raise(text: str) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(matrix_module, "MATRIX_MARKDOWN", _raise)
    markdown_text = "# Headline"
    await channel.send(
        OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=markdown_text)
    )

    content = client.room_send_calls[0]["content"]
    assert content == {"msgtype": "m.text", "body": markdown_text, "m.mentions": {}}


@pytest.mark.asyncio
async def test_send_keeps_plaintext_only_for_plain_text() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    text = "just a normal sentence without markdown markers"
    await channel.send(OutboundMessage(channel="matrix", chat_id="!room:matrix.org", content=text))

    assert client.room_send_calls[0]["content"] == {
        "msgtype": "m.text",
        "body": text,
        "m.mentions": {},
    }


def test_build_matrix_text_content_basic_text() -> None:
    """Test basic text content without HTML formatting."""
    result = _build_matrix_text_content("Hello, World!")
    expected = {"msgtype": "m.text", "body": "Hello, World!", "m.mentions": {}}
    assert expected == result


def test_build_matrix_text_content_with_markdown() -> None:
    """Test text content with markdown that renders to HTML."""
    text = "*Hello* **World**"
    result = _build_matrix_text_content(text)
    assert "msgtype" in result
    assert "body" in result
    assert result["body"] == text
    assert "format" in result
    assert result["format"] == "org.matrix.custom.html"
    assert "formatted_body" in result
    assert isinstance(result["formatted_body"], str)
    assert len(result["formatted_body"]) > 0


def test_build_matrix_text_content_with_event_id() -> None:
    """Test text content with event_id for message replacement."""
    event_id = "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"
    result = _build_matrix_text_content("Updated message", event_id)
    assert "msgtype" in result
    assert "body" in result
    assert result["m.new_content"]
    assert result["m.new_content"]["body"] == "Updated message"
    assert result["m.relates_to"]["rel_type"] == "m.replace"
    assert result["m.relates_to"]["event_id"] == event_id


def test_build_matrix_text_content_with_event_id_preserves_thread_relation() -> None:
    """Thread relations for edits should stay inside m.new_content."""
    relates_to = {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }
    result = _build_matrix_text_content("Updated message", "event-1", relates_to)

    assert result["m.relates_to"] == {
        "rel_type": "m.replace",
        "event_id": "event-1",
    }
    assert result["m.new_content"]["m.relates_to"] == relates_to


def test_build_matrix_text_content_no_event_id() -> None:
    """Test that when event_id is not provided, no extra properties are added."""
    result = _build_matrix_text_content("Regular message")

    # Basic required properties should be present
    assert "msgtype" in result
    assert "body" in result
    assert result["body"] == "Regular message"

    # Extra properties for replacement should NOT be present
    assert "m.relates_to" not in result
    assert "m.new_content" not in result
    assert "format" not in result
    assert "formatted_body" not in result


def test_build_matrix_text_content_plain_text_no_html() -> None:
    """Test plain text that should not include HTML formatting."""
    result = _build_matrix_text_content("Simple plain text")
    assert "msgtype" in result
    assert "body" in result
    assert "format" not in result
    assert "formatted_body" not in result


@pytest.mark.asyncio
async def test_send_room_content_returns_room_send_response():
    """Test that _send_room_content returns the response from client.room_send."""
    client = _FakeAsyncClient("", "", "", None)
    channel = MatrixChannel(_make_config(), MessageBus())
    channel.client = client

    room_id = "!test_room:matrix.org"
    content = {"msgtype": "m.text", "body": "Hello World"}

    result = await channel._send_room_content(room_id, content)

    assert result is client.room_send_response


@pytest.mark.asyncio
async def test_send_raises_when_room_send_returns_error(monkeypatch) -> None:
    class _FakeRoomSendError:
        def __str__(self) -> str:
            return "temporary homeserver failure"

    client = _FakeAsyncClient("", "", "", None)
    client.room_send_response = _FakeRoomSendError()
    channel = MatrixChannel(_make_config(), MessageBus())
    channel.client = client
    monkeypatch.setattr(matrix_module, "RoomSendError", _FakeRoomSendError)

    with pytest.raises(RuntimeError, match="temporary homeserver failure"):
        await channel.send(
            OutboundMessage(
                channel="matrix",
                chat_id="!room:matrix.org",
                content="hello",
            )
        )


@pytest.mark.asyncio
async def test_send_delta_creates_stream_buffer_and_sends_initial_message() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    client.room_send_response.event_id = "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"

    await channel.send_delta("!room:matrix.org", "Hello")

    assert ("!room:matrix.org", None, None) in channel._stream_bufs
    buf = channel._stream_bufs[("!room:matrix.org", None, None)]
    assert buf.text == "Hello"
    assert buf.event_id == "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == "Hello"


@pytest.mark.asyncio
async def test_send_delta_raises_when_client_is_not_initialized() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())

    with pytest.raises(RuntimeError, match="client is not initialized"):
        await channel.send_delta(
            "!room:matrix.org",
            "Hello",
            {"_stream_delta": True, "_delivery_id": "delivery-1"},
        )


@pytest.mark.asyncio
async def test_send_delta_appends_without_sending_before_edit_interval(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    client.room_send_response.event_id = "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"

    now = 100.0
    monkeypatch.setattr(channel, "monotonic_time", lambda: now)

    await channel.send_delta("!room:matrix.org", "Hello")
    assert len(client.room_send_calls) == 1

    await channel.send_delta("!room:matrix.org", " world")
    assert len(client.room_send_calls) == 1

    buf = channel._stream_bufs[("!room:matrix.org", None, None)]
    assert buf.text == "Hello world"
    assert buf.event_id == "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"


@pytest.mark.asyncio
async def test_send_delta_edits_again_after_interval(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    client.room_send_response.event_id = "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo"

    times = [100.0, 102.0, 104.0, 106.0, 108.0]
    times.reverse()
    monkeypatch.setattr(channel, "monotonic_time", lambda: times and times.pop())

    await channel.send_delta("!room:matrix.org", "Hello")
    await channel.send_delta("!room:matrix.org", " world")

    assert len(client.room_send_calls) == 2
    first_content = client.room_send_calls[0]["content"]
    second_content = client.room_send_calls[1]["content"]

    assert "body" in first_content
    assert first_content["body"] == "Hello"
    assert "m.relates_to" not in first_content

    assert "body" in second_content
    assert "m.relates_to" in second_content
    assert second_content["body"] == "Hello world"
    assert second_content["m.relates_to"] == {
        "rel_type": "m.replace",
        "event_id": "$8E2XVyINbEhcuAxvxd1d9JhQosNPzkVoU8TrbCAvyHo",
    }


@pytest.mark.asyncio
async def test_send_delta_stream_end_replaces_existing_message() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    channel._stream_bufs[("!room:matrix.org", None, None)] = matrix_module._StreamBuf(
        text="Final text",
        event_id="event-1",
        last_edit=100.0,
    )

    await channel.send_delta("!room:matrix.org", "", {"_stream_end": True})

    assert ("!room:matrix.org", None, None) not in channel._stream_bufs
    assert client.typing_calls[-1] == ("!room:matrix.org", False, TYPING_NOTICE_TIMEOUT_MS)
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == "Final text"
    assert client.room_send_calls[0]["content"]["m.relates_to"] == {
        "rel_type": "m.replace",
        "event_id": "event-1",
    }


@pytest.mark.asyncio
async def test_send_delta_stream_end_sends_initial_message_without_event_id() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._stream_bufs[("!room:matrix.org", None, None)] = matrix_module._StreamBuf(
        text="Final text"
    )

    await channel.send_delta("!room:matrix.org", "", {"_stream_end": True})

    assert ("!room:matrix.org", None, None) not in channel._stream_bufs
    assert len(client.room_send_calls) == 1
    assert client.room_send_calls[0]["content"]["body"] == "Final text"
    assert "m.relates_to" not in client.room_send_calls[0]["content"]


@pytest.mark.asyncio
async def test_send_delta_stream_end_failure_keeps_buffer_for_retry() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    channel._stream_bufs[("!room:matrix.org", None, None)] = matrix_module._StreamBuf(
        text="Final text",
        event_id="event-1",
    )
    client.raise_on_send = True

    with pytest.raises(RuntimeError, match="send failed"):
        await channel.send_delta("!room:matrix.org", "", {"_stream_end": True})

    assert ("!room:matrix.org", None, None) in channel._stream_bufs

    client.raise_on_send = False
    await channel.send_delta("!room:matrix.org", "", {"_stream_end": True})

    assert ("!room:matrix.org", None, None) not in channel._stream_bufs
    assert len(client.room_send_calls) == 2


@pytest.mark.asyncio
async def test_send_delta_starts_threaded_stream_inside_thread() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    client.room_send_response.event_id = "event-1"

    metadata = {
        "thread_root_event_id": "$root1",
        "thread_reply_to_event_id": "$reply1",
    }
    await channel.send_delta("!room:matrix.org", "Hello", metadata)

    assert client.room_send_calls[0]["content"]["m.relates_to"] == {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }


@pytest.mark.asyncio
async def test_send_delta_threaded_edit_keeps_replace_and_thread_relation(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    client.room_send_response.event_id = "event-1"

    times = [100.0, 102.0, 104.0]
    times.reverse()
    monkeypatch.setattr(channel, "monotonic_time", lambda: times and times.pop())

    metadata = {
        "thread_root_event_id": "$root1",
        "thread_reply_to_event_id": "$reply1",
    }
    await channel.send_delta("!room:matrix.org", "Hello", metadata)
    await channel.send_delta("!room:matrix.org", " world", metadata)
    await channel.send_delta("!room:matrix.org", "", {"_stream_end": True, **metadata})

    edit_content = client.room_send_calls[1]["content"]
    final_content = client.room_send_calls[2]["content"]

    assert edit_content["m.relates_to"] == {
        "rel_type": "m.replace",
        "event_id": "event-1",
    }
    assert edit_content["m.new_content"]["m.relates_to"] == {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }
    assert final_content["m.relates_to"] == {
        "rel_type": "m.replace",
        "event_id": "event-1",
    }
    assert final_content["m.new_content"]["m.relates_to"] == {
        "rel_type": "m.thread",
        "event_id": "$root1",
        "m.in_reply_to": {"event_id": "$reply1"},
        "is_falling_back": True,
    }


@pytest.mark.asyncio
async def test_send_delta_stream_end_noop_when_buffer_missing() -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    await channel.send_delta("!room:matrix.org", "", {"_stream_end": True})

    assert client.room_send_calls == []
    assert client.typing_calls == []


@pytest.mark.asyncio
async def test_send_delta_on_error_stops_typing(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    client.raise_on_send = True
    channel.client = client

    now = 100.0
    monkeypatch.setattr(channel, "monotonic_time", lambda: now)

    metadata = {
        "room_id": "!room:matrix.org",
        "_stream_delta": True,
        "_delivery_id": "delivery-1",
    }
    with pytest.raises(RuntimeError, match="send failed"):
        await channel.send_delta("!room:matrix.org", "Hello", metadata)

    assert ("!room:matrix.org", None, None) in channel._stream_bufs
    assert channel._stream_bufs[("!room:matrix.org", None, None)].text == "Hello"
    assert len(client.room_send_calls) == 1

    assert len(client.typing_calls) == 1

    client.raise_on_send = False
    await channel.send_delta("!room:matrix.org", "Hello", metadata)

    assert channel._stream_bufs[("!room:matrix.org", None, None)].text == "Hello"
    assert len(client.room_send_calls) == 2


@pytest.mark.asyncio
async def test_send_delta_ignores_whitespace_only_delta(monkeypatch) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client

    now = 100.0
    monkeypatch.setattr(channel, "monotonic_time", lambda: now)

    await channel.send_delta("!room:matrix.org", "   ")

    assert ("!room:matrix.org", None, None) in channel._stream_bufs
    assert channel._stream_bufs[("!room:matrix.org", None, None)].text == "   "
    assert client.room_send_calls == []


def test_session_save_replaces_state_with_owner_only_access(tmp_path) -> None:
    channel = MatrixChannel(_make_config(), MessageBus())
    channel.session_path = tmp_path / "session.json"
    channel.session_path.write_text("{}")
    channel.session_path.chmod(0o644)
    previous = channel.session_path.stat()
    channel._write_session_to_disk(SimpleNamespace(access_token="test-token", device_id="D"))
    assert json.loads(channel.session_path.read_text()) == {
        "access_token": "test-token",
        "device_id": "D",
    }
    current = channel.session_path.stat()
    if os.name == "posix":
        assert current.st_ino != previous.st_ino
        assert current.st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_start_owns_sync_until_stopped(monkeypatch, tmp_path):
    channel = MatrixChannel(_make_config(device_id="DEVICE"), MessageBus())
    started = asyncio.Event()
    stopped = asyncio.Event()
    client = _FakeAsyncClient("", "", "", None)
    client.stop_sync_forever = stopped.set
    monkeypatch.setattr(matrix_module, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(matrix_module, "get_data_dir", lambda: tmp_path)

    async def sync_forever(**kwargs):
        started.set()
        await stopped.wait()

    client.sync_forever = sync_forever
    owner = asyncio.create_task(channel.start())
    await asyncio.wait_for(started.wait(), 1)
    assert not owner.done()
    await channel.stop()
    await asyncio.wait_for(owner, 1)
    assert channel.client is None
    assert not channel.is_running


@pytest.mark.asyncio
async def test_room_threads_without_stream_ids_finalize_separately():
    channel = MatrixChannel(_make_config(), MessageBus())
    client = _FakeAsyncClient("", "", "", None)
    channel.client = client
    for thread in ("one", "two"):
        client.room_send_response.event_id = thread + "-response"
        await channel.send_delta("room", thread, {"thread_root_event_id": thread})
    for thread in ("one", "two"):
        await channel.send_delta("room", "!", {"thread_root_event_id": thread})
        await channel.send_delta("room", "", {"_stream_end": True, "thread_root_event_id": thread})
        content = client.room_send_calls[-1]["content"]
        assert content["body"] == thread + "!"
        assert content["m.relates_to"]["event_id"] == thread + "-response"
    assert not channel._stream_bufs


async def test_matrix_direct_markers_and_room_membership_determine_memory_audience(tmp_path):
    channel = MatrixChannel(_make_config(), MessageBus())
    channel._direct_invites_path = tmp_path / "direct-invites.json"
    peer, room_id = "@alice:matrix.org", "!chat:matrix.org"
    room = SimpleNamespace(room_id=room_id, member_count=2, join_rule="invite")
    event = SimpleNamespace(sender=peer, source={"content": {}})
    assert channel._base_metadata(room, event)["is_group"] is True

    await channel._on_sync_invite_fallback(
        SimpleNamespace(
            account_data_events=[SimpleNamespace(type="m.direct", content={peer: [room_id]})]
        )
    )
    assert channel._base_metadata(room, event)["is_group"] is False
    stranger = SimpleNamespace(sender="@other:matrix.org", source={"content": {}})
    assert channel._base_metadata(room, stranger)["is_group"] is True
    room.member_count = 3
    assert channel._base_metadata(room, event)["is_group"] is True
    room.member_count = 2
    room.join_rule = "public"
    assert channel._base_metadata(room, event)["is_group"] is True
    room.join_rule, room.history_visibility = "invite", "world_readable"
    assert channel._base_metadata(room, event)["is_group"] is True

    room.history_visibility = "joined"
    await channel._on_sync_invite_fallback(
        SimpleNamespace(account_data_events=[SimpleNamespace(type="m.direct", content={})])
    )
    assert channel._base_metadata(room, event)["is_group"] is True
    channel._join_room_safe = AsyncMock(return_value=True)
    await channel._on_room_invite(
        room,
        SimpleNamespace(
            sender=peer,
            membership="invite",
            state_key=channel.config.user_id,
            content={"is_direct": True},
        ),
    )
    assert channel._base_metadata(room, event)["is_group"] is False

    restarted = MatrixChannel(_make_config(), MessageBus())
    restarted._direct_invites_path = channel._direct_invites_path
    restarted._load_direct_invites()
    assert restarted._base_metadata(room, event)["is_group"] is False
    restarted.config.user_id = "@another:matrix.org"
    restarted._load_direct_invites()
    assert restarted._base_metadata(room, event)["is_group"] is True
