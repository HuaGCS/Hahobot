"""High-level programmatic interface to hahobot."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hahobot.agent.hook import AgentHook
from hahobot.agent.loop import AgentLoop
from hahobot.agent.run_runtime import capture_direct_result
from hahobot.bootstrap import build_agent_loop
from hahobot.bootstrap import make_provider as _make_provider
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
    ) -> Hahobot:
        """Create a Hahobot instance from a config file.

        Args:
            config_path: Path to ``config.json``.  Defaults to
                ``~/.hahobot/config.json``.
            workspace: Override the workspace directory from config.
        """
        from hahobot.config.loader import load_runtime_config
        from hahobot.config.schema import Config

        resolved: Path | None = None
        if config_path is not None:
            resolved = Path(config_path).expanduser().resolve()
            if not resolved.exists():
                raise FileNotFoundError(f"Config not found: {resolved}")

        config: Config = load_runtime_config(resolved)
        if workspace is not None:
            config.agents.defaults.workspace = str(Path(workspace).expanduser().resolve())

        provider = _make_provider(config)
        return cls(build_agent_loop(config, bus=MessageBus(), provider=provider))

    async def run(
        self,
        message: str,
        *,
        session_key: str = "sdk:default",
        hooks: list[AgentHook] | None = None,
    ) -> RunResult:
        """Run the agent once and return the result.

        Args:
            message: The user message to process.
            session_key: Session identifier for conversation isolation.
                Different keys get independent history.
            hooks: Optional lifecycle hooks for this run.
        """
        # Serialize concurrent run() calls so _extra_hooks is not corrupted
        # when multiple callers overlap.
        async with self._run_lock:
            prev = self._loop._extra_hooks
            if hooks is not None:
                self._loop._extra_hooks = list(hooks)
            try:
                response, details = await capture_direct_result(
                    self._loop.process_direct(message, session_key=session_key)
                )
            finally:
                self._loop._extra_hooks = prev

        content = (response.content if response else None) or ""
        messages = [{"role": "user", "content": message}, *details.messages]
        if not details.messages and content:
            messages.append({"role": "assistant", "content": content})
        return RunResult(content=content, tools_used=details.tools_used, messages=messages)
