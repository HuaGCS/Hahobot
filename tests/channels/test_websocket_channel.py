"""Tests for the WebSocket server channel."""

from __future__ import annotations

import asyncio
import functools
import json
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import websockets
from websockets.exceptions import ConnectionClosed
from websockets.frames import Close

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import NonRetriableSendError
from hahobot.channels.websocket import (
    WebSocketChannel,
    WebSocketConfig,
    _issue_route_secret_matches,
    _normalize_config_path,
    _normalize_http_path,
    _parse_inbound_payload,
    _parse_query,
    _parse_request_path,
)


def _can_bind_loopback() -> bool:
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            sock.close()


_LOOPBACK_REQUIRED = pytest.mark.skipif(
    not _can_bind_loopback(),
    reason="loopback sockets are not permitted in this sandbox",
)


def _ch(bus: Any, *, port: int, **kw: Any) -> WebSocketChannel:
    cfg: dict[str, Any] = {
        "enabled": True,
        "allowFrom": ["*"],
        "host": "127.0.0.1",
        "port": port,
        "path": "/ws",
        "websocketRequiresToken": False,
    }
    cfg.update(kw)
    return WebSocketChannel(cfg, bus)


@pytest.fixture()
def bus() -> MagicMock:
    b = MagicMock()
    b.publish_inbound = AsyncMock()
    return b


async def _http_get(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return await asyncio.to_thread(
        functools.partial(httpx.get, url, headers=headers or {}, timeout=5.0)
    )


def test_normalize_http_path_strips_trailing_slash_except_root() -> None:
    assert _normalize_http_path("/chat/") == "/chat"
    assert _normalize_http_path("/chat?x=1") == "/chat"
    assert _normalize_http_path("/") == "/"


def test_parse_request_path_matches_normalize_and_query() -> None:
    path, query = _parse_request_path("/ws/?token=secret&client_id=u1")
    assert path == _normalize_http_path("/ws/?token=secret&client_id=u1")
    assert query == _parse_query("/ws/?token=secret&client_id=u1")


def test_normalize_config_path_matches_request() -> None:
    assert _normalize_config_path("/ws/") == "/ws"
    assert _normalize_config_path("/") == "/"


def test_parse_query_extracts_token_and_client_id() -> None:
    query = _parse_query("/?token=secret&client_id=u1")
    assert query.get("token") == ["secret"]
    assert query.get("client_id") == ["u1"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain", "plain"),
        ('{"content": "hi"}', "hi"),
        ('{"text": "there"}', "there"),
        ('{"message": "x"}', "x"),
        ("  ", None),
        ("{}", None),
    ],
)
def test_parse_inbound_payload(raw: str, expected: str | None) -> None:
    assert _parse_inbound_payload(raw) == expected


def test_parse_inbound_invalid_json_falls_back_to_raw_string() -> None:
    assert _parse_inbound_payload("{not json") == "{not json"


def test_web_socket_config_path_must_start_with_slash() -> None:
    with pytest.raises(ValueError, match='path must start with "/"'):
        WebSocketConfig(path="bad")


def test_default_config_includes_safe_bind_and_streaming() -> None:
    defaults = WebSocketChannel.default_config()
    assert defaults["enabled"] is False
    assert defaults["host"] == "127.0.0.1"
    assert defaults["streaming"] is True
    assert defaults["allowFrom"] == ["*"]
    assert defaults.get("tokenIssuePath", "") == ""


def test_token_issue_path_must_differ_from_websocket_path() -> None:
    with pytest.raises(ValueError, match="token_issue_path must differ"):
        WebSocketConfig(path="/ws", token_issue_path="/ws")


def test_issue_route_secret_matches_bearer_and_header() -> None:
    from websockets.datastructures import Headers

    secret = "my-secret"
    bearer_headers = Headers([("Authorization", "Bearer my-secret")])
    assert _issue_route_secret_matches(bearer_headers, secret) is True
    x_headers = Headers([("X-Hahobot-Auth", "my-secret")])
    assert _issue_route_secret_matches(x_headers, secret) is True
    wrong = Headers([("Authorization", "Bearer other")])
    assert _issue_route_secret_matches(wrong, secret) is False


@pytest.mark.asyncio
async def test_send_delivers_json_message_with_media_and_reply() -> None:
    channel = WebSocketChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    mock_ws = AsyncMock()
    channel._connections["chat-1"] = mock_ws

    msg = OutboundMessage(
        channel="websocket",
        chat_id="chat-1",
        content="hello",
        reply_to="m1",
        media=["/tmp/a.png"],
    )
    await channel.send(msg)

    mock_ws.send.assert_awaited_once()
    payload = json.loads(mock_ws.send.call_args[0][0])
    assert payload["event"] == "message"
    assert payload["text"] == "hello"
    assert payload["reply_to"] == "m1"
    assert payload["media"] == ["/tmp/a.png"]


