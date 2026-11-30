from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.agent.history_archive import HistoryArchiveStore
from hahobot.agent.loop import AgentLoop
from hahobot.agent.subagent import SubagentManager
from hahobot.bus.events import InboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import ExecToolConfig, ImageGenConfig, WebToolsConfig


def _provider() -> MagicMock:
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.generation = MagicMock(max_tokens=4096)
    return provider


def test_agent_loop_does_not_register_web_tools_when_disabled(tmp_path) -> None:
    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
            web_config=WebToolsConfig(enable=False),
        )

    assert loop.tools.get("web_search") is None
    assert loop.tools.get("web_fetch") is None


def test_apply_runtime_tool_config_toggles_exec_and_web_tools(tmp_path) -> None:
    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
            web_config=WebToolsConfig(enable=False),
            exec_config=ExecToolConfig(enable=False),
        )

    assert loop.tools.get("exec") is None
    assert loop.tools.get("web_search") is None
    assert loop.tools.get("web_fetch") is None


def test_apply_runtime_tool_config_updates_existing_tool_instances(tmp_path) -> None:
    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
            web_config=WebToolsConfig.model_validate(
                {"enable": True, "proxy": "http://proxy-a", "search": {"provider": "duckduckgo"}}
            ),
            exec_config=ExecToolConfig(
                enable=True,
                confirmation_mode="always",
                timeout=30,
                sandbox="sandbox-a",
                path_append="/opt/a",
                allowed_env_keys=["JAVA_HOME"],
            ),
        )

    exec_tool = loop.tools.get("exec")
    web_search_tool = loop.tools.get("web_search")
    web_fetch_tool = loop.tools.get("web_fetch")

    loop.exec_config = ExecToolConfig(
        enable=True,
        confirmation_mode="allow",
        timeout=45,
        sandbox="sandbox-b",
        path_append="/opt/b",
        allowed_env_keys=["GOPATH"],
    )
    loop.web_enabled = True
    loop.web_proxy = "http://proxy-b"
    loop.web_search_provider = "searxng"
    loop.web_search_base_url = "http://localhost:8080"
    loop.web_search_max_results = 7

    loop._apply_runtime_tool_config()

    assert loop.tools.get("exec") is exec_tool
    assert exec_tool is not None
    assert exec_tool.timeout == 45
    assert exec_tool.confirmation_mode == "allow"
    assert exec_tool.approval_store is loop.exec_approval_store
    assert exec_tool.sandbox == "sandbox-b"
    assert exec_tool.path_append == "/opt/b"
    assert exec_tool.allowed_env_keys == ["GOPATH"]

    assert loop.tools.get("web_search") is web_search_tool
    assert web_search_tool is not None
    assert web_search_tool.provider == "searxng"
    assert web_search_tool.base_url == "http://localhost:8080"
    assert web_search_tool.max_results == 7
    assert web_search_tool.proxy == "http://proxy-b"

    assert loop.tools.get("web_fetch") is web_fetch_tool
    assert web_fetch_tool is not None
    assert web_fetch_tool.proxy == "http://proxy-b"


def test_duckduckgo_web_policy_is_ready_without_extra_config(tmp_path) -> None:
    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
            web_config=WebToolsConfig.model_validate(
                {"enable": True, "search": {"provider": "duckduckgo"}}
            ),
        )

    decision = loop._tool_policy().web()
    assert decision.status == "ok"
    assert "provider=duckduckgo" in decision.detail
    assert "serialized=true" in decision.detail

    loop.exec_config = ExecToolConfig(enable=True, allowed_env_keys=["JAVA_HOME"])
    loop.web_enabled = True
    loop.web_search_provider = "searxng"
    loop.web_search_base_url = "http://localhost:8080"
    loop._apply_runtime_tool_config()

    exec_tool = loop.tools.get("exec")
    assert exec_tool is not None
    assert exec_tool.allowed_env_keys == ["JAVA_HOME"]
    assert loop.tools.get("web_search") is not None
    assert loop.tools.get("web_fetch") is not None

    loop.exec_config = ExecToolConfig(enable=False)
    loop.web_enabled = False
    loop._apply_runtime_tool_config()

    assert loop.tools.get("exec") is None
    assert loop.tools.get("web_search") is None
    assert loop.tools.get("web_fetch") is None


