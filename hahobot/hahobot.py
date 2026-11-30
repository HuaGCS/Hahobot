"""High-level programmatic interface to hahobot."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hahobot.agent.hook import AgentHook
from hahobot.agent.loop import AgentLoop
from hahobot.agent.run_runtime import capture_direct_result
from hahobot.bootstrap import build_agent_loop
from hahobot.bootstrap import make_provider as _make_provider
from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus


@dataclass(slots=True)
class RunResult:
    """Result of a single agent run."""

    content: str
    tools_used: list[str]
    messages: list[dict[str, Any]]


class Hahobot:
    """Programmatic facade for running the hahobot agent.

    Usage::

        async with Hahobot.from_config() as bot:
            result = await bot.run("Summarize this repo", hooks=[MyHook()])
            print(result.content)
    """

    def __init__(self, loop: AgentLoop) -> None:
        self._loop = loop
        self._run_lock = asyncio.Lock()

    async def __aenter__(self) -> Hahobot:
        """Enter an SDK lifecycle that closes background services on exit."""
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        """Close MCP and memory background services when leaving the context."""
        await self.close()

    async def close(self) -> None:
        """Close MCP connections and durable-memory background workers."""
        await self._loop.close_mcp()

    @classmethod
    def from_config(
        cls,
        config_path: str | Path | None = None,
        *,
        workspace: str | Path | None = None,
        on_outbound: Callable[[OutboundMessage], Awaitable[None]] | None = None,
    ) -> Hahobot:
        """Create a Hahobot instance from a config file.

        Args:
            config_path: Path to ``config.json``.  Defaults to
                ``~/.hahobot/config.json``.
            workspace: Override the workspace directory from config.
            on_outbound: Async receiver for proactive messages from this bot, including
                the ``message`` tool. Raise on delivery failure.
        """
        from hahobot.config.loader import load_runtime_config
        from hahobot.config.schema import Config

        resolved: Path | None = None
        if config_path is not None:
            resolved = Path(config_path).expanduser().resolve()
            if not resolved.exists():
                raise FileNotFoundError(f"Config not found: {resolved}")

        config: Config = load_runtime_config(resolved, workspace_override=workspace)

        provider = _make_provider(config)
        bus = MessageBus(outbound_enabled=False, on_outbound=on_outbound)
        return cls(build_agent_loop(config, bus=bus, provider=provider))

    async def run(
        self,
        message: str,
        *,
        session_key: str = "sdk:default",
        hooks: list[AgentHook] | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> RunResult:
        """Run the agent once and return the result.

        Args:
            message: The user message to process.
            session_key: Session identifier for conversation isolation.
                Different keys get independent history.
            hooks: Optional lifecycle hooks for this run.
            on_progress: Async observer for this run's progress text. It may also
                accept a keyword-only ``tool_hint=False`` to identify tool activity.
        """
        # Serialize concurrent run() calls so _extra_hooks is not corrupted
        # when multiple callers overlap.
        async with self._run_lock:
            prev = self._loop._extra_hooks
            if hooks is not None:
                self._loop._extra_hooks = list(hooks)
            try:
                progress_options = {"on_progress": on_progress} if on_progress is not None else {}
                response, details = await capture_direct_result(
                    self._loop.process_direct(message, session_key=session_key, **progress_options)
                )
            finally:
                self._loop._extra_hooks = prev

        content = (response.content if response else None) or ""
        messages = [{"role": "user", "content": message}, *details.messages]
        if not details.messages and content:
            messages.append({"role": "assistant", "content": content})
        return RunResult(content=content, tools_used=details.tools_used, messages=messages)
