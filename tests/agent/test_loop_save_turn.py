from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.context import ContextBuilder
from hahobot.agent.loop import AgentLoop
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.providers.base import GenerationSettings, LLMResponse
from hahobot.session.manager import Session


def _mk_loop() -> AgentLoop:
    loop = AgentLoop.__new__(AgentLoop)
    from hahobot.config.schema import AgentDefaults

    loop.max_tool_result_chars = AgentDefaults().max_tool_result_chars
    return loop


def _make_full_loop(tmp_path: Path) -> AgentLoop:
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.generation = GenerationSettings(max_tokens=0)
    provider.estimate_prompt_tokens.return_value = (64, "test-counter")
    response = LLMResponse(content="ok", tool_calls=[])
    provider.chat_with_retry = AsyncMock(return_value=response)
    provider.chat_stream_with_retry = AsyncMock(return_value=response)

    loop = AgentLoop(
        bus=MessageBus(),
        provider=provider,
        workspace=tmp_path,
        model="test-model",
        context_window_tokens=4096,
    )
    loop._connect_mcp = AsyncMock()  # type: ignore[method-assign]
    loop._run_preflight_token_consolidation = AsyncMock()  # type: ignore[method-assign]
    loop._ensure_background_token_consolidation = MagicMock()  # type: ignore[method-assign]
    return loop


def test_save_turn_skips_multimodal_user_when_only_runtime_context() -> None:
    loop = _mk_loop()
    session = Session(key="test:runtime-only")
    runtime = ContextBuilder._RUNTIME_CONTEXT_TAG + "\nCurrent Time: now (UTC)"

    loop._save_turn(
        session,
        [{"role": "user", "content": [{"type": "text", "text": runtime}]}],
        skip=0,
    )
    assert session.messages == []


def test_save_turn_keeps_image_placeholder_with_path_after_runtime_strip() -> None:
    loop = _mk_loop()
    session = Session(key="test:image")
    runtime = ContextBuilder._RUNTIME_CONTEXT_TAG + "\nCurrent Time: now (UTC)"

    loop._save_turn(
        session,
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": runtime},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,abc"},
                        "_meta": {"path": "/media/feishu/photo.jpg"},
                    },
                ],
            }
        ],
        skip=0,
    )
    assert session.messages[0]["content"] == [
        {"type": "text", "text": "[image: /media/feishu/photo.jpg]"}
    ]


def test_save_turn_keeps_image_placeholder_without_meta() -> None:
    loop = _mk_loop()
    session = Session(key="test:image-no-meta")
    runtime = ContextBuilder._RUNTIME_CONTEXT_TAG + "\nCurrent Time: now (UTC)"

    loop._save_turn(
        session,
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": runtime},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
                ],
            }
        ],
        skip=0,
    )
    assert session.messages[0]["content"] == [{"type": "text", "text": "[image]"}]


def test_save_turn_keeps_tool_results_under_16k() -> None:
    loop = _mk_loop()
    session = Session(key="test:tool-result")
    content = "x" * 12_000

    loop._save_turn(
        session,
        [{"role": "tool", "tool_call_id": "call_1", "name": "read_file", "content": content}],
        skip=0,
    )

    assert session.messages[0]["content"] == content


def test_save_turn_keeps_persona_private_content_without_marker() -> None:
    loop = _mk_loop()
    session = Session(key="test:persona-private")

    loop._save_turn(
        session,
        [
            {
                "role": "user",
                "content": ("Remember <persona-private>call me captain</persona-private>"),
            }
        ],
        skip=0,
    )

    assert session.messages[0]["content"] == "Remember call me captain"