def test_apply_runtime_tool_config_updates_existing_image_gen_tool(tmp_path) -> None:
    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
            image_gen_config=ImageGenConfig(
                enabled=True,
                api_key="image-key-a",
                base_url="https://image-a.example.com/v1",
                model="gpt-image-a",
                proxy="http://proxy-a",
                timeout=20,
                reference_image="ref-a.png",
            ),
        )

    image_tool = loop.tools.get("image_gen")

    loop.image_gen_config = ImageGenConfig(
        enabled=True,
        api_key="image-key-b",
        base_url="https://image-b.example.com/v1",
        model="gpt-image-b",
        proxy="http://proxy-b",
        timeout=45,
        reference_image="__default__",
    )
    loop.restrict_to_workspace = True

    loop._apply_runtime_tool_config()

    assert loop.tools.get("image_gen") is image_tool
    assert image_tool is not None
    assert image_tool._api_key == "image-key-b"
    assert image_tool.base_url == "https://image-b.example.com/v1"
    assert image_tool.model == "gpt-image-b"
    assert image_tool.proxy == "http://proxy-b"
    assert image_tool.timeout == 45
    assert image_tool._default_reference == "__default__"
    assert image_tool.restrict_to_workspace is True


def test_set_tool_context_updates_message_history_and_image_tools(tmp_path) -> None:
    class _ContextRecorder:
        def __init__(self, name: str) -> None:
            self._name = name
            self.calls: list[tuple] = []
            self.personas: list[str | None] = []

        @property
        def name(self) -> str:
            return self._name

        def set_context(self, *args) -> None:
            self.calls.append(args)

        def set_persona(self, persona: str | None) -> None:
            self.personas.append(persona)

    with patch("hahobot.agent.loop.SubagentManager") as mock_sub_mgr:
        mock_sub_mgr.return_value.cancel_by_session = AsyncMock(return_value=0)
        loop = AgentLoop(
            bus=MessageBus(),
            provider=_provider(),
            workspace=tmp_path,
        )

    message_tool = _ContextRecorder("message")
    spawn_tool = _ContextRecorder("spawn")
    cron_tool = _ContextRecorder("cron")
    history_search_tool = _ContextRecorder("history_search")
    history_expand_tool = _ContextRecorder("history_expand")
    history_timeline_tool = _ContextRecorder("history_timeline")
    self_tool = _ContextRecorder("self_inspect")
    image_tool = _ContextRecorder("image_gen")

    for tool in (
        message_tool,
        spawn_tool,
        cron_tool,
        history_search_tool,
        history_expand_tool,
        history_timeline_tool,
        self_tool,
        image_tool,
    ):
        loop.tools.register(tool)

    loop._set_tool_context("telegram/main", "chat-1", "msg-1", "alice", "unified:default")

    assert message_tool.calls == [("telegram/main", "chat-1", "msg-1", "unified:default")]
    assert spawn_tool.calls == [("telegram/main", "chat-1", "unified:default")]
    assert cron_tool.calls == [("telegram/main", "chat-1")]
    assert history_search_tool.calls == [("telegram/main", "chat-1", "alice", "unified:default")]
    assert history_expand_tool.calls == [("telegram/main", "chat-1", "alice", "unified:default")]
    assert history_timeline_tool.calls == [("telegram/main", "chat-1", "alice", "unified:default")]
    assert self_tool.calls == [("telegram/main", "chat-1", "unified:default", "alice")]
    assert image_tool.personas == ["alice"]


async def test_concurrent_tools_use_their_own_session_persona_and_image_reference(
    tmp_path, monkeypatch
) -> None:
    loop = AgentLoop(
        bus=MessageBus(),
        provider=_provider(),
        workspace=tmp_path,
        image_gen_config=ImageGenConfig(enabled=True, api_key="test-key", model="gpt-image-1"),
    )
    archive_ids = {}
    for persona in ("alice", "bob"):
        persona_dir = tmp_path / "personas" / persona
        (persona_dir / ".hahobot").mkdir(parents=True)
        (persona_dir / ".hahobot" / "st_manifest.json").write_text(
            '{"reference_image":"avatar.png"}'
        )
        (persona_dir / "avatar.png").write_bytes(persona.encode())
        archive_ids[persona] = HistoryArchiveStore(tmp_path, persona).write_archive(
            session_key=f"cli:thread:{persona}",
            history_entry=f"roadmap for {persona}",
            messages=[{"role": "user", "content": f"roadmap for {persona}"}],
            source="test",
        )

    async def fake_edit(prompt, size, quality, style, refs):
        return refs[0].data.decode()

    monkeypatch.setattr(loop.tools.get("image_gen"), "_execute_openai_edit", fake_edit)
    both_bound = asyncio.Barrier(2)

    async def run(persona):
        key = f"cli:thread:{persona}"
        loop._set_tool_context("cli", persona, persona=persona, session_key=key)
        await both_bound.wait()
        execute = loop.tools.execute
        search, timeline, expanded, inspected, image = await asyncio.gather(
            execute("history_search", {"query": "roadmap"}),
            execute("history_timeline", {"query": "roadmap"}),
            execute("history_expand", {"id": archive_ids[persona]}),
            execute("self_inspect", {}),
            execute("image_gen", {"prompt": "avatar", "reference_image": "__default__"}),
        )
        assert archive_ids[persona] in search
        assert archive_ids[persona] in timeline
        assert f"USER: roadmap for {persona}" in expanded
        snapshot = json.loads(inspected)
        assert snapshot["session"]["key"] == snapshot["subagents"]["current_session_key"] == key
        assert snapshot["session"]["chat_id"] == snapshot["session"]["persona"] == persona
        assert image == persona

    async with asyncio.timeout(10):
        await asyncio.gather(run("alice"), run("bob"))


