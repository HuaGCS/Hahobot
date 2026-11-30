"""Tests for the standard A2A (Agent2Agent) protocol adapter."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from hahobot.a2a.models import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    STATE_CANCELED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_WORKING,
    TASK_NOT_CANCELABLE,
    TASK_NOT_FOUND,
    UNSUPPORTED_OPERATION,
    build_agent_card,
    extract_text_from_parts,
    make_message,
    make_task,
)
from hahobot.api.server import create_app

try:
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False

pytest_plugins = ("pytest_asyncio",)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_agent(response_text: str = "hello from agent") -> MagicMock:
    agent = MagicMock()
    agent.process_direct = AsyncMock(return_value=response_text)
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    return agent


def _a2a_config(**overrides):
    base = {
        "enabled": True,
        "name": "hahobot",
        "description": "test bot",
        "version": "9.9.9",
        "public_url": "",
        "timeout": 5.0,
        "max_tasks": 3,
        "streaming": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _make_streaming_agent(deltas: list[str]) -> MagicMock:
    """Agent whose process_direct fires on_stream for each delta."""
    agent = MagicMock()

    async def _proc(
        content,
        *,
        session_key,
        channel,
        chat_id,
        on_stream=None,
        on_stream_end=None,
        on_progress=None,
    ):
        for delta in deltas:
            if on_stream is not None:
                await on_stream(delta)
        if on_stream_end is not None:
            await on_stream_end(resuming=False)
        return "".join(deltas)

    agent.process_direct = _proc
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    return agent


def _parse_sse(text: str) -> list[dict]:
    """Parse SSE 'data:' frames into JSON-RPC envelopes."""
    events = []
    for block in text.strip().split("\n\n"):
        block = block.strip()
        if block.startswith("data:"):
            events.append(json.loads(block[len("data:") :].strip()))
    return events


@pytest.fixture
def mock_agent():
    return _make_mock_agent()


@pytest.fixture
def app(mock_agent):
    return create_app(
        mock_agent,
        model_name="test-model",
        request_timeout=5.0,
        host="127.0.0.1",
        port=8900,
        a2a_config=_a2a_config(),
    )


@pytest_asyncio.fixture
async def aiohttp_client():
    clients: list = []

    async def _make_client(app):
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append(client)
        return client

    try:
        yield _make_client
    finally:
        for client in clients:
            await client.close()


# ---------------------------------------------------------------------------
# Pure model helpers (no server needed)
# ---------------------------------------------------------------------------


def test_build_agent_card_shape() -> None:
    card = build_agent_card(name="hahobot", description="d", url="http://h:1/a2a", version="1.2.3")
    assert card["name"] == "hahobot"
    assert card["url"] == "http://h:1/a2a"
    assert card["version"] == "1.2.3"
    assert card["protocolVersion"] == "0.3.0"
    assert card["preferredTransport"] == "JSONRPC"
    assert card["capabilities"]["streaming"] is False
    assert card["defaultInputModes"] == ["text/plain"]
    assert card["skills"][0]["id"] == "chat"


def test_extract_text_from_parts_variants() -> None:
    assert extract_text_from_parts([{"kind": "text", "text": "a"}]) == "a"
    # legacy "type" key and multi-part join
    assert (
        extract_text_from_parts([{"type": "text", "text": "a"}, {"kind": "text", "text": "b"}])
        == "a\nb"
    )
    # non-text parts ignored
    assert extract_text_from_parts([{"kind": "file"}, {"kind": "text", "text": "x"}]) == "x"


def test_extract_text_from_parts_empty_raises() -> None:
    with pytest.raises(ValueError):
        extract_text_from_parts([{"kind": "file"}])
    with pytest.raises(ValueError):
        extract_text_from_parts([{"kind": "text", "text": "   "}])


def test_make_message_and_task() -> None:
    msg = make_message(role="user", text="hi", message_id="m1", context_id="c1", task_id="t1")
    assert msg["kind"] == "message"
    assert msg["parts"][0] == {"kind": "text", "text": "hi"}
    assert msg["contextId"] == "c1" and msg["taskId"] == "t1"

    task = make_task(task_id="t1", context_id="c1", state=STATE_COMPLETED, agent_text="ok")
    assert task["id"] == "t1"
    assert task["kind"] == "task"
    assert task["status"]["state"] == STATE_COMPLETED
    assert task["artifacts"][0]["parts"][0]["text"] == "ok"


# ---------------------------------------------------------------------------
# create_app wiring
# ---------------------------------------------------------------------------


def test_a2a_routes_absent_when_disabled(mock_agent) -> None:
    app = create_app(mock_agent, a2a_config=_a2a_config(enabled=False))
    paths = {r.resource.canonical for r in app.router.routes() if r.resource}
    assert "/a2a" not in paths
    assert "/.well-known/agent-card.json" not in paths


def test_a2a_routes_absent_when_no_config(mock_agent) -> None:
    app = create_app(mock_agent)
    paths = {r.resource.canonical for r in app.router.routes() if r.resource}
    assert "/a2a" not in paths


# ---------------------------------------------------------------------------
# Agent Card endpoint
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_agent_card_endpoint(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    for path in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
        resp = await client.get(path)
        assert resp.status == 200
        card = await resp.json()
        assert card["name"] == "hahobot"
        assert card["version"] == "9.9.9"
        # public_url empty -> derived from host/port
        assert card["url"] == "http://127.0.0.1:8900/a2a"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_agent_card_uses_public_url(aiohttp_client, mock_agent) -> None:
    app = create_app(
        mock_agent,
        a2a_config=_a2a_config(public_url="https://bot.example.com"),
    )
    client = await aiohttp_client(app)
    resp = await client.get("/.well-known/agent-card.json")
    card = await resp.json()
    assert card["url"] == "https://bot.example.com/a2a"


# ---------------------------------------------------------------------------
# message/send
# ---------------------------------------------------------------------------


def _rpc(method: str, params=None, req_id="1"):
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _message_params(text: str, context_id: str) -> dict:
    return {"message": {"parts": [{"kind": "text", "text": text}], "contextId": context_id}}


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_completed(aiohttp_client, app, mock_agent) -> None:
    client = await aiohttp_client(app)
    resp = await client.post(
        "/a2a",
        json=_rpc(
            "message/send",
            {
                "message": {
                    "role": "user",
                    "parts": [{"kind": "text", "text": "ping"}],
                    "messageId": "m-1",
                    "contextId": "ctx-1",
                }
            },
        ),
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["jsonrpc"] == "2.0" and body["id"] == "1"
    task = body["result"]
    assert task["kind"] == "task"
    assert task["contextId"] == "ctx-1"
    assert task["status"]["state"] == STATE_COMPLETED
    assert task["artifacts"][0]["parts"][0]["text"] == "hello from agent"
    # history has user echo + agent reply
    assert [m["role"] for m in task["history"]] == ["user", "agent"]
    # session_key is derived from the contextId
    mock_agent.process_direct.assert_awaited_once()
    _, kwargs = mock_agent.process_direct.call_args
    assert kwargs["session_key"] == "a2a:ctx-1"
    assert kwargs["channel"] == "a2a"
    assert kwargs["content"] == "ping"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_generates_context_id(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
    )
    task = (await resp.json())["result"]
    assert task["contextId"]  # non-empty generated id


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_empty_reply_uses_fallback(aiohttp_client, mock_agent) -> None:
    from hahobot.utils.runtime import EMPTY_FINAL_RESPONSE_MESSAGE

    mock_agent.process_direct = AsyncMock(return_value="")
    app = create_app(mock_agent, a2a_config=_a2a_config())
    client = await aiohttp_client(app)
    resp = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
    )
    task = (await resp.json())["result"]
    assert task["status"]["state"] == STATE_COMPLETED
    assert task["artifacts"][0]["parts"][0]["text"] == EMPTY_FINAL_RESPONSE_MESSAGE


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_agent_error_yields_failed_task(aiohttp_client, mock_agent) -> None:
    mock_agent.process_direct = AsyncMock(side_effect=RuntimeError("boom"))
    app = create_app(mock_agent, a2a_config=_a2a_config())
    client = await aiohttp_client(app)
    resp = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
    )
    assert resp.status == 200
    task = (await resp.json())["result"]
    assert task["status"]["state"] == STATE_FAILED


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_missing_parts_is_invalid_params(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json=_rpc("message/send", {"message": {"role": "user"}}))
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_INVALID_PARAMS


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_send_no_text_is_invalid_params(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "file"}]}}),
    )
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_INVALID_PARAMS


# ---------------------------------------------------------------------------
# tasks/get and tasks/cancel
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_tasks_get_roundtrip(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    send = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
    )
    task_id = (await send.json())["result"]["id"]

    got = await client.post("/a2a", json=_rpc("tasks/get", {"id": task_id}))
    task = (await got.json())["result"]
    assert task["id"] == task_id


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_tasks_get_not_found(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json=_rpc("tasks/get", {"id": "nope"}))
    body = await resp.json()
    assert body["error"]["code"] == TASK_NOT_FOUND


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_tasks_cancel_terminal_not_cancelable(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    send = await client.post(
        "/a2a",
        json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
    )
    task_id = (await send.json())["result"]["id"]  # state == completed (terminal)

    resp = await client.post("/a2a", json=_rpc("tasks/cancel", {"id": task_id}))
    body = await resp.json()
    assert body["error"]["code"] == TASK_NOT_CANCELABLE


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
async def test_history_length_zero_is_empty_and_bool_is_invalid(aiohttp_client, app):
    client = await aiohttp_client(app)
    send = await client.post("/a2a", json=_rpc("message/send", _message_params("hi", "context")))
    task_id = (await send.json())["result"]["id"]
    for length in (0, True, False, None):
        response = await client.post(
            "/a2a", json=_rpc("tasks/get", {"id": task_id, "historyLength": length})
        )
        body = await response.json()
        if type(length) is bool:
            assert body["error"]["code"] == JSONRPC_INVALID_PARAMS
        elif length is None:
            assert len(body["result"]["history"]) == 2
        else:
            assert body["result"]["history"] == []
    response = await client.post("/a2a", json=_rpc("tasks/get", {"id": task_id}))
    assert len((await response.json())["result"]["history"]) == 2


@pytest.mark.parametrize("configuration", [None, {"blocking": None}])
async def test_null_optional_fields_use_message_defaults(aiohttp_client, app, configuration):
    client = await aiohttp_client(app)
    params = {
        "message": {"contextId": None, "parts": [{"kind": "text", "text": "hi"}]},
        "configuration": configuration,
    }
    response = await client.post("/a2a", json=_rpc("message/send", params))
    result = (await response.json())["result"]
    assert result["status"]["state"] == STATE_COMPLETED
    assert result["contextId"]


async def test_null_params_and_absent_params_have_the_same_method_validation(aiohttp_client, app):
    client = await aiohttp_client(app)
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tasks/get"}
    absent = await (await client.post("/a2a", json=rpc)).json()
    explicit = await (await client.post("/a2a", json={**rpc, "params": None})).json()
    assert absent["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert explicit == absent


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
async def test_nonblocking_tasks_serialize_per_context_and_remain_cancelable_at_capacity(
    aiohttp_client, mock_agent
):
    calls = []
    started = {name: asyncio.Event() for name in ("first", "other", "next")}
    release_first = asyncio.Event()

    async def run(*, content, **kwargs):
        calls.append(content)
        if content in started:
            started[content].set()
        if content == "first":
            await release_first.wait()
        if content == "other":
            await asyncio.Event().wait()
        return content

    mock_agent.process_direct = run
    client = await aiohttp_client(create_app(mock_agent, a2a_config=_a2a_config(timeout=30)))

    async def submit(content, context, expected_status=200):
        params = {**_message_params(content, context), "configuration": {"blocking": False}}
        response = await client.post("/a2a", json=_rpc("message/send", params))
        assert response.status == expected_status
        return await response.json()

    async def task_rpc(method, task_id):
        response = await client.post("/a2a", json=_rpc(method, {"id": task_id}))
        return (await response.json())["result"]

    first = (await submit("first", "shared"))["result"]
    assert first["status"]["state"] == STATE_WORKING
    await asyncio.wait_for(started["first"].wait(), 3)
    queued = (await submit("queued", "shared"))["result"]
    other = (await submit("other", "independent"))["result"]
    await asyncio.wait_for(started["other"].wait(), 3)
    assert calls == ["first", "other"]
    await submit("over capacity", "more", expected_status=503)
    for task in (first, queued, other):
        assert (await task_rpc("tasks/get", task["id"]))["status"]["state"] == STATE_WORKING

    canceled = await task_rpc("tasks/cancel", queued["id"])
    assert canceled["status"]["state"] == STATE_CANCELED
    next_task = (await submit("next", "shared"))["result"]
    assert calls == ["first", "other"]
    release_first.set()
    await asyncio.wait_for(started["next"].wait(), 3)
    assert (await task_rpc("tasks/get", next_task["id"]))["status"]["state"] == STATE_COMPLETED
    assert calls == ["first", "other", "next"]
    assert (await task_rpc("tasks/cancel", other["id"]))["status"]["state"] == STATE_CANCELED


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
async def test_stream_initial_task_is_queryable_and_cancel_stops_generation(
    aiohttp_client, mock_agent
):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def generate(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise

    mock_agent.process_direct = generate
    client = await aiohttp_client(create_app(mock_agent, a2a_config=_a2a_config(timeout=30)))
    stream = await client.post("/a2a", json=_rpc("message/stream", _message_params("hi", "ctx")))
    frame = (await stream.content.readuntil(b"\n\n")).decode()
    initial = _parse_sse(frame)[0]["result"]
    assert initial["kind"] == "task"
    task_id = initial["id"]
    await asyncio.wait_for(started.wait(), 3)
    get = await client.post("/a2a", json=_rpc("tasks/get", {"id": task_id}))
    assert (await get.json())["result"]["status"]["state"] == STATE_WORKING
    cancel = await client.post("/a2a", json=_rpc("tasks/cancel", {"id": task_id}))
    assert (await cancel.json())["result"]["status"]["state"] == STATE_CANCELED
    await asyncio.wait_for(stopped.wait(), 3)
    final = _parse_sse(await stream.text())[-1]["result"]
    assert final["final"] is True
    assert final["status"]["state"] == STATE_CANCELED


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
async def test_stream_write_failure_cancels_and_joins_generation(
    aiohttp_client, mock_agent, monkeypatch
):
    from hahobot.a2a import server

    send_delta, stopped = asyncio.Event(), asyncio.Event()
    write = server._sse_write

    async def closed_on_delta(resp, req_id, event):
        if event["kind"] == "artifact-update":
            raise ConnectionResetError("test connection closed on write")
        await write(resp, req_id, event)

    async def generate(*, on_stream, **kwargs):
        try:
            await send_delta.wait()
            await on_stream("partial")
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr(server, "_sse_write", closed_on_delta)
    mock_agent.process_direct = generate
    client = await aiohttp_client(create_app(mock_agent, a2a_config=_a2a_config(timeout=30)))
    stream = await client.post("/a2a", json=_rpc("message/stream", _message_params("hi", "ctx")))
    frame = (await stream.content.readuntil(b"\n\n")).decode()
    task_id = _parse_sse(frame)[0]["result"]["id"]
    send_delta.set()
    await asyncio.wait_for(stopped.wait(), 3)
    get = await client.post("/a2a", json=_rpc("tasks/get", {"id": task_id}))
    assert (await get.json())["result"]["status"]["state"] == STATE_CANCELED
    stream.close()


# ---------------------------------------------------------------------------
# JSON-RPC envelope errors
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_parse_error(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", data="not json", headers={"Content-Type": "application/json"})
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_PARSE_ERROR


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_invalid_request_envelope(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json={"method": "message/send"})  # no jsonrpc
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_INVALID_REQUEST


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_method_not_found(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json=_rpc("foo/bar"))
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_METHOD_NOT_FOUND


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_stream_unsupported_when_disabled(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, a2a_config=_a2a_config(streaming=False))
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json=_rpc("message/stream", {"message": {}}))
    body = await resp.json()
    assert body["error"]["code"] == UNSUPPORTED_OPERATION


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_agent_card_advertises_streaming(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.get("/.well-known/agent-card.json")
    card = await resp.json()
    assert card["capabilities"]["streaming"] is True


# ---------------------------------------------------------------------------
# message/stream — SSE
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_stream_emits_sse_events(aiohttp_client) -> None:
    agent = _make_streaming_agent(["Hello", " world"])
    app = create_app(agent, a2a_config=_a2a_config())
    client = await aiohttp_client(app)

    resp = await client.post(
        "/a2a",
        json=_rpc(
            "message/stream",
            {"message": {"parts": [{"kind": "text", "text": "hi"}], "contextId": "c-s"}},
        ),
    )
    assert resp.status == 200
    assert resp.headers["Content-Type"].startswith("text/event-stream")

    events = [e["result"] for e in _parse_sse(await resp.text())]
    kinds = [e["kind"] for e in events]
    # initial task, two artifact-update deltas, final status-update
    assert kinds[0] == "task"
    assert events[0]["status"]["state"] == "working"
    assert kinds.count("artifact-update") == 3
    assert kinds[-1] == "status-update"
    assert events[-1]["final"] is True
    assert events[-1]["status"]["state"] == STATE_COMPLETED

    # first artifact chunk append=False, second append=True
    artifacts = [e for e in events if e["kind"] == "artifact-update"]
    assert artifacts[0]["append"] is False
    assert artifacts[1]["append"] is True
    assert [event["lastChunk"] for event in artifacts] == [False, False, True]
    # reconstructed text
    text = "".join(a["artifact"]["parts"][0]["text"] for a in artifacts)
    assert text == "Hello world"

    # task is retrievable afterwards
    task_id = events[0]["id"]
    got = await client.post("/a2a", json=_rpc("tasks/get", {"id": task_id}))
    stored = (await got.json())["result"]
    assert stored["status"]["state"] == STATE_COMPLETED
    assert stored["artifacts"][0]["parts"][0]["text"] == "Hello world"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
async def test_conflicting_final_response_replaces_partial_artifact(aiohttp_client, mock_agent):
    final_text = "Unable to finish because the provider disconnected."

    async def generate(*, on_stream, **kwargs):
        await on_stream("Initial partial response")
        return final_text

    mock_agent.process_direct = generate
    client = await aiohttp_client(create_app(mock_agent, a2a_config=_a2a_config()))
    stream = await client.post("/a2a", json=_rpc("message/stream", _message_params("hi", "ctx")))
    events = [frame["result"] for frame in _parse_sse(await stream.text())]
    first, final = [event for event in events if event["kind"] == "artifact-update"]
    assert first["artifact"]["parts"][0]["text"] == "Initial partial response"
    assert final["artifact"]["artifactId"] == first["artifact"]["artifactId"]
    assert final["append"] is False
    assert final["lastChunk"] is True
    assert final["artifact"]["parts"][0]["text"] == final_text

    response = await client.post("/a2a", json=_rpc("tasks/get", {"id": events[0]["id"]}))
    task = (await response.json())["result"]
    assert task["artifacts"][0]["parts"][0]["text"] == final_text
    assert task["history"][-1]["parts"][0]["text"] == final_text


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_stream_no_chunks_sends_full_text(aiohttp_client) -> None:
    # Agent that returns text without ever calling on_stream.
    agent = _make_streaming_agent([])
    agent.process_direct = AsyncMock(return_value="whole answer")
    app = create_app(agent, a2a_config=_a2a_config())
    client = await aiohttp_client(app)

    resp = await client.post(
        "/a2a",
        json=_rpc("message/stream", {"message": {"parts": [{"kind": "text", "text": "hi"}]}}),
    )
    events = [e["result"] for e in _parse_sse(await resp.text())]
    artifacts = [e for e in events if e["kind"] == "artifact-update"]
    assert len(artifacts) == 1
    assert artifacts[0]["lastChunk"] is True
    assert artifacts[0]["artifact"]["parts"][0]["text"] == "whole answer"
    assert events[-1]["status"]["state"] == STATE_COMPLETED


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_stream_validation_error_is_plain_jsonrpc(aiohttp_client, app) -> None:
    # No parts → validation fails BEFORE the SSE stream starts → plain JSON-RPC error.
    client = await aiohttp_client(app)
    resp = await client.post("/a2a", json=_rpc("message/stream", {"message": {"role": "user"}}))
    assert resp.headers["Content-Type"].startswith("application/json")
    body = await resp.json()
    assert body["error"]["code"] == JSONRPC_INVALID_PARAMS


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_message_stream_agent_error_emits_failed_status(aiohttp_client) -> None:
    agent = MagicMock()
    agent.process_direct = AsyncMock(side_effect=RuntimeError("boom"))
    agent._connect_mcp = AsyncMock()
    app = create_app(agent, a2a_config=_a2a_config())
    client = await aiohttp_client(app)

    resp = await client.post(
        "/a2a",
        json=_rpc("message/stream", {"message": {"parts": [{"kind": "text", "text": "hi"}]}}),
    )
    events = [e["result"] for e in _parse_sse(await resp.text())]
    assert events[-1]["kind"] == "status-update"
    assert events[-1]["final"] is True
    assert events[-1]["status"]["state"] == STATE_FAILED


# ---------------------------------------------------------------------------
# Bounded task store eviction
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_task_store_eviction(aiohttp_client, app) -> None:
    from hahobot.a2a.server import A2A_TASKS_KEY

    client = await aiohttp_client(app)
    # max_tasks == 3; send 5 messages.
    for _ in range(5):
        await client.post(
            "/a2a",
            json=_rpc("message/send", {"message": {"parts": [{"kind": "text", "text": "x"}]}}),
        )
    assert len(app[A2A_TASKS_KEY]) == 3


def test_jsonrpc_error_helper_is_http_200() -> None:
    from hahobot.a2a.server import _jsonrpc_error

    resp = _jsonrpc_error("1", TASK_NOT_FOUND, "x")
    assert resp.status == 200
    assert json.loads(resp.body)["error"]["code"] == TASK_NOT_FOUND