def test_restore_runtime_checkpoint_rehydrates_completed_and_pending_tools() -> None:
    loop = _mk_loop()
    session = Session(
        key="test:checkpoint",
        metadata={
            AgentLoop._PENDING_USER_TURN_KEY: True,
            AgentLoop._RUNTIME_CHECKPOINT_KEY: {
                "assistant_message": {
                    "role": "assistant",
                    "content": "working",
                    "tool_calls": [
                        {
                            "id": "call_done",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"},
                        },
                        {
                            "id": "call_pending",
                            "type": "function",
                            "function": {"name": "exec", "arguments": "{}"},
                        },
                    ],
                },
                "completed_tool_results": [
                    {
                        "role": "tool",
                        "tool_call_id": "call_done",
                        "name": "read_file",
                        "content": "ok",
                    }
                ],
                "pending_tool_calls": [
                    {
                        "id": "call_pending",
                        "type": "function",
                        "function": {"name": "exec", "arguments": "{}"},
                    }
                ],
            },
        },
    )

    restored = loop._restore_runtime_checkpoint(session)

    assert restored is True
    assert session.metadata.get(AgentLoop._RUNTIME_CHECKPOINT_KEY) is None
    assert session.metadata.get(AgentLoop._PENDING_USER_TURN_KEY) is None
    assert session.messages[0]["role"] == "assistant"
    assert session.messages[1]["tool_call_id"] == "call_done"
    assert session.messages[2]["tool_call_id"] == "call_pending"
    assert "interrupted before this tool finished" in session.messages[2]["content"].lower()


def test_restore_runtime_checkpoint_dedupes_overlapping_tail() -> None:
    loop = _mk_loop()
    session = Session(
        key="test:checkpoint-overlap",
        messages=[
            {
                "role": "assistant",
                "content": "working",
                "tool_calls": [
                    {
                        "id": "call_done",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    },
                    {
                        "id": "call_pending",
                        "type": "function",
                        "function": {"name": "exec", "arguments": "{}"},
                    },
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_done",
                "name": "read_file",
                "content": "ok",
            },
        ],
        metadata={
            AgentLoop._RUNTIME_CHECKPOINT_KEY: {
                "assistant_message": {
                    "role": "assistant",
                    "content": "working",
                    "tool_calls": [
                        {
                            "id": "call_done",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"},
                        },
                        {
                            "id": "call_pending",
                            "type": "function",
                            "function": {"name": "exec", "arguments": "{}"},
                        },
                    ],
                },
                "completed_tool_results": [
                    {
                        "role": "tool",
                        "tool_call_id": "call_done",
                        "name": "read_file",
                        "content": "ok",
                    }
                ],
                "pending_tool_calls": [
                    {
                        "id": "call_pending",
                        "type": "function",
                        "function": {"name": "exec", "arguments": "{}"},
                    }
                ],
            }
        },
    )

    restored = loop._restore_runtime_checkpoint(session)

    assert restored is True
    assert session.metadata.get(AgentLoop._RUNTIME_CHECKPOINT_KEY) is None
    assert len(session.messages) == 3
    assert session.messages[0]["role"] == "assistant"
    assert session.messages[1]["tool_call_id"] == "call_done"
    assert session.messages[2]["tool_call_id"] == "call_pending"


def test_legacy_committed_tool_checkpoint_preserves_iteration_limit_reply() -> None:
    loop = _mk_loop()
    assistant = {"role": "assistant", "tool_calls": [{"id": "call-1"}]}
    result = {"role": "tool", "tool_call_id": "call-1", "content": "ok"}
    session = Session(
        key="cli:finished",
        messages=[
            {"role": "user", "content": "question"},
            assistant,
            result,
            {"role": "assistant", "content": "Reached iteration limit"},
        ],
        metadata={
            AgentLoop._WORKING_CHECKPOINT_KEY: {"status": "blocked"},
            AgentLoop._RUNTIME_CHECKPOINT_KEY: {
                "phase": "tools_completed",
                "assistant_message": assistant,
                "completed_tool_results": [result],
            },
        },
    )
    assert loop._restore_runtime_checkpoint(session)
    assert session.metadata == {AgentLoop._WORKING_CHECKPOINT_KEY: {"status": "blocked"}}
    assert len(session.messages) == 4


def test_marked_tool_arguments_and_thinking_stay_out_of_checkpoint_and_history(tmp_path):
    loop = _make_full_loop(tmp_path)
    session = loop.sessions.get_or_create("cli:private-tools")
    raw = json.dumps({"s": ["public\nprivate: argument-secret", "  keep spacing  "]})
    call = {"id": "call-1", "function": {"name": "write_file", "arguments": raw}}
    clean_block = {"type": "thinking", "thinking": " keep exact ", "signature": "sig"}
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [call],
        "reasoning_content": "<private>reasoning-secret</private>",
        "thinking_blocks": [
            clean_block,
            {
                "type": "thinking",
                "thinking": "<private>signed-secret</private>",
                "signature": "sig2",
            },
        ],
    }
    payload = {
        "phase": "awaiting_tools",
        "assistant_message": assistant,
        "pending_tool_calls": [call],
        "completed_tool_results": [{"role": "tool", "content": "ok\nprivate: result-secret"}],
    }
    loop._set_runtime_checkpoint(session, payload)
    loop._save_turn(session, [assistant], skip=0)
    loop.sessions.save(session)
    physical = loop.sessions._get_session_path(session.key).read_text()
    assert "-secret" not in physical
    persisted = session.messages[-1]
    assert json.loads(persisted["tool_calls"][0]["function"]["arguments"])["s"] == [
        "public",
        "  keep spacing  ",
    ]
    assert persisted["thinking_blocks"] == [clean_block]
    assert call["function"]["arguments"] == raw
    assert len(assistant["thinking_blocks"]) == 2