@pytest.mark.asyncio
async def test_send_delta_emits_delta_and_stream_end() -> None:
    channel = WebSocketChannel(
        {"enabled": True, "allowFrom": ["*"], "streaming": True}, MagicMock()
    )
    mock_ws = AsyncMock()
    channel._connections["chat-1"] = mock_ws

    await channel.send_delta("chat-1", "part", {"_stream_delta": True, "_stream_id": "sid"})
    await channel.send_delta("chat-1", "", {"_stream_end": True, "_stream_id": "sid"})

    assert mock_ws.send.await_count == 2
    first = json.loads(mock_ws.send.call_args_list[0][0][0])
    second = json.loads(mock_ws.send.call_args_list[1][0][0])
    assert first["event"] == "delta"
    assert first["text"] == "part"
    assert first["stream_id"] == "sid"
    assert second["event"] == "stream_end"
    assert second["stream_id"] == "sid"


@pytest.mark.asyncio
async def test_send_removes_connection_on_connection_closed() -> None:
    channel = WebSocketChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    mock_ws = AsyncMock()
    mock_ws.send.side_effect = ConnectionClosed(Close(1006, ""), Close(1006, ""), True)
    channel._connections["chat-1"] = mock_ws

    with pytest.raises(NonRetriableSendError, match="connection gone"):
        await channel.send(OutboundMessage(channel="websocket", chat_id="chat-1", content="hello"))

    assert "chat-1" not in channel._connections


@pytest.mark.asyncio
async def test_send_raises_when_target_connection_is_missing() -> None:
    channel = WebSocketChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())

    with pytest.raises(NonRetriableSendError, match="no active connection"):
        await channel.send(OutboundMessage(channel="websocket", chat_id="missing", content="hello"))


@pytest.mark.asyncio
async def test_send_delta_raises_when_target_connection_is_missing() -> None:
    channel = WebSocketChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())

    with pytest.raises(NonRetriableSendError, match="no active connection"):
        await channel.send_delta("missing", "part", {"_stream_delta": True})


@pytest.mark.asyncio
async def test_send_delta_removes_connection_and_raises_on_connection_closed() -> None:
    channel = WebSocketChannel({"enabled": True, "allowFrom": ["*"]}, MagicMock())
    mock_ws = AsyncMock()
    mock_ws.send.side_effect = ConnectionClosed(Close(1006, ""), Close(1006, ""), True)
    channel._connections["chat-1"] = mock_ws

    with pytest.raises(NonRetriableSendError, match="connection gone"):
        await channel.send_delta("chat-1", "part", {"_stream_delta": True})

    assert "chat-1" not in channel._connections


@pytest.mark.asyncio
async def test_registry_discovers_websocket_channel() -> None:
    from hahobot.channels.registry import load_channel_class

    cls = load_channel_class("websocket")
    assert cls.name == "websocket"


@_LOOPBACK_REQUIRED
@pytest.mark.asyncio
async def test_end_to_end_client_receives_ready_and_agent_sees_inbound(bus: MagicMock) -> None:
    port = 29876
    channel = _ch(bus, port=port)

    server_task = asyncio.create_task(channel.start())
    await asyncio.sleep(0.3)

    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws?client_id=tester") as client:
            ready = json.loads(await client.recv())
            assert ready["event"] == "ready"
            assert ready["client_id"] == "tester"
            chat_id = ready["chat_id"]

            await client.send(json.dumps({"content": "ping from client"}))
            await asyncio.sleep(0.08)

            bus.publish_inbound.assert_awaited()
            inbound = bus.publish_inbound.call_args[0][0]
            assert inbound.channel == "websocket"
            assert inbound.sender_id == "tester"
            assert inbound.chat_id == chat_id
            assert inbound.content == "ping from client"
    finally:
        await channel.stop()
        await asyncio.wait_for(server_task, timeout=5.0)


@_LOOPBACK_REQUIRED
async def test_saturated_websocket_reads_stop_from_the_same_connection() -> None:
    admitted = asyncio.Event()

    class ObservedBus(MessageBus):
        async def publish_inbound(self, msg):
            await super().publish_inbound(msg)
            if msg.is_stop:
                admitted.set()

    bus = ObservedBus(inbound_maxsize=1)
    channel = _ch(bus, port=18789)
    async with (
        websockets.serve(channel._connection_loop, "127.0.0.1", 0) as server,
        asyncio.timeout(3),
        websockets.connect(
            f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws?client_id=tester"
        ) as client,
    ):
        ready = json.loads(await client.recv())
        for content in ("first", "overflow", "/stop"):
            await client.send(json.dumps({"content": content}))
        # Read the refusal first: the ordinary slot stays occupied while this
        # connection's single reader processes all three frames.
        notice = await bus.consume_outbound()
        assert notice.chat_id == ready["chat_id"]
        await channel.send(notice)
        frame = json.loads(await client.recv())
        assert frame["event"] == "message" and "/stop" in frame["text"]
        await admitted.wait()
        assert (await bus.consume_inbound()).content == "first"
        assert (await bus.consume_inbound()).is_stop


