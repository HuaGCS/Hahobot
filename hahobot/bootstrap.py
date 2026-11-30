"""Shared runtime construction for the SDK and command-line entry points."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hahobot.agent.hook import AgentHook
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.config.schema import Config
    from hahobot.cron.service import CronService
    from hahobot.providers.base import LLMProvider
    from hahobot.session.manager import SessionManager


def build_agent_loop(
    config: Config,
    *,
    bus: MessageBus,
    provider: LLMProvider,
    config_path: Path | None = None,
    session_manager: SessionManager | None = None,
    cron_service: CronService | None = None,
    hooks: list[AgentHook] | None = None,
) -> AgentLoop:
    from hahobot.agent.loop import AgentLoop

    defaults = config.agents.defaults
    return AgentLoop(
        bus=bus,
        provider=provider,
        workspace=config.workspace_path,
        config_path=config_path or config._config_path,
        model=defaults.model,
        max_iterations=defaults.max_tool_iterations,
        context_window_tokens=defaults.context_window_tokens,
        context_block_limit=defaults.context_block_limit,
        max_tool_result_chars=defaults.max_tool_result_chars,
        provider_retry_mode=defaults.provider_retry_mode,
        subagent_config=defaults.subagent,
        tool_hint_max_length=defaults.tool_hint_max_length,
        web_config=config.tools.web,
        exec_config=config.tools.exec,
        image_gen_config=config.tools.image_gen,
        memory_config=config.memory,
        restrict_to_workspace=config.tools.restrict_to_workspace,
        mcp_servers=config.tools.mcp_servers,
        channels_config=config.channels,
        timezone=defaults.timezone,
        unified_session=defaults.unified_session,
        session_ttl_minutes=defaults.session_ttl_minutes,
        dream_config=defaults.dream,
        disabled_skills=defaults.disabled_skills,
        session_manager=session_manager,
        cron_service=cron_service,
        hooks=hooks,
        startup_config=config,
    )


def make_provider(config: Config) -> LLMProvider:
    """Create the configured LLM provider or provider pool from config."""
    defaults = config.agents.defaults
    provider_pool = defaults.provider_pool
    if provider_pool and provider_pool.targets:
        from hahobot.providers.pool_provider import ProviderPoolEntry, ProviderPoolProvider

        entries = [
            ProviderPoolEntry(
                name=target.provider,
                model=target.model,
                provider=_make_single_provider(
                    config,
                    model=target.model or defaults.model,
                    provider_name=target.provider,
                ),
            )
            for target in provider_pool.targets
        ]
        pooled = ProviderPoolProvider(
            entries,
            strategy=provider_pool.strategy,
            default_model=defaults.model,
        )
        pooled.generation = entries[0].provider.generation
        return pooled

    return _make_single_provider(config, model=defaults.model)


def _make_single_provider(
    config: Config,
    *,
    model: str,
    provider_name: str | None = None,
) -> LLMProvider:
    """Create one provider instance from config."""
    from hahobot.providers.base import GenerationSettings
    from hahobot.providers.registry import find_by_name

    resolved_provider_name = provider_name or config.get_provider_name(model)
    spec = find_by_name(resolved_provider_name) if resolved_provider_name else None
    if provider_name and spec is None:
        raise ValueError(f"Unknown provider: {provider_name}")

    if spec is not None:
        p = getattr(config.providers, spec.name, None)
    else:
        p = config.get_provider(model)
    backend = spec.backend if spec else "openai_compat"
    api_base = None
    if p and p.api_base:
        api_base = p.api_base
    elif spec and (spec.is_gateway or spec.is_local) and spec.default_api_base:
        api_base = spec.default_api_base

    if backend == "azure_openai":
        if not p or not p.api_key or not p.api_base:
            raise ValueError("Azure OpenAI requires api_key and api_base in config.")
    elif backend == "openai_compat" and not model.startswith("bedrock/"):
        needs_key = not (p and p.api_key)
        exempt = spec and (spec.is_oauth or spec.is_local or spec.is_direct)
        if needs_key and not exempt:
            target = resolved_provider_name or model
            raise ValueError(
                f"No API key configured for {target!r}. Set it under providers in config."
            )

    if backend == "openai_codex":
        from hahobot.providers.openai_codex_provider import OpenAICodexProvider

        provider = OpenAICodexProvider(default_model=model)
    elif backend == "github_copilot":
        from hahobot.providers.github_copilot_provider import GitHubCopilotProvider

        provider = GitHubCopilotProvider(default_model=model)
    elif backend == "azure_openai":
        from hahobot.providers.azure_openai_provider import AzureOpenAIProvider

        provider = AzureOpenAIProvider(api_key=p.api_key, api_base=p.api_base, default_model=model)
    elif backend == "anthropic":
        from hahobot.providers.anthropic_provider import AnthropicProvider

        provider = AnthropicProvider(
            api_key=p.api_key if p else None,
            api_base=api_base,
            default_model=model,
            extra_headers=p.extra_headers if p else None,
        )
    else:
        from hahobot.providers.openai_compat_provider import OpenAICompatProvider

        provider = OpenAICompatProvider(
            api_key=p.api_key if p else None,
            api_base=api_base,
            default_model=model,
            extra_headers=p.extra_headers if p else None,
            spec=spec,
        )

    defaults = config.agents.defaults
    provider.generation = GenerationSettings(
        temperature=defaults.temperature,
        max_tokens=defaults.max_tokens,
        reasoning_effort=defaults.reasoning_effort,
    )
    return provider
