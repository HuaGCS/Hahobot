"""Standard A2A (Agent2Agent) JSON-RPC server adapter for aiohttp.

This module registers routes on an existing ``aiohttp.web.Application`` so that
the hahobot runtime speaks the A2A protocol (v0.3.0):

* ``GET /.well-known/agent-card.json`` — Agent Card discovery endpoint.
* ``GET /.well-known/agent.json`` — Legacy alias.
* ``POST /a2a`` — JSON-RPC endpoint for A2A methods.

Supported A2A methods:

* ``message/send`` — Send a message and get a completed (non-streaming) task.
* ``tasks/get`` — Retrieve a stored task by id.
* ``tasks/cancel`` — Cancel a non-terminal task.

* ``message/stream`` — Stream a message response via SSE.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any
from weakref import WeakValueDictionary

from aiohttp import web
from loguru import logger

from hahobot.a2a.models import (
    JSONRPC_INTERNAL_ERROR,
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
    make_artifact_update_event,
    make_initial_task,
    make_message,
    make_status_update_event,
    make_task,
)
from hahobot.utils.runtime import EMPTY_FINAL_RESPONSE_MESSAGE

# ---------------------------------------------------------------------------
# App keys
# ---------------------------------------------------------------------------

A2A_AGENT_LOOP_KEY = web.AppKey("a2a_agent_loop", Any)
A2A_CARD_KEY = web.AppKey("a2a_card", dict[str, Any])
A2A_TASKS_KEY = web.AppKey("a2a_tasks", dict[str, dict[str, Any]])
A2A_WORKERS_KEY = web.AppKey("a2a_workers", dict[str, asyncio.Task])
A2A_LOCKS_KEY = web.AppKey("a2a_context_locks", WeakValueDictionary)
A2A_TIMEOUT_KEY = web.AppKey("a2a_timeout", float)
A2A_MAX_TASKS_KEY = web.AppKey("a2a_max_tasks", int)
A2A_STREAMING_KEY = web.AppKey("a2a_streaming", bool)

# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------


def _response_text(value: Any) -> str:
    """Normalize ``process_direct`` output to plain assistant text.

    Mirrors the same logic used in ``hahobot/api/server.py``.
    """
    if value is None:
        return ""
    if hasattr(value, "content"):
        return str(value.content or "")
    return str(value)


def _jsonrpc_error(req_id: Any, code: int, message: str, http_status: int = 200) -> web.Response:
    """A2A-compatible JSON-RPC error response (defaults to HTTP 200)."""
    return web.json_response(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        status=http_status,
    )


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> web.Response:
    return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


async def _sse_write(resp: web.StreamResponse, req_id: Any, event: dict[str, Any]) -> None:
    """Write a single SSE data frame."""
    payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "result": event})
    await resp.write(b"data: " + payload.encode("utf-8") + b"\n\n")


# ---------------------------------------------------------------------------
# Bounded task store helpers
# ---------------------------------------------------------------------------


def _reserve_task(app: web.Application, task: dict[str, Any]) -> bool:
    """Evict completed tasks only. Every accepted live task remains cancelable."""
    store = app[A2A_TASKS_KEY]
    if len(store) >= app[A2A_MAX_TASKS_KEY]:
        oldest = next((key for key in store if key not in app[A2A_WORKERS_KEY]), None)
        if oldest is None:
            return False
        del store[oldest]
    store[task["id"]] = task
    return True


def _mark_canceled(task: dict[str, Any]) -> None:
    task["status"] = {"state": STATE_CANCELED, "timestamp": datetime.now(UTC).isoformat()}


class _TaskStream:
    """The writer acknowledges each delta before the agent can produce the next."""

    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.queue: asyncio.Queue[tuple[str, asyncio.Future[None]] | None] = asyncio.Queue()
        self.artifact_id = uuid.uuid4().hex
        self.delivered: list[str] = []

    async def on_stream(self, delta: str) -> None:
        ack = asyncio.get_running_loop().create_future()
        self.queue.put_nowait((delta, ack))
        await ack


async def _execute_task(
    app: web.Application,
    task: dict[str, Any],
    text: str,
    stream: _TaskStream | None,
) -> None:
    task_id, context_id = task["id"], task["contextId"]
    lock = app[A2A_LOCKS_KEY].setdefault(context_id, asyncio.Lock())
    callbacks = {"on_stream": stream.on_stream} if stream else {}
    try:
        async with asyncio.timeout(app[A2A_TIMEOUT_KEY]):
            if stream:
                await stream.ready.wait()
            async with lock:
                response = await app[A2A_AGENT_LOOP_KEY].process_direct(
                    content=text,
                    session_key=f"a2a:{context_id}",
                    channel="a2a",
                    chat_id=context_id,
                    **callbacks,
                )
        agent_text = _response_text(response)
        if not agent_text.strip():
            streamed = "".join(stream.delivered) if stream else ""
            agent_text = streamed or EMPTY_FINAL_RESPONSE_MESSAGE
        state = STATE_COMPLETED
    except asyncio.CancelledError:
        _mark_canceled(task)
        raise
    except TimeoutError:
        agent_text, state = "Request timed out.", STATE_FAILED
    except Exception:
        logger.exception("A2A request failed for context_id={}", context_id)
        agent_text, state = "Internal error processing request.", STATE_FAILED

    if task["status"]["state"] == STATE_CANCELED:
        return
    agent_msg = make_message(
        role="agent",
        text=agent_text,
        message_id=uuid.uuid4().hex,
        context_id=context_id,
        task_id=task_id,
    )
    task.update(
        make_task(
            task_id=task_id,
            context_id=context_id,
            state=state,
            agent_text=agent_text,
            history=[*task["history"], agent_msg],
            artifact_id=stream.artifact_id if stream else None,
        )
    )


async def _stop_workers(app: web.Application) -> None:
    workers = list(app[A2A_WORKERS_KEY].values())
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


async def handle_agent_card(request: web.Request) -> web.Response:
    """GET /.well-known/agent-card.json — return the Agent Card."""
    return web.json_response(request.app[A2A_CARD_KEY])


async def handle_a2a_rpc(request: web.Request) -> web.Response:
    """POST /a2a — JSON-RPC dispatch."""
    # --- Parse body ---
    try:
        body = await request.json()
    except Exception:
        return _jsonrpc_error(None, JSONRPC_PARSE_ERROR, "Parse error")

    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Invalid request")
    method = body.get("method")
    if not isinstance(method, str) or not method.strip():
        return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Missing or invalid method")

    req_id = body.get("id")
    params = body.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid params")

    # --- Dispatch ---
    if method == "message/send":
        return await _handle_message(request, req_id, params, streaming=False)
    if method == "message/stream":
        if not request.app.get(A2A_STREAMING_KEY, False):
            return _jsonrpc_error(req_id, UNSUPPORTED_OPERATION, "Streaming is not supported")
        return await _handle_message(request, req_id, params, streaming=True)
    if method == "tasks/get":
        return await _handle_tasks_get(request, req_id, params)
    if method == "tasks/cancel":
        return await _handle_tasks_cancel(request, req_id, params)

    return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")


async def _handle_message(
    request: web.Request,
    req_id: Any,
    params: dict[str, Any],
    *,
    streaming: bool,
) -> web.StreamResponse:
    message = params.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("parts"), list):
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Missing or invalid 'message.parts'")
    try:
        text = extract_text_from_parts(message["parts"])
    except ValueError as exc:
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))

    context_id = message.get("contextId")
    if context_id is None:
        context_id = uuid.uuid4().hex
    if not isinstance(context_id, str) or not context_id.strip():
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid contextId")
    config = params.get("configuration")
    if config is not None and not isinstance(config, dict):
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid configuration")
    blocking = (config or {}).get("blocking")
    if blocking is not None and not isinstance(blocking, bool):
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid configuration.blocking")

    task_id = uuid.uuid4().hex
    user_echo = make_message(
        role="user",
        text=text,
        message_id=message.get("messageId") or uuid.uuid4().hex,
        context_id=context_id,
        task_id=task_id,
    )
    task = make_initial_task(
        task_id=task_id, context_id=context_id, state=STATE_WORKING, history=[user_echo]
    )
    app = request.app
    if not _reserve_task(app, task):
        return _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, "All task slots are busy", 503)

    stream = _TaskStream() if streaming else None
    workers = app[A2A_WORKERS_KEY]
    worker = asyncio.create_task(_execute_task(app, task, text, stream))
    workers[task_id] = worker

    def finished(done: asyncio.Task) -> None:
        if done.cancelled():
            _mark_canceled(task)
        workers.pop(task_id, None)
        if stream:
            stream.queue.put_nowait(None)

    worker.add_done_callback(finished)
    if stream:
        return await _stream_task(request, req_id, task, worker, stream)
    if blocking is not False:
        await asyncio.gather(worker, return_exceptions=True)
    return _jsonrpc_result(req_id, task)


async def _handle_tasks_get(
    request: web.Request, req_id: Any, params: dict[str, Any]
) -> web.Response:
    """Handle ``tasks/get`` — look up a stored task by id."""
    task_id = params.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Missing or invalid 'id'")

    store = request.app[A2A_TASKS_KEY]
    task = store.get(task_id)
    if task is None:
        return _jsonrpc_error(req_id, TASK_NOT_FOUND, f"Task not found: {task_id}")

    # Optional historyLength — slice history without mutating the stored task.
    length = params.get("historyLength")
    if length is not None:
        if type(length) is not int or length < 0:
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "historyLength must be a non-negative integer"
            )
        history = task.get("history", [])
        return _jsonrpc_result(req_id, {**task, "history": history[-length:] if length else []})

    return _jsonrpc_result(req_id, task)


async def _handle_tasks_cancel(
    request: web.Request, req_id: Any, params: dict[str, Any]
) -> web.Response:
    """Handle ``tasks/cancel`` — mark a non-terminal task as canceled."""
    task_id = params.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Missing or invalid 'id'")

    store = request.app[A2A_TASKS_KEY]
    task = store.get(task_id)
    if task is None:
        return _jsonrpc_error(req_id, TASK_NOT_FOUND, f"Task not found: {task_id}")

    current_state = task.get("status", {}).get("state", "")
    if current_state in (STATE_COMPLETED, STATE_FAILED, STATE_CANCELED):
        return _jsonrpc_error(req_id, TASK_NOT_CANCELABLE, "Task is already in a terminal state")

    _mark_canceled(task)
    if worker := request.app[A2A_WORKERS_KEY].get(task_id):
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    return _jsonrpc_result(req_id, task)


async def _stream_task(
    request: web.Request,
    req_id: Any,
    task: dict[str, Any],
    worker: asyncio.Task,
    stream: _TaskStream,
) -> web.StreamResponse:
    resp = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    )
    task_id, context_id = task["id"], task["contextId"]

    async def artifact(text: str, *, append: bool, last: bool) -> None:
        event = make_artifact_update_event(
            task_id=task_id,
            context_id=context_id,
            artifact_id=stream.artifact_id,
            text=text,
            append=append,
            last_chunk=last,
        )
        await _sse_write(resp, req_id, event)

    try:
        await resp.prepare(request)
        await _sse_write(resp, req_id, task)
        stream.ready.set()
        while (item := await stream.queue.get()) is not None:
            delta, ack = item
            if ack.cancelled():
                continue
            await artifact(delta, append=bool(stream.delivered), last=False)
            stream.delivered.append(delta)
            if not ack.done():
                ack.set_result(None)

        state = task["status"]["state"]
        if task["artifacts"]:
            final_text = task["artifacts"][0]["parts"][0]["text"]
            prefix = "".join(stream.delivered)
            append = bool(prefix) and final_text.startswith(prefix)
            await artifact(
                final_text[len(prefix) :] if append else final_text, append=append, last=True
            )
        elif stream.delivered:
            await artifact("", append=True, last=True)
        await _sse_write(
            resp,
            req_id,
            make_status_update_event(
                task_id=task_id,
                context_id=context_id,
                state=state,
                final=True,
            ),
        )
        await resp.write_eof()
    finally:
        if not worker.done():
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    return resp


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_a2a_routes(
    app: web.Application,
    agent_loop: Any,
    *,
    name: str,
    description: str,
    base_url: str,
    version: str,
    timeout: float = 120.0,
    max_tasks: int = 2048,
    streaming: bool = False,
) -> None:
    """Register A2A routes on an existing ``aiohttp.web.Application``.

    Args:
        app: The aiohttp app to attach routes to.
        agent_loop: An object with a ``process_direct`` method.
        name: Human-readable agent name for the Agent Card.
        description: Short description for the Agent Card.
        base_url: Public-facing base URL (e.g. ``http://192.168.1.10:8900``).
        version: Agent semantic version.
        timeout: Per-request timeout in seconds.
        max_tasks: Maximum number of stored tasks before oldest eviction.
        streaming: Whether streaming is advertised in the Agent Card.
    """
    rpc_url = base_url.rstrip("/") + "/a2a"

    card = build_agent_card(
        name=name,
        description=description,
        url=rpc_url,
        version=version,
        streaming=streaming,
    )

    app[A2A_AGENT_LOOP_KEY] = agent_loop
    app[A2A_CARD_KEY] = card
    app[A2A_TASKS_KEY] = {}
    app[A2A_WORKERS_KEY] = {}
    app[A2A_LOCKS_KEY] = WeakValueDictionary()
    app.on_shutdown.append(_stop_workers)
    app[A2A_TIMEOUT_KEY] = timeout
    app[A2A_MAX_TASKS_KEY] = max_tasks
    app[A2A_STREAMING_KEY] = streaming

    app.router.add_get("/.well-known/agent-card.json", handle_agent_card)
    app.router.add_get("/.well-known/agent.json", handle_agent_card)
    app.router.add_post("/a2a", handle_a2a_rpc)