@_LOOPBACK_REQUIRED
@pytest.mark.asyncio
async def test_wrong_path_returns_404(bus: MagicMock) -> None:
    port = 29878
    channel = _ch(bus, port=port)

    server_task = asyncio.create_task(channel.start())
    await asyncio.sleep(0.3)

    try:
        with pytest.raises(websockets.exceptions.InvalidStatus) as excinfo:
            async with websockets.connect(f"ws://127.0.0.1:{port}/other"):
                pass
        assert excinfo.value.response.status_code == 404
    finally:
        await channel.stop()
        await asyncio.wait_for(server_task, timeout=5.0)


@_LOOPBACK_REQUIRED
@pytest.mark.asyncio
async def test_http_route_issues_token_then_websocket_requires_it(bus: MagicMock) -> None:
    port = 29879
    channel = _ch(
        bus,
        port=port,
        tokenIssuePath="/auth/token",
        tokenIssueSecret="route-secret",
        websocketRequiresToken=True,
    )

    server_task = asyncio.create_task(channel.start())
    await asyncio.sleep(0.3)

    try:
        deny = await _http_get(f"http://127.0.0.1:{port}/auth/token")
        assert deny.status_code == 401

        issue = await _http_get(
            f"http://127.0.0.1:{port}/auth/token",
            headers={"Authorization": "Bearer route-secret"},
        )
        assert issue.status_code == 200
        token = issue.json()["token"]
        assert token.startswith("hbwt_")

        with pytest.raises(websockets.exceptions.InvalidStatus) as missing_token:
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws?client_id=x"):
                pass
        assert missing_token.value.response.status_code == 401

        uri = f"ws://127.0.0.1:{port}/ws?token={token}&client_id=caller"
        async with websockets.connect(uri) as client:
            ready = json.loads(await client.recv())
            assert ready["event"] == "ready"
            assert ready["client_id"] == "caller"

        with pytest.raises(websockets.exceptions.InvalidStatus) as reuse:
            async with websockets.connect(uri):
                pass
        assert reuse.value.response.status_code == 401
    finally:
        await channel.stop()
        await asyncio.wait_for(server_task, timeout=5.0)


@_LOOPBACK_REQUIRED
@pytest.mark.asyncio
async def test_end_to_end_server_pushes_streaming_deltas_to_client(bus: MagicMock) -> None:
    port = 29880
    channel = _ch(bus, port=port, streaming=True)

    server_task = asyncio.create_task(channel.start())
    await asyncio.sleep(0.3)

    try:
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/ws?client_id=stream-tester"
        ) as client:
            ready = json.loads(await client.recv())
            chat_id = ready["chat_id"]

            await channel.send_delta(chat_id, "Hello ", {"_stream_delta": True, "_stream_id": "s1"})
            await channel.send_delta(chat_id, "world", {"_stream_delta": True, "_stream_id": "s1"})
            await channel.send_delta(chat_id, "", {"_stream_end": True, "_stream_id": "s1"})

            delta1 = json.loads(await client.recv())
            delta2 = json.loads(await client.recv())
            end = json.loads(await client.recv())

            assert delta1 == {"event": "delta", "text": "Hello ", "stream_id": "s1"}
            assert delta2 == {"event": "delta", "text": "world", "stream_id": "s1"}
            assert end == {"event": "stream_end", "stream_id": "s1"}
    finally:
        await channel.stop()
        await asyncio.wait_for(server_task, timeout=5.0)


@_LOOPBACK_REQUIRED
@pytest.mark.asyncio
async def test_allow_from_rejects_unauthorized_client_id(bus: MagicMock) -> None:
    port = 29882
    channel = _ch(bus, port=port, allowFrom=["alice", "bob"])

    server_task = asyncio.create_task(channel.start())
    await asyncio.sleep(0.3)

    try:
        with pytest.raises(websockets.exceptions.InvalidStatus) as exc_info:
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws?client_id=eve"):
                pass
        assert exc_info.value.response.status_code == 403
    finally:
        await channel.stop()
        await asyncio.wait_for(server_task, timeout=5.0)