async def test_proactive_reply_records_only_public_text(tmp_path):
    loop = _make_full_loop(tmp_path)
    reply = OutboundMessage(
        channel="webui", chat_id="saved", content="ok\nprivate: delivery-secret"
    )
    await loop._record_proactive_delivery(reply)
    path = loop.sessions._get_session_path("webui:saved")
    assert "delivery-secret" not in path.read_text()
    assert loop.sessions.get_or_create("webui:saved").messages[-1]["content"] == "ok"


@pytest.mark.asyncio
async def test_process_message_persists_user_message_before_turn_completes(tmp_path: Path) -> None:
    loop = _make_full_loop(tmp_path)
    loop._run_agent_loop = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]

    msg = InboundMessage(
        channel="feishu",
        sender_id="u1",
        chat_id="c1",
        content="persist me <private>ephemeral</private>\nprivate: line-secret",
    )
    with pytest.raises(RuntimeError, match="boom"):
        await loop._process_message(msg)

    loop.sessions.invalidate("feishu:c1")
    persisted = loop.sessions.get_or_create("feishu:c1")
    assert [message["role"] for message in persisted.messages] == ["user"]
    assert persisted.messages[0]["content"] == "persist me [private redacted]"
    raw = loop.sessions._get_session_path(msg.session_key).read_text()
    assert "ephemeral" not in raw and "line-secret" not in raw
    assert persisted.metadata.get(AgentLoop._PENDING_USER_TURN_KEY) is True
    assert persisted.updated_at >= persisted.created_at