@pytest.mark.parametrize("inner_exit", ["return", "error", "cancel", "scene"])
async def test_nested_turn_restores_tool_routing_persona_and_delivery_receipt(
    tmp_path, monkeypatch, inner_exit
):
    loop = AgentLoop(
        bus=MessageBus(),
        provider=_provider(),
        workspace=tmp_path,
        image_gen_config=ImageGenConfig(enabled=True, api_key="test-key", model="gpt-image-1"),
    )
    message = loop.tools.get("message")
    image = loop.tools.get("image_gen")
    sent = AsyncMock()
    message.set_send_callback(sent)
    for name in ("outer", "inner"):
        (tmp_path / "personas" / name).mkdir(parents=True)
        session = loop.sessions.get_or_create(f"cli:{name}")
        session.metadata["persona"] = name
        loop.sessions.save(session)

    def assert_origin(chat, persona, receipt):
        assert message._context.get() == ("cli", chat, None, f"cli:{chat}")
        assert message._delivery.get() is receipt
        assert image._persona.get() == persona
        assert loop.tools.get("self_inspect")._context.get() == (
            "cli",
            chat,
            f"cli:{chat}",
            persona,
        )
        for tool_name in ("history_search", "history_timeline", "history_expand"):
            assert loop.tools.get(tool_name)._context.get() == (persona, f"cli:{chat}")

    async def generate_image(**kwargs):
        assert image._persona.get() == "inner"
        raise OSError("scene interrupted")

    async def run_tools(messages, *, chat_id, **kwargs):
        receipt = message._delivery.get()
        assert_origin(chat_id, chat_id, receipt)
        assert not message.sent_in_turn
        if chat_id == "outer":
            if inner_exit == "scene":
                # Call the slash handler directly, in the outer task and scope.
                msg = InboundMessage("cli", "user", "inner", "/scene daily")
                response = await loop._scene_commands.generate(
                    msg, loop.sessions.get_or_create("cli:inner"), subcommand="daily"
                )
                assert "scene interrupted" in response.content
            else:
                inner = loop.process_direct("inner", session_key="cli:inner", chat_id="inner")
                if inner_exit == "return":
                    assert await inner is None  # Its message tool delivered the reply.
                else:
                    error = RuntimeError if inner_exit == "error" else asyncio.CancelledError
                    with pytest.raises(error):
                        await inner
            assert_origin("outer", "outer", receipt)
            assert not message.sent_in_turn
        await message.execute(content=chat_id)
        if chat_id == "inner" and inner_exit == "error":
            raise RuntimeError("inner turn failed")
        if chat_id == "inner" and inner_exit == "cancel":
            raise asyncio.CancelledError()
        return "finished", ["message"], messages, "completed"

    loop._set_tool_context("cli", "caller", persona="caller")
    original = message._delivery.get()
    monkeypatch.setattr(image, "execute", generate_image)
    monkeypatch.setattr(loop, "_run_agent_loop", run_tools)
    async with asyncio.timeout(5):
        assert await loop.process_direct("outer", session_key="cli:outer", chat_id="outer") is None
    assert_origin("caller", "caller", original)
    assert not message.sent_in_turn
    recipients = [call.args[0].chat_id for call in sent.await_args_list]
    assert recipients == (["outer"] if inner_exit == "scene" else ["inner", "outer"])
    await loop.close_mcp()


@pytest.mark.asyncio
async def test_subagent_manager_respects_disabled_web_tools(tmp_path) -> None:
    mgr = SubagentManager(
        provider=_provider(),
        workspace=tmp_path,
        bus=MessageBus(),
        max_tool_result_chars=4000,
        web_enabled=False,
    )
    mgr._announce_result = AsyncMock()

    async def fake_run(spec):
        assert spec.tools.get("web_search") is None
        assert spec.tools.get("web_fetch") is None
        return SimpleNamespace(
            stop_reason="done",
            final_content="done",
            error=None,
            tool_events=[],
        )

    mgr.runner.run = AsyncMock(side_effect=fake_run)

    await mgr._run_subagent(
        "sub-1",
        "do task",
        "label",
        "implement",
        {"channel": "test", "chat_id": "c1"},
    )

    mgr.runner.run.assert_awaited_once()
