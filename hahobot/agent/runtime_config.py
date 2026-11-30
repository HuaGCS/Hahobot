"""Runtime configuration and hot-reload helpers for AgentLoop."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from hahobot.agent.memory_backends.base import UserMemoryBackend
from hahobot.agent.tools.policy import RuntimeToolPolicy

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.config.schema import Config, MemoryConfig


class RuntimeConfigManager:
    """Own hot-reloadable runtime config application for one AgentLoop."""

    def __init__(self, loop: AgentLoop, startup_config: Config | None = None) -> None:
        self.loop = loop
        self._reload_lock = asyncio.Lock()
        self._applied_config = startup_config.model_copy(deep=True) if startup_config else None
        self._workspace_override = startup_config._workspace_override if startup_config else None

    def sync_tool_runtime_state(self) -> None:
        """Keep the delegated tool runtime aligned with mutable loop settings."""
        self.loop._tool_runtime.update_runtime(
            workspace=self.loop.workspace,
            exec_config=self.loop.exec_config,
            image_gen_config=self.loop.image_gen_config,
            restrict_to_workspace=self.loop.restrict_to_workspace,
            web_enabled=self.loop.web_enabled,
            brave_api_key=self.loop.brave_api_key,
            web_proxy=self.loop.web_proxy,
            web_search_provider=self.loop.web_search_provider,
            web_search_base_url=self.loop.web_search_base_url,
            web_search_max_results=self.loop.web_search_max_results,
            history_index_backend=self.loop.memory_config.archive.index_backend,
            timezone=self.loop.context.timezone,
        )

    def tool_policy(self) -> RuntimeToolPolicy:
        """Build the current internal tool policy view."""
        self.sync_tool_runtime_state()
        return self.loop._tool_runtime.policy()

    def apply_runtime_tool_config(self) -> None:
        """Apply runtime-configurable settings to already-registered tools."""
        self.sync_tool_runtime_state()
        self.loop._tool_runtime.apply_runtime_config()

    def rebind_runtime_workspace(self, workspace: Path) -> None:
        """Switch runtime-bound workspace references in place."""
        # Prepare the new transcript directory before changing any other bindings.
        self.loop.sessions.rebind_workspace(workspace)
        self.loop.workspace = workspace
        self.loop._mcp_runtime.update_runtime(workspace=workspace)
        self.loop.voice_replies.update_runtime(
            workspace=workspace,
            channels_config=self.loop.channels_config,
        )
        self.loop.context.rebind_runtime(
            workspace=workspace,
            timezone=self.loop.context.timezone,
            disabled_skills=self.loop._disabled_skills,
        )
        self.sync_tool_runtime_state()
        self.loop.memory_consolidator.rebind_runtime(
            workspace=workspace,
            sessions=self.loop.sessions,
        )
        self.loop.memory_consolidator.store = self.loop.context.memory
        self.loop.consolidator = self.loop.memory_consolidator
        self.loop.dream = self.loop.dream.for_store(self.loop.context.memory)

    def configure_memory_router(self) -> None:
        """Build the current memory router from runtime config."""
        current = getattr(self.loop, "memory_router", None)
        if current is not None and self.loop._memory_runtime.config == self.loop.memory_config:
            return
        if current is not None:
            current.request_retirement()
        self.loop._memory_runtime.update_runtime(self.loop.memory_config)
        self.loop.memory_router = self.loop._memory_runtime.build_router()

    def build_user_memory_backend(self, config: MemoryConfig) -> UserMemoryBackend:
        """Create the configured primary user-memory backend."""
        return self.loop._memory_runtime.build_user_backend(config)

    def build_memory_fallback_backend(
        self,
        config: MemoryConfig,
        primary: UserMemoryBackend,
    ) -> UserMemoryBackend | None:
        """Build an optional fallback memory backend for the active primary."""
        return self.loop._memory_runtime.build_fallback_backend(config, primary)

    def build_shadow_memory_backends(
        self,
        config: MemoryConfig,
        primary: UserMemoryBackend,
    ) -> list[UserMemoryBackend]:
        """Create optional shadow backends that receive writes in parallel."""
        return self.loop._memory_runtime.build_shadow_backends(config, primary)

    def apply_runtime_config(self, config) -> bool:
        """Apply hot-reloadable config to the current agent instance."""
        from hahobot.providers.base import GenerationSettings

        defaults = config.agents.defaults
        tools_cfg = config.tools
        web_cfg = tools_cfg.web
        search_cfg = web_cfg.search
        next_workspace = config.workspace_path
        next_timezone = defaults.timezone

        if next_workspace.resolve(strict=False) != self.loop.workspace.resolve(strict=False):
            self.rebind_runtime_workspace(next_workspace)

        self.loop._disabled_skills = list(defaults.disabled_skills)
        self.loop.context.rebind_runtime(
            workspace=self.loop.workspace,
            timezone=next_timezone,
            disabled_skills=self.loop._disabled_skills,
        )

        self.loop.model = defaults.model
        self.loop.dream.model = defaults.dream.model_override or self.loop.model
        self.loop.dream.max_batch_size = defaults.dream.max_batch_size
        self.loop.dream.max_iterations = defaults.dream.max_iterations
        self.loop.max_iterations = defaults.max_tool_iterations
        self.loop.context_window_tokens = defaults.context_window_tokens
        self.loop.context_block_limit = defaults.context_block_limit
        self.loop.max_tool_result_chars = defaults.max_tool_result_chars
        self.loop.exec_approval_store.set_result_budget(self.loop.max_tool_result_chars)
        self.loop.provider_retry_mode = defaults.provider_retry_mode
        self.loop.tool_hint_max_length = defaults.tool_hint_max_length
        self.loop.auto_compact.set_session_ttl_minutes(defaults.session_ttl_minutes)
        self.loop.exec_config = tools_cfg.exec
        self.loop.image_gen_config = tools_cfg.image_gen
        self.loop.memory_config = config.memory
        self.loop.subagent_config = defaults.subagent
        self.loop.restrict_to_workspace = tools_cfg.restrict_to_workspace
        self.loop.web_enabled = web_cfg.enable
        self.loop.brave_api_key = search_cfg.api_key or None
        self.loop.web_proxy = web_cfg.proxy or None
        self.loop.web_search_provider = search_cfg.provider
        self.loop.web_search_base_url = search_cfg.base_url or None
        self.loop.web_search_max_results = search_cfg.max_results
        self.loop.channels_config = config.channels
        self.loop.voice_replies.update_runtime(
            workspace=self.loop.workspace,
            channels_config=self.loop.channels_config,
        )

        self.loop.provider.generation = GenerationSettings(
            temperature=defaults.temperature,
            max_tokens=defaults.max_tokens,
            reasoning_effort=defaults.reasoning_effort,
        )
        if hasattr(self.loop.provider, "default_model"):
            self.loop.provider.default_model = self.loop.model
        self.loop.memory_consolidator.model = self.loop.model
        self.loop.memory_consolidator.context_window_tokens = self.loop.context_window_tokens
        self.loop.memory_consolidator.max_completion_tokens = defaults.max_tokens
        self.loop.subagents.apply_runtime_config(
            workspace=self.loop.workspace,
            model=self.loop.model,
            brave_api_key=self.loop.brave_api_key,
            web_proxy=self.loop.web_proxy,
            web_enabled=self.loop.web_enabled,
            web_search_provider=self.loop.web_search_provider,
            web_search_base_url=self.loop.web_search_base_url,
            web_search_max_results=self.loop.web_search_max_results,
            exec_config=self.loop.exec_config,
            restrict_to_workspace=self.loop.restrict_to_workspace,
            disabled_skills=self.loop._disabled_skills,
            model_roles=dict(defaults.subagent.models),
        )
        self.configure_memory_router()
        self.apply_runtime_tool_config()

        mcp_changed = self.loop._dump_mcp_servers(
            config.tools.mcp_servers
        ) != self.loop._dump_mcp_servers(self.loop._mcp_servers)
        self.loop._mcp_runtime.update_runtime(
            workspace=self.loop.workspace,
            servers=config.tools.mcp_servers,
        )
        return mcp_changed

    async def reload_runtime_config(self, config=None, *, force: bool = False) -> None:
        """Public wrapper for applying hot-reloadable runtime config."""
        gate = self.loop.workspace_gate
        if gate.using:
            if config is not None or force:
                raise RuntimeError(
                    "Cannot reload runtime config inside an active workspace operation"
                )
            return
        if config is None and self.loop.config_path is None:
            return

        def file_revision() -> int | None:
            if self.loop.config_path is not None:
                try:
                    return self.loop.config_path.stat().st_mtime_ns
                except FileNotFoundError:
                    pass
            return None

        if config is None and not force and file_revision() == self.loop._runtime_config_mtime_ns:
            return
        async with self._reload_lock:
            revision = file_revision()
            if config is None:
                if not force and revision == self.loop._runtime_config_mtime_ns:
                    return
                if revision is None:
                    await self.loop._reset_mcp_connections()
                    self.loop._mcp_servers = {}
                    self.loop._runtime_config_mtime_ns = None
                    return
                from hahobot.config.loader import load_runtime_config

                config = load_runtime_config(
                    self.loop.config_path, workspace_override=self._workspace_override
                )

            changed = config.workspace_path.resolve() != self.loop.workspace.resolve()
            async with gate.switch() if changed else nullcontext():
                # MCP transports belong to the old execution environment. Cancellation or
                # failure during their shutdown must leave every published workspace at A.
                if changed:
                    await self.loop._reset_mcp_connections()

                async def apply_agent(settings: Config) -> None:
                    if self.apply_runtime_config(settings) and not changed:
                        await self.loop._reset_mcp_connections()
                    await self.loop.memory_router.start()

                if self.loop.host_config_apply is not None:
                    await self.loop.host_config_apply(config, changed, apply_agent)
                else:
                    previous_workspace = self.loop.workspace
                    if changed and self.loop.cron_service is not None:
                        await self.loop.cron_service.rebind_store_async(
                            config.workspace_path / "cron" / "jobs.json"
                        )
                    try:
                        await apply_agent(config)
                    except BaseException:
                        if changed:
                            if self.loop.cron_service is not None:
                                await self.loop.cron_service.rebind_store_async(
                                    previous_workspace / "cron" / "jobs.json"
                                )
                            if self.loop.workspace != previous_workspace:
                                restored = self._applied_config
                                if restored is None:
                                    # Direct AgentLoop construction may not have a Config.
                                    restored = config.model_copy(deep=True)
                                    restored.agents.defaults.workspace = str(previous_workspace)
                                self.apply_runtime_config(restored)
                        raise
                if changed:
                    self.loop._session_route_overrides.clear()
                    self.loop.exec_approval_store.discard_workspace_requests()
                self._applied_config = config.model_copy(deep=True)
                self.loop._runtime_config_mtime_ns = revision

    async def reload_runtime_config_if_needed(self, *, force: bool = False) -> None:
        await self.reload_runtime_config(force=force)

    async def reload_mcp_servers_if_needed(self, *, force: bool = False) -> None:
        """Backward-compatible wrapper for runtime config reloads."""
        await self.reload_runtime_config_if_needed(force=force)

    def register_default_tools(self) -> None:
        """Register the default set of tools."""
        self.sync_tool_runtime_state()
        self.loop._tool_runtime.register_default_tools()

    async def connect_mcp(self) -> None:
        """Connect to configured MCP servers (one-time, lazy)."""
        async with self.loop.workspace_operation():
            await self.loop.memory_router.start()
            await self.loop._mcp_runtime.connect()