@pytest.mark.asyncio
@pytest.mark.parametrize("system_turn", [False, True])
async def test_checkpoint_completion_survives_jsonl_reload(tmp_path: Path, system_turn: bool):
    loop = _make_full_loop(tmp_path)
    content = "task <private>user-secret</private>\nprivate: line-secret"
    thinking = [{"type": "thinking", "thinking": "step", "signature": "original-signature"}]
    response = LLMResponse(content="done <private>reply-secret</private>", thinking_blocks=thinking)
    loop.provider.chat_with_retry.return_value = response
    key = "feishu:completed"
    if system_turn:
        msg = InboundMessage(channel="system", chat_id=key, sender_id="cron", content=content)
        await loop._process_message(msg)
    else:
        await loop.process_direct(content, session_key=key)

    # The live model sees this turn's input. Every historical metadata line is retained on disk.
    sent = loop.provider.chat_with_retry.await_args.kwargs["messages"]
    assert any("user-secret" in str(m["content"]) for m in sent if m["role"] == "user")
    path = loop.sessions._get_session_path(key)
    raw = path.read_bytes()
    assert all(secret not in raw for secret in (b"user-secret", b"line-secret", b"reply-secret"))
    loop.sessions.invalidate(key)
    state = loop._load_session_turn_state(key=key, channel="feishu", chat_id="completed")
    assert state.session.metadata[AgentLoop._WORKING_CHECKPOINT_KEY]["status"] == "completed"
    assert AgentLoop._RUNTIME_CHECKPOINT_KEY not in state.session.metadata
    assert AgentLoop._PENDING_USER_TURN_KEY not in state.session.metadata
    assert state.session.messages[-1]["content"] == "done [private redacted]"
    assert path.read_bytes() == raw
    await loop.process_direct("continue", session_key=key)
    replay = loop.provider.chat_with_retry.await_args.kwargs["messages"]
    previous = next(m for m in replay if m["role"] == "assistant")
    assert previous["thinking_blocks"] == thinking


def test_legacy_final_checkpoint_recovery_distinguishes_saved_and_unfinished_reply(tmp_path: Path):
    loop = _make_full_loop(tmp_path)
    key = "cli:legacy"
    final = {"role": "assistant", "content": "answer"}
    metadata = {
        AgentLoop._RUNTIME_CHECKPOINT_KEY: {"phase": "final_response", "assistant_message": final},
        AgentLoop._WORKING_CHECKPOINT_KEY: {"status": "completed", "goal": "question"},
    }
    records = [
        {"_type": "metadata", "key": key, "metadata": metadata},
        {"role": "user", "content": "question"},
    ]
    path = loop.sessions._get_session_path(key)
    for saved in (False, True):
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in records + ([final] if saved else []))
        )
        loop.sessions.invalidate(key)
        state = loop._load_session_turn_state(key=key, channel="cli", chat_id="legacy")
        assert [m["content"] for m in state.session.messages] == ["question", "answer"]
        status = state.session.metadata[AgentLoop._WORKING_CHECKPOINT_KEY]["status"]
        assert status == ("completed" if saved else "interrupted")
        assert AgentLoop._RUNTIME_CHECKPOINT_KEY not in state.session.metadata


@pytest.mark.asyncio
async def test_process_message_does_not_duplicate_early_persisted_user_message(
    tmp_path: Path,
) -> None:
    loop = _make_full_loop(tmp_path)
    loop._run_agent_loop = AsyncMock(
        return_value=(
            "done",
            [],
            [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "done"},
            ],
            "stop",
        )
    )  # type: ignore[method-assign]

    result = await loop._process_message(
        InboundMessage(channel="feishu", sender_id="u1", chat_id="c2", content="hello")
    )

    assert result is not None
    assert result.content == "done"
    session = loop.sessions.get_or_create("feishu:c2")
    assert [
        {key: value for key, value in message.items() if key in {"role", "content"}}
        for message in session.messages
    ] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "done"},
    ]
    assert AgentLoop._PENDING_USER_TURN_KEY not in session.metadata


@pytest.mark.asyncio
async def test_process_system_message_uses_origin_route_context(tmp_path: Path) -> None:
    loop = _make_full_loop(tmp_path)
    loop._run_agent_loop = AsyncMock(
        return_value=(
            "background done",
            [],
            [
                {"role": "system", "content": "system"},
                {"role": "assistant", "content": "background done"},
            ],
            "stop",
        )
    )  # type: ignore[method-assign]

    result = await loop._process_message(
        InboundMessage(
            channel="system",
            sender_id="subagent",
            chat_id="feishu:c-system",
            content="background task",
        )
    )

    assert result is not None
    assert result.channel == "feishu"
    assert result.chat_id == "c-system"
    assert result.content == "background done"


