"""Focused tests for the fixed-session OpenAI-compatible API."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from hahobot.api.server import (
    API_CHAT_ID,
    API_SESSION_KEY,
    _chat_completion_response,
    _error_json,
    create_app,
    handle_chat_completions,
)

try:
    from aiohttp import FormData
    from aiohttp.test_utils import TestClient, TestServer
    from aiohttp.web_request import FileField
    from multidict import CIMultiDict, CIMultiDictProxy, MultiDict

    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False

pytest_plugins = ("pytest_asyncio",)


def _make_mock_agent(response_text: str = "mock response") -> MagicMock:
    agent = MagicMock()
    agent.process_direct = AsyncMock(return_value=response_text)
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    agent._last_usage = {}
    return agent


@pytest.fixture
def mock_agent():
    return _make_mock_agent()


@pytest.fixture
def app(mock_agent):
    return create_app(mock_agent, model_name="test-model", request_timeout=10.0)


@pytest_asyncio.fixture
async def aiohttp_client():
    clients: list[TestClient] = []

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


def test_error_json() -> None:
    resp = _error_json(400, "bad request")
    assert resp.status == 400
    body = json.loads(resp.body)
    assert body["error"]["message"] == "bad request"
    assert body["error"]["code"] == 400


def test_chat_completion_response() -> None:
    result = _chat_completion_response("hello world", "test-model")
    assert result["object"] == "chat.completion"
    assert result["model"] == "test-model"
    assert result["choices"][0]["message"]["content"] == "hello world"
    assert result["choices"][0]["finish_reason"] == "stop"
    assert result["id"].startswith("chatcmpl-")
    # Without usage, counts default to zero.
    assert result["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def test_chat_completion_response_forwards_usage() -> None:
    result = _chat_completion_response("hi", "m", {"prompt_tokens": 12, "completion_tokens": 5})
    assert result["usage"]["prompt_tokens"] == 12
    assert result["usage"]["completion_tokens"] == 5
    # total_tokens is derived when the provider does not supply it.
    assert result["usage"]["total_tokens"] == 17


def test_chat_completion_response_preserves_provider_total() -> None:
    result = _chat_completion_response(
        "hi", "m", {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 20}
    )
    assert result["usage"]["total_tokens"] == 20


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_no_auth_key_allows_unauthenticated_requests(aiohttp_client, mock_agent) -> None:
    """Default (no auth_key) keeps the API open for local use."""
    app = create_app(mock_agent, model_name="test-model", request_timeout=10.0)
    client = await aiohttp_client(app)
    resp = await client.get("/v1/models")
    assert resp.status == 200


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_auth_key_rejects_missing_and_wrong_bearer(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="test-model", request_timeout=10.0, auth_key="s3cret")
    client = await aiohttp_client(app)
    # Missing header
    resp = await client.get("/v1/models")
    assert resp.status == 401
    # Wrong key
    resp = await client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
    assert resp.status == 401
    body = await resp.json()
    assert body["error"]["code"] == 401


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_auth_key_accepts_correct_bearer_and_open_health(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="test-model", request_timeout=10.0, auth_key="s3cret")
    client = await aiohttp_client(app)
    # Health check stays open even with auth enabled.
    resp = await client.get("/health")
    assert resp.status == 200
    # Correct key passes.
    resp = await client.get("/v1/models", headers={"Authorization": "Bearer s3cret"})
    assert resp.status == 200


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_missing_messages_returns_400(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post("/v1/chat/completions", json={"model": "test"})
    assert resp.status == 400


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_no_user_message_returns_400(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "system", "content": "you are a bot"}]},
    )
    assert resp.status == 400


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_stream_true_returns_400(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}], "stream": True},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "stream" in body["error"]["message"].lower()


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["false", "true", 0, 1, [], {}])
async def test_json_stream_requires_boolean_or_null(
    aiohttp_client,
    app,
    mock_agent,
    stream,
) -> None:
    client = await aiohttp_client(app)

    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}], "stream": stream},
    )

    assert resp.status == 400
    assert (await resp.json())["error"]["message"] == "stream must be a boolean"
    mock_agent.process_direct.assert_not_called()


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_json_stream_null_is_non_streaming(aiohttp_client, app, mock_agent) -> None:
    client = await aiohttp_client(app)

    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}], "stream": None},
    )

    assert resp.status == 200
    mock_agent.process_direct.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_mismatch_returns_400() -> None:
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "model": "other-model",
            "messages": [{"role": "user", "content": "hello"}],
        }
    )
    request.app = {
        "agent_loop": _make_mock_agent(),
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_lock": asyncio.Lock(),
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 400
    body = json.loads(resp.body)
    assert "test-model" in body["error"]["message"]


@pytest.mark.asyncio
async def test_single_user_message_required() -> None:
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "previous reply"},
            ],
        }
    )
    request.app = {
        "agent_loop": _make_mock_agent(),
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_lock": asyncio.Lock(),
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 400
    body = json.loads(resp.body)
    assert "single user message" in body["error"]["message"].lower()


@pytest.mark.asyncio
async def test_single_user_message_must_have_user_role() -> None:
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "messages": [{"role": "system", "content": "you are a bot"}],
        }
    )
    request.app = {
        "agent_loop": _make_mock_agent(),
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_lock": asyncio.Lock(),
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 400
    body = json.loads(resp.body)
    assert "single user message" in body["error"]["message"].lower()


@pytest.mark.asyncio
async def test_direct_inline_file_block_request_is_extracted() -> None:
    agent = _make_mock_agent()
    encoded = base64.b64encode(b"title: demo\nvalue: 1\n").decode("ascii")
    request = MagicMock()
    request.content_type = "application/json"
    request.json = AsyncMock(
        return_value={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Inspect this file"},
                        {
                            "type": "input_file",
                            "filename": "demo.yaml",
                            "mime_type": "application/yaml",
                            "file_data": encoded,
                        },
                    ],
                }
            ]
        }
    )
    request.app = {
        "agent_loop": agent,
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_locks": {},
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 200
    content = agent.process_direct.await_args.kwargs["content"]
    assert "Inspect this file" in content
    assert "demo.yaml" in content
    assert "title: demo" in content


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_direct_multipart_request_is_extracted() -> None:
    agent = _make_mock_agent()
    request = MagicMock()
    request.content_type = "multipart/form-data"

    file_headers = CIMultiDictProxy(CIMultiDict())
    form = MultiDict()
    form.add("messages", json.dumps([{"role": "user", "content": "Review the upload"}]))
    form.add(
        "file",
        FileField(
            name="file",
            filename="report.txt",
            file=io.BytesIO(b"line one\nline two\n"),
            content_type="text/plain",
            headers=file_headers,
        ),
    )
    request.post = AsyncMock(return_value=form)
    request.app = {
        "agent_loop": agent,
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_locks": {},
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 200
    content = agent.process_direct.await_args.kwargs["content"]
    assert "Review the upload" in content
    assert "report.txt" in content
    assert "line one" in content


@pytest.mark.asyncio
async def test_direct_invalid_inline_file_block_returns_400() -> None:
    request = MagicMock()
    request.content_type = "application/json"
    request.json = AsyncMock(
        return_value={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Inspect"},
                        {
                            "type": "input_file",
                            "filename": "bad.txt",
                            "file_data": "%%%bad%%%",
                        },
                    ],
                }
            ]
        }
    )
    request.app = {
        "agent_loop": _make_mock_agent(),
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_locks": {},
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 400
    body = json.loads(resp.body)
    assert "base64" in body["error"]["message"].lower()


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_direct_invalid_multipart_messages_returns_400() -> None:
    request = MagicMock()
    request.content_type = "multipart/form-data"
    request.post = AsyncMock(return_value=MultiDict([("messages", "{bad-json")]))
    request.app = {
        "agent_loop": _make_mock_agent(),
        "model_name": "test-model",
        "request_timeout": 10.0,
        "session_locks": {},
    }

    resp = await handle_chat_completions(request)
    assert resp.status == 400
    body = json.loads(resp.body)
    assert "multipart field 'messages'" in body["error"]["message"]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_successful_request_uses_fixed_api_session(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="test-model")
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["choices"][0]["message"]["content"] == "mock response"
    assert body["model"] == "test-model"
    mock_agent.process_direct.assert_called_once_with(
        content="hello",
        session_key=API_SESSION_KEY,
        channel="api",
        chat_id=API_CHAT_ID,
    )


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_followup_requests_share_same_session_key(aiohttp_client) -> None:
    call_log: list[str] = []

    async def fake_process(content, session_key="", channel="", chat_id=""):
        call_log.append(session_key)
        return f"reply to {content}"

    agent = MagicMock()
    agent.process_direct = fake_process
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    agent._last_usage = {}

    app = create_app(agent, model_name="m")
    client = await aiohttp_client(app)

    r1 = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "first"}]},
    )
    r2 = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "second"}]},
    )

    assert r1.status == 200
    assert r2.status == 200
    assert call_log == [API_SESSION_KEY, API_SESSION_KEY]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_fixed_session_requests_are_serialized(aiohttp_client) -> None:
    order: list[str] = []

    async def slow_process(content, session_key="", channel="", chat_id=""):
        order.append(f"start:{content}")
        await asyncio.sleep(0.1)
        order.append(f"end:{content}")
        return content

    agent = MagicMock()
    agent.process_direct = slow_process
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    agent._last_usage = {}

    app = create_app(agent, model_name="m")
    client = await aiohttp_client(app)

    async def send(msg: str):
        return await client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": msg}]},
        )

    r1, r2 = await asyncio.gather(send("first"), send("second"))
    assert r1.status == 200
    assert r2.status == 200
    # Verify serialization: one process must fully finish before the other starts
    if order[0] == "start:first":
        assert order.index("end:first") < order.index("start:second")
    else:
        assert order.index("end:second") < order.index("start:first")


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_models_endpoint(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.get("/v1/models")
    assert resp.status == 200
    body = await resp.json()
    assert body["object"] == "list"
    assert body["data"][0]["id"] == "test-model"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_health_endpoint(aiohttp_client, app) -> None:
    client = await aiohttp_client(app)
    resp = await client.get("/health")
    assert resp.status == 200
    body = await resp.json()
    assert body["status"] == "ok"


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_multimodal_content_extracts_text(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="m")
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "describe this"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
                    ],
                }
            ]
        },
    )
    assert resp.status == 200
    content = mock_agent.process_direct.await_args.kwargs["content"]
    assert "describe this" in content
    assert "Attached image omitted" in content


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_inline_file_block_is_extracted_into_prompt(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="m")
    client = await aiohttp_client(app)
    encoded = base64.b64encode(b"# Notes\n- fix the bug").decode("ascii")
    resp = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Summarize the attachment"},
                        {
                            "type": "input_file",
                            "filename": "notes.md",
                            "mime_type": "text/markdown",
                            "file_data": encoded,
                        },
                    ],
                }
            ]
        },
    )
    assert resp.status == 200
    content = mock_agent.process_direct.await_args.kwargs["content"]
    assert "Summarize the attachment" in content
    assert "notes.md" in content
    assert "# Notes" in content
    assert "- fix the bug" in content


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_multipart_upload_is_extracted_into_prompt(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="m")
    client = await aiohttp_client(app)
    data = FormData()
    data.add_field(
        "messages",
        json.dumps([{"role": "user", "content": "Summarize the uploaded file"}]),
    )
    data.add_field(
        "file",
        b"alpha,beta\n1,2\n",
        filename="table.csv",
        content_type="text/csv",
    )
    resp = await client.post("/v1/chat/completions", data=data)
    assert resp.status == 200
    content = mock_agent.process_direct.await_args.kwargs["content"]
    assert "Summarize the uploaded file" in content
    assert "table.csv" in content
    assert "alpha,beta" in content


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_invalid_inline_file_block_returns_400(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="m")
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "inspect"},
                        {
                            "type": "input_file",
                            "filename": "bad.txt",
                            "file_data": "%%%not-base64%%%",
                        },
                    ],
                }
            ]
        },
    )
    assert resp.status == 400
    body = await resp.json()
    assert "base64" in body["error"]["message"].lower()


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_invalid_multipart_messages_returns_400(aiohttp_client, mock_agent) -> None:
    app = create_app(mock_agent, model_name="m")
    client = await aiohttp_client(app)
    data = FormData()
    data.add_field("messages", "{not-json")
    data.add_field(
        "file",
        b"hello",
        filename="note.txt",
        content_type="text/plain",
    )
    resp = await client.post("/v1/chat/completions", data=data)
    assert resp.status == 400
    body = await resp.json()
    assert "multipart field 'messages'" in body["error"]["message"]


@pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")
@pytest.mark.asyncio
async def test_empty_response_falls_back(aiohttp_client) -> None:
    from hahobot.utils.runtime import EMPTY_FINAL_RESPONSE_MESSAGE

    call_count = 0

    async def always_empty(content, session_key="", channel="", chat_id=""):
        nonlocal call_count
        call_count += 1
        return ""

    agent = MagicMock()
    agent.process_direct = always_empty
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    agent._last_usage = {}

    app = create_app(agent, model_name="m")
    client = await aiohttp_client(app)
    resp = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["choices"][0]["message"]["content"] == EMPTY_FINAL_RESPONSE_MESSAGE
    assert call_count == 1


@pytest.mark.parametrize(
    "session_id", ["", ".hidden", "a/b", "two words", "a" * 129, None, 123, False]
)
async def test_invalid_session_id_is_rejected_before_dispatch(
    aiohttp_client, mock_agent, session_id
):
    client = await aiohttp_client(create_app(mock_agent))
    resp = await client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "session_id": session_id,
        },
    )
    assert resp.status == 400
    mock_agent.process_direct.assert_not_called()


async def test_usage_belongs_to_request_across_overlapping_turns(
    aiohttp_client, tmp_path, monkeypatch
):
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.providers.base import GenerationSettings, LLMResponse

    provider = MagicMock()
    provider.generation = GenerationSettings()
    provider.chat_with_retry = AsyncMock(
        side_effect=[
            LLMResponse(content="A", usage={"prompt_tokens": 10, "completion_tokens": 1}),
            LLMResponse(content="B", usage={"prompt_tokens": 20, "completion_tokens": 2}),
        ]
    )
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path, model="test")
    first_committing, release_first = asyncio.Event(), asyncio.Event()

    async def commit(**kwargs):
        if kwargs["inbound_content"] == "first":
            first_committing.set()
            await release_first.wait()

    monkeypatch.setattr(loop, "_commit_memory_turn", commit)
    client = await aiohttp_client(create_app(loop))

    async def post(message, session_id):
        resp = await client.post(
            "/v1/chat/completions",
            json={
                "messages": [{"role": "user", "content": message}],
                "session_id": session_id,
            },
        )
        assert resp.status == 200
        return await resp.json()

    first = asyncio.create_task(post("first", "Team.1-queue"))
    try:
        await asyncio.wait_for(first_committing.wait(), 3)
        second = await post("second", "Team.2_queue")
    finally:
        release_first.set()
    assert (await first)["usage"]["total_tokens"] == 11
    assert second["usage"]["total_tokens"] == 22
    command = await post("/help", "Team.2_queue")
    assert command["usage"]["total_tokens"] == 0
    await loop.close_mcp()


async def test_queued_request_times_out_before_dispatch(aiohttp_client, mock_agent):
    from hahobot.api.server import SESSION_LOCKS_KEY

    app = create_app(mock_agent, request_timeout=0.02)
    client = await aiohttp_client(app)
    lock = asyncio.Lock()
    app[SESSION_LOCKS_KEY][API_SESSION_KEY] = lock
    async with lock:
        response = await client.post(
            "/v1/chat/completions", json={"messages": [{"role": "user", "content": "queued"}]}
        )
    assert response.status == 504
    mock_agent.process_direct.assert_not_called()
