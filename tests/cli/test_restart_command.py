"""Tests for /restart slash command."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.bus.events import InboundMessage
from hahobot.providers.base import LLMResponse
from hahobot.session.manager import Session
from hahobot.utils.self_update import SelfUpdateCheckResult, SelfUpdateError


def _make_loop(*, outbound_enabled=True):
    """Create a minimal AgentLoop with mocked dependencies."""
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.session.workspace import WorkspaceGate

    bus = MessageBus(outbound_enabled=outbound_enabled)
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    workspace = MagicMock()
    workspace.__truediv__ = MagicMock(return_value=MagicMock())

    with (
        patch("hahobot.agent.loop.ContextBuilder"),
        patch("hahobot.agent.loop.SessionManager") as session_manager,
        patch("hahobot.agent.loop.SubagentManager"),
    ):
        sessions: dict[str, Session] = {}
        session_manager.return_value.get_or_create.side_effect = lambda key: sessions.setdefault(
            key, Session(key)
        )
        session_manager.return_value.workspace_gate = WorkspaceGate()
        loop = AgentLoop(bus=bus, provider=provider, workspace=workspace)
    return loop, bus


class TestRestartCommand:
    @pytest.mark.parametrize("outbound_enabled", [False, True])
    async def test_restart_without_process_owner_returns_explanation(self, outbound_enabled):
        loop, bus = _make_loop(outbound_enabled=outbound_enabled)
        loop._connect_mcp = AsyncMock()
        reply = await loop.process_direct("/restart")
        assert reply is not None and "host" in reply.content
        assert bus.outbound.empty()

    async def test_compat_restart_routes_through_process_owner(self):
        from hahobot.command.builtin import cmd_restart
        from hahobot.command.router import CommandContext

        loop, bus = _make_loop()
        msg = InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/restart")
        ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw="/restart", loop=loop)
        loop.restart_handler = AsyncMock()
        assert await cmd_restart(ctx) is None
        assert "Restarting" in (await bus.consume_outbound()).content
        loop.restart_handler.assert_awaited_once_with(msg)

    @pytest.mark.parametrize("failure", ["timeout", "network", "cancel"])
    async def test_restart_owner_runs_even_if_ack_fails(self, monkeypatch, failure):
        loop, bus = _make_loop()
        msg = InboundMessage("test", "user", "chat", "/restart")
        started = asyncio.Event()

        async def publish(ack):
            started.set()
            if failure == "network":
                raise OSError("unavailable")
            await asyncio.Event().wait()

        monkeypatch.setattr(bus, "publish_outbound", publish)
        monkeypatch.setattr("hahobot.agent.dispatch_runtime._RESTART_ACK_TIMEOUT_S", 0.02)
        loop.restart_handler = AsyncMock()
        task = asyncio.create_task(loop._handle_restart(msg))
        async with asyncio.timeout(2):
            await started.wait()
            if failure == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
        loop.restart_handler.assert_awaited_once_with(msg)

    async def test_restart_intercepted_in_run_loop(self):
        loop, bus = _make_loop()
        msg = InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/restart")
        loop.restart_handler = AsyncMock()
        with patch.object(loop, "_dispatch", new_callable=AsyncMock) as dispatch:
            await bus.publish_inbound(msg)
            run_task = asyncio.create_task(loop.run())
            try:
                async with asyncio.timeout(2):
                    out = await bus.consume_outbound()
                    await bus.inbound.join()
            finally:
                run_task.cancel()
                await asyncio.gather(run_task, return_exceptions=True)
            assert "Restarting" in out.content
            dispatch.assert_not_called()
            loop.restart_handler.assert_awaited_once_with(msg)

    @pytest.mark.asyncio
    async def test_status_intercepted_in_run_loop(self):
        """Verify /status is handled at the run-loop level for immediate replies."""
        loop, bus = _make_loop()
        msg = InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/status")

        with patch.object(loop, "_dispatch", new_callable=AsyncMock) as mock_dispatch:
            await bus.publish_inbound(msg)

            loop._running = True
            run_task = asyncio.create_task(loop.run())
            await asyncio.sleep(0.1)
            loop._running = False
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass

            mock_dispatch.assert_not_called()
            out = await asyncio.wait_for(bus.consume_outbound(), timeout=1.0)
            assert "hahobot" in out.content.lower() or "Model" in out.content

    @pytest.mark.asyncio
    async def test_run_propagates_external_cancellation(self):
        """External task cancellation should not be swallowed by the inbound wait loop."""
        loop, _bus = _make_loop()

        run_task = asyncio.create_task(loop.run())
        await asyncio.sleep(0.1)
        run_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run_task, timeout=1.0)

    @pytest.mark.asyncio
    async def test_help_includes_restart(self):
        loop, bus = _make_loop()
        msg = InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/help")

        response = await loop._process_message(msg)

        assert response is not None
        assert "/restart" in response.content
        assert "/update" in response.content
        assert "/status" in response.content
        assert response.metadata == {"render_as": "text"}

    @pytest.mark.parametrize("mode", ["", "force", "bridge"])
    async def test_update_with_process_owner_restarts_only_after_success(self, mode):
        from hahobot.command.builtin import cmd_update
        from hahobot.command.router import CommandContext

        loop, bus = _make_loop()
        loop.restart_handler = AsyncMock()
        msg = InboundMessage("cli", "user", "direct", f"/update {mode}".strip())
        ctx = CommandContext(
            msg=msg, session=None, key=msg.session_key, raw=msg.content, args=mode, loop=loop
        )
        with patch("hahobot.command.builtin.perform_self_update") as update:
            start_reply = await cmd_update(ctx)
            assert "updat" in start_reply.content.lower() or "bridge" in start_reply.content.lower()
            async with asyncio.timeout(2):
                await asyncio.gather(*tuple(loop._background_tasks))
                completed = await bus.consume_outbound()
            assert "Restarting" in completed.content
            assert (completed.channel, completed.chat_id) == ("cli", "direct")
            if mode == "bridge":
                assert "bridge" in completed.content.lower()
            update.assert_called_once_with(
                channels_config=loop.channels_config,
                language="en",
                force=mode == "force",
                bridge_only=mode == "bridge",
            )
            loop.restart_handler.assert_awaited_once_with(msg)

    @pytest.mark.parametrize("mode", ["", "force", "bridge"])
    async def test_unmanaged_update_refuses_before_any_changes(self, mode):
        loop, bus = _make_loop(outbound_enabled=False)
        loop._connect_mcp = AsyncMock()
        with patch("hahobot.command.builtin.perform_self_update") as update:
            reply = await loop.process_direct(f"/update {mode}".strip())
        assert reply is not None and "/update check" in reply.content
        assert not loop._background_tasks and bus.outbound.empty()
        update.assert_not_called()

    @pytest.mark.parametrize("error", [SelfUpdateError("dirty worktree"), OSError("disk error")])
    async def test_update_reports_failure_without_restarting(self, error):
        from hahobot.command.builtin import cmd_update
        from hahobot.command.router import CommandContext

        loop, bus = _make_loop()
        loop.restart_handler = AsyncMock()
        msg = InboundMessage("cli", "user", "direct", "/update")
        ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw=msg.content, loop=loop)
        with patch("hahobot.command.builtin.perform_self_update", side_effect=error):
            await cmd_update(ctx)
            async with asyncio.timeout(2):
                await asyncio.gather(*tuple(loop._background_tasks))
                reply = await bus.consume_outbound()
            assert "Update failed" in reply.content and str(error) in reply.content
            loop.restart_handler.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_update_check_returns_rendered_report(self, monkeypatch):
        from hahobot.command.builtin import cmd_update
        from hahobot.command.router import CommandContext

        loop, _bus = _make_loop()
        msg = InboundMessage(
            channel="cli", sender_id="user", chat_id="direct", content="/update check"
        )
        ctx = CommandContext(
            msg=msg,
            session=None,
            key=msg.session_key,
            raw="/update check",
            args="check",
            loop=loop,
        )
        result = SelfUpdateCheckResult(
            mode="full",
            project_root=None,
            repo_root=None,
            branch="main",
            upstream="origin/main",
            worktree_clean=True,
            dirty_changes="",
            bridge_required=False,
            git_available=True,
            uv_available=True,
            npm_available=None,
            issues=(),
        )

        async def fake_to_thread(func, /, *args, **kwargs):
            return func(*args, **kwargs)

        monkeypatch.setattr("hahobot.command.builtin.asyncio.to_thread", fake_to_thread)
        monkeypatch.setattr("hahobot.command.builtin.inspect_self_update", lambda **kwargs: result)
        monkeypatch.setattr(
            "hahobot.command.builtin.format_self_update_check",
            lambda payload, language=None: f"report:{payload.mode}:{language}",
        )

        out = await cmd_update(ctx)

        assert out.content == "report:full:en"
        assert out.metadata == {"render_as": "text"}
        assert not loop._background_tasks

    @pytest.mark.asyncio
    async def test_update_unknown_subcommand_returns_usage(self):
        from hahobot.command.builtin import cmd_update
        from hahobot.command.router import CommandContext

        loop, _bus = _make_loop()
        msg = InboundMessage(
            channel="cli", sender_id="user", chat_id="direct", content="/update nope"
        )
        ctx = CommandContext(
            msg=msg,
            session=None,
            key=msg.session_key,
            raw="/update nope",
            args="nope",
            loop=loop,
        )

        out = await cmd_update(ctx)

        assert "Unknown /update subcommand" in out.content
        assert "/update check" in out.content
        assert out.metadata == {"render_as": "text"}

    @pytest.mark.asyncio
    async def test_status_reports_runtime_info(self):
        loop, _bus = _make_loop()
        session = loop.sessions.get_or_create("telegram:c1")
        for _ in range(3):
            session.add_message("user", "question")
        loop._start_time = time.time() - 125
        loop._last_usage = {"prompt_tokens": 0, "completion_tokens": 0}
        loop.consolidator.estimate_session_prompt_tokens = MagicMock(
            return_value=(20500, "tiktoken")
        )

        msg = InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/status")

        response = await loop._process_message(msg)

        assert response is not None
        assert "Model: test-model" in response.content
        assert "Tokens: 0 in / 0 out" in response.content
        assert "Context: 20k/65k (31%)" in response.content
        assert "Session: 3 messages" in response.content
        assert "Uptime: 2m 5s" in response.content
        assert response.metadata == {"render_as": "text"}

    @pytest.mark.asyncio
    async def test_run_agent_loop_resets_usage_when_provider_omits_it(self):
        loop, _bus = _make_loop()
        loop.provider.chat_with_retry = AsyncMock(
            side_effect=[
                LLMResponse(content="first", usage={"prompt_tokens": 9, "completion_tokens": 4}),
                LLMResponse(content="second", usage={}),
            ]
        )

        await loop._run_agent_loop([])
        assert loop._last_usage["prompt_tokens"] == 9
        assert loop._last_usage["completion_tokens"] == 4

        await loop._run_agent_loop([])
        assert loop._last_usage["prompt_tokens"] == 0
        assert loop._last_usage["completion_tokens"] == 0
        assert loop._usage_totals == {
            "prompt_tokens": 9,
            "completion_tokens": 4,
            "total_tokens": 13,
        }
        assert loop._usage_turn_count == 2

    @pytest.mark.asyncio
    async def test_status_falls_back_to_last_usage_when_context_estimate_missing(self):
        loop, _bus = _make_loop()
        session = loop.sessions.get_or_create("telegram:c1")
        session.add_message("user", "question")
        loop._last_usage = {"prompt_tokens": 1200, "completion_tokens": 34}
        loop.consolidator.estimate_session_prompt_tokens = MagicMock(return_value=(0, "none"))

        response = await loop._process_message(
            InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/status")
        )

        assert response is not None
        assert "Tokens: 1200 in / 34 out" in response.content
        assert "Context: 1k/65k (1%)" in response.content

    @pytest.mark.asyncio
    async def test_status_includes_memory_layer_summary(self, tmp_path: Path):
        loop, _bus = _make_loop()
        loop.workspace = tmp_path
        loop.context.workspace = tmp_path

        persona_dir = tmp_path / "personas" / "coder"
        persona_dir.mkdir(parents=True)
        (persona_dir / "PROFILE.md").write_text(
            "- Likes concise replies <!-- hahobot-meta: confidence=high last_verified=2026-04-01 -->\n",
            encoding="utf-8",
        )
        (persona_dir / "INSIGHTS.md").write_text(
            "- Prefers short review loops <!-- hahobot-meta: confidence=medium -->\n",
            encoding="utf-8",
        )

        session = loop.sessions.get_or_create("telegram:c1")
        session.metadata["persona"] = "coder"
        for _ in range(2):
            session.add_message("user", "question")
        loop._get_session_persona = MagicMock(return_value="coder")
        loop._last_usage = {"prompt_tokens": 10, "completion_tokens": 5}
        loop.consolidator.estimate_session_prompt_tokens = MagicMock(
            return_value=(1200, "tiktoken")
        )

        response = await loop._process_message(
            InboundMessage(channel="telegram", sender_id="u1", chat_id="c1", content="/status")
        )

        assert response is not None
        assert "Memory Layers: coder" in response.content
        assert "PROFILE.md: 1 bullets, 1 tagged, 1 verified, 0 legacy verify" in response.content
        assert "INSIGHTS.md: 1 bullets, 1 tagged, 0 verified, 0 legacy verify" in response.content
        assert "PROFILE.md = stable user facts/preferences" in response.content

    @pytest.mark.asyncio
    async def test_process_direct_preserves_render_metadata(self):
        loop, _bus = _make_loop()
        loop.subagents.get_running_count.return_value = 0

        response = await loop.process_direct("/status", session_key="cli:test")

        assert response is not None
        assert response.metadata == {"render_as": "text"}