@pytest.mark.asyncio
async def test_process_system_subagent_persists_followup_without_prompt_duplication(
    tmp_path: Path,
) -> None:
    loop = _make_full_loop(tmp_path)
    captured: dict[str, list[dict[str, object]]] = {}

    async def fake_run(messages, **kwargs):
        captured["messages"] = messages
        return (
            "background done",
            [],
            [*messages, {"role": "assistant", "content": "background done"}],
            "stop",
        )

    loop._run_agent_loop = AsyncMock(side_effect=fake_run)  # type: ignore[method-assign]

    result = await loop._process_message(
        InboundMessage(
            channel="system",
            sender_id="subagent",
            chat_id="feishu:c-followup",
            content="background task",
            metadata={
                "injected_event": "subagent_result",
                "subagent_task_id": "task-1",
                "subagent_status": "ok",
                "subagent_label": "worker",
            },
        )
    )

    assert result is not None
    assert result.content == "background done"
    assistant_messages = [
        message
        for message in captured["messages"]
        # Prompt history is timestamp-annotated, so match on substring.
        if message.get("role") == "assistant"
        and "background task" in str(message.get("content") or "")
    ]
    assert len(assistant_messages) == 1
    user_messages = [
        message
        for message in captured["messages"]
        if message.get("role") == "user" and "background task" in str(message.get("content") or "")
    ]
    assert user_messages == []

    session = loop.sessions.get_or_create("feishu:c-followup")
    followups = [
        message for message in session.messages if message.get("subagent_task_id") == "task-1"
    ]
    assert len(followups) == 1
    assert followups[0]["role"] == "assistant"
    assert followups[0]["injected_event"] == "subagent_result"
    assert followups[0]["subagent_status"] == "ok"
    assert followups[0]["subagent_label"] == "worker"


@pytest.mark.asyncio
async def test_process_system_subagent_followup_dedupes_same_task_id(tmp_path: Path) -> None:
    loop = _make_full_loop(tmp_path)
    captured: dict[str, list[dict[str, object]]] = {}
    session = loop.sessions.get_or_create("feishu:c-dedupe")
    session.add_message(
        "assistant",
        "background task",
        sender_id="subagent",
        injected_event="subagent_result",
        subagent_task_id="task-1",
        subagent_status="ok",
        subagent_label="worker",
    )
    loop.sessions.save(session)

    async def fake_run(messages, **kwargs):
        captured["messages"] = messages
        return (
            "background done",
            [],
            [*messages, {"role": "assistant", "content": "background done"}],
            "stop",
        )

    loop._run_agent_loop = AsyncMock(side_effect=fake_run)  # type: ignore[method-assign]

    result = await loop._process_message(
        InboundMessage(
            channel="system",
            sender_id="subagent",
            chat_id="feishu:c-dedupe",
            content="background task",
            metadata={
                "injected_event": "subagent_result",
                "subagent_task_id": "task-1",
                "subagent_status": "ok",
                "subagent_label": "worker",
            },
        )
    )

    assert result is not None
    assert result.content == "background done"
    assistant_messages = [
        message
        for message in captured["messages"]
        # Prompt history is timestamp-annotated, so match on substring.
        if message.get("role") == "assistant"
        and "background task" in str(message.get("content") or "")
    ]
    assert len(assistant_messages) == 1

    session = loop.sessions.get_or_create("feishu:c-dedupe")
    followups = [
        message for message in session.messages if message.get("subagent_task_id") == "task-1"
    ]
    assert len(followups) == 1


@pytest.mark.parametrize("key", ["webui:review", "webui:__temporary__-review"])
async def test_subagent_followups_cannot_recreate_a_reset_session(tmp_path, monkeypatch, key):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    loop = _make_full_loop(tmp_path / "workspace")
    # The physical chat and the owning conversation can differ (e.g. a thread).
    origin = {"channel": "webui", "chat_id": "transport"}
    context = loop.exec_approval_store.make_context(
        session_key=key, sender_id="user", channel="webui", chat_id="transport"
    )
    origin["approval_context"] = context
    await loop.subagents._announce_result("one", "job", "test", "done", origin, "ok")
    queued = await loop.bus.consume_inbound()
    assert loop._dispatch_runtime.turn_key(queued, queued.session_key) == key
    assert loop.sessions.get_or_create(key).messages[-1]["subagent_task_id"] == "one"
    assert loop.sessions.file_revision("webui:transport") is None
    assert (loop.sessions.file_revision(key) is None) == key.startswith("webui:__temporary__-")

    loop.exec_approval_store.clear_session(key)
    assert loop.sessions.delete_session(key)
    await loop._dispatch(queued)
    # A later result from an already-started subagent must also be discarded
    # before its eager persistence step.
    await loop.subagents._announce_result("two", "job", "test", "late", origin, "ok")
    loop.provider.chat_with_retry.assert_not_awaited()
    assert loop.bus.inbound.empty()
    assert loop.bus.outbound.empty()
    assert loop.sessions.file_revision(key) is None
    assert loop.sessions.list_temporary_sessions() == []


@pytest.mark.asyncio
async def test_next_turn_after_crash_closes_pending_user_turn_before_new_input(
    tmp_path: Path,
) -> None:
    loop = _make_full_loop(tmp_path)
    session = loop.sessions.get_or_create("feishu:c3")
    session.add_message("user", "old question")
    session.metadata[AgentLoop._PENDING_USER_TURN_KEY] = True
    loop.sessions.save(session)

    loop._run_agent_loop = AsyncMock(
        return_value=(
            "new answer",
            [],
            [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "old question"},
                {
                    "role": "assistant",
                    "content": "Error: Task interrupted before a response was generated.",
                },
                {"role": "user", "content": "new question"},
                {"role": "assistant", "content": "new answer"},
            ],
            "stop",
        )
    )  # type: ignore[method-assign]

    result = await loop._process_message(
        InboundMessage(channel="feishu", sender_id="u1", chat_id="c3", content="new question")
    )

    assert result is not None
    assert result.content == "new answer"
    session = loop.sessions.get_or_create("feishu:c3")
    assert [
        {key: value for key, value in message.items() if key in {"role", "content"}}
        for message in session.messages
    ] == [
        {"role": "user", "content": "old question"},
        {
            "role": "assistant",
            "content": "Error: Task interrupted before a response was generated.",
        },
        {"role": "user", "content": "new question"},
        {"role": "assistant", "content": "new answer"},
    ]
    assert AgentLoop._PENDING_USER_TURN_KEY not in session.metadata


@pytest.mark.parametrize("source", ["media", "system"])
async def test_merged_prompt_persists_only_the_current_user_input(tmp_path: Path, source: str):
    loop = _make_full_loop(tmp_path)
    key = "feishu:history-tail"
    session = loop.sessions.get_or_create(key)
    # A provider error (or legacy JSONL) can leave a user message at the tail.
    session.add_message("user", "previous request")
    loop.sessions.save(session)
    content = "next request <private>fixture-secret</private>"
    if source == "media":
        image = tmp_path / "photo.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        msg = InboundMessage(
            channel="feishu",
            chat_id="history-tail",
            sender_id="user",
            content=content,
            media=[str(image)],
        )
        expected = [
            {"type": "text", "text": f"[image: {image}]"},
            {"type": "text", "text": "next request [private redacted]"},
        ]
    else:
        msg = InboundMessage(channel="system", chat_id=key, sender_id="cron", content=content)
        expected = "next request [private redacted]"

    await loop._process_message(msg)

    prompt = loop.provider.chat_with_retry.await_args.kwargs["messages"]
    user_inputs = [m["content"] for m in prompt if m["role"] == "user"]
    assert len(user_inputs) == 1
    assert "previous request" in str(user_inputs[0]) and "next request" in str(user_inputs[0])
    loop.sessions.invalidate(key)
    history = loop.sessions.get_or_create(key).messages
    assert [m["role"] for m in history] == ["user", "user", "assistant"]
    assert [m["content"] for m in history] == ["previous request", expected, "ok"]
