"""Subagent manager for background task execution."""

import asyncio
import json
import uuid
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger

from hahobot.agent.hook import AgentHook, AgentHookContext
from hahobot.agent.runner import AgentRunner, AgentRunSpec
from hahobot.agent.skills import BUILTIN_SKILLS_DIR
from hahobot.agent.tools.exec_approval import ExecApprovalContext, ExecApprovalStore
from hahobot.agent.tools.filesystem import EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from hahobot.agent.tools.notebook import NotebookEditTool
from hahobot.agent.tools.policy import RuntimeToolPolicy
from hahobot.agent.tools.registry import ToolRegistry
from hahobot.agent.tools.search import GlobTool, GrepTool
from hahobot.agent.tools.shell import ExecTool
from hahobot.agent.tools.web import WebFetchTool, WebSearchTool
from hahobot.bus.events import InboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import ExecToolConfig
from hahobot.providers.base import LLMProvider
from hahobot.session.workspace import WorkspaceGate
from hahobot.utils.prompt_templates import render_template


class _SubagentHook(AgentHook):
    """Logging hook + admin injection drain for subagent execution."""

    _INJECTION_PREFIX = "[admin-injection] "

    def __init__(
        self,
        task_id: str,
        injection_pop: "Callable[[str], list[str]] | None" = None,
    ) -> None:
        self._task_id = task_id
        self._injection_pop = injection_pop

    async def before_iteration(self, context: AgentHookContext) -> None:
        if self._injection_pop is None:
            return
        pending = self._injection_pop(self._task_id)
        if not pending:
            return
        for body in pending:
            context.messages.append(
                {
                    "role": "system",
                    "content": f"{self._INJECTION_PREFIX}{body}",
                }
            )
            logger.info(
                "Subagent [{}] received admin injection ({} chars)",
                self._task_id,
                len(body),
            )

    async def before_execute_tools(self, context: AgentHookContext) -> None:
        for tool_call in context.tool_calls:
            args_str = json.dumps(tool_call.arguments, ensure_ascii=False)
            logger.debug(
                "Subagent [{}] executing: {} with arguments: {}",
                self._task_id,
                tool_call.name,
                args_str,
            )


class SubagentManager:
    """Manages background subagent execution."""

    def __init__(
        self,
        provider: LLMProvider,
        workspace: Path,
        bus: MessageBus,
        max_tool_result_chars: int,
        model: str | None = None,
        brave_api_key: str | None = None,
        web_proxy: str | None = None,
        web_enabled: bool = True,
        web_search_provider: str = "brave",
        web_search_base_url: str | None = None,
        web_search_max_results: int = 5,
        exec_config: "ExecToolConfig | None" = None,
        restrict_to_workspace: bool = False,
        disabled_skills: list[str] | None = None,
        model_roles: dict[str, str] | None = None,
        approval_store: ExecApprovalStore | None = None,
    ):
        from hahobot.config.schema import ExecToolConfig

        self.provider = provider
        self.workspace = workspace
        self.bus = bus
        self.model = model or provider.get_default_model()
        self.max_tool_result_chars = max_tool_result_chars
        self.brave_api_key = brave_api_key
        self.web_proxy = web_proxy
        self.web_enabled = web_enabled
        self.web_search_provider = web_search_provider
        self.web_search_base_url = web_search_base_url
        self.web_search_max_results = web_search_max_results
        self.exec_config = exec_config or ExecToolConfig()
        self.restrict_to_workspace = restrict_to_workspace
        self.disabled_skills = set(disabled_skills or [])
        self.model_roles = dict(model_roles or {})
        self.approval_store = approval_store or ExecApprovalStore()
        self.runner = AgentRunner(provider)
        self.workspace_gate: WorkspaceGate | None = None
        self.record_result: Callable[[InboundMessage], None] | None = None
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._session_tasks: dict[str, set[str]] = {}  # session_key -> {task_id, ...}
        self._task_meta: dict[str, dict[str, str]] = {}
        self._injections: dict[str, list[str]] = {}
        self._exec_tools: weakref.WeakSet[ExecTool] = weakref.WeakSet()

    def apply_runtime_config(
        self,
        *,
        workspace: Path,
        model: str,
        brave_api_key: str | None,
        web_proxy: str | None,
        web_enabled: bool,
        web_search_provider: str,
        web_search_base_url: str | None,
        web_search_max_results: int,
        exec_config: ExecToolConfig,
        restrict_to_workspace: bool,
        disabled_skills: list[str],
        model_roles: dict[str, str] | None = None,
    ) -> None:
        """Update runtime-configurable settings for future subagent tasks."""
        self.workspace = workspace
        self.model = model
        self.brave_api_key = brave_api_key
        self.web_proxy = web_proxy
        self.web_enabled = web_enabled
        self.web_search_provider = web_search_provider
        self.web_search_base_url = web_search_base_url
        self.web_search_max_results = web_search_max_results
        self.exec_config = exec_config
        self.restrict_to_workspace = restrict_to_workspace
        self.disabled_skills = set(disabled_skills)
        self.model_roles = dict(model_roles or {})
        for tool in list(self._exec_tools):
            tool.working_dir = str(workspace)
            tool.timeout = exec_config.timeout
            tool.restrict_to_workspace = restrict_to_workspace
            tool.sandbox = exec_config.sandbox
            tool.path_append = exec_config.path_append
            tool.allowed_env_keys = list(exec_config.allowed_env_keys)
            tool.confirmation_mode = exec_config.confirmation_mode

    def resolve_model(self, hint: str | None) -> tuple[str, str | None]:
        """Resolve a spawn-time model hint into a concrete model identifier.

        Returns ``(model, source)`` where ``source`` is ``"role"`` when the hint
        matched a configured role, ``"literal"`` when the hint already looked
        like a provider-qualified model identifier, ``None`` when no hint was
        supplied, or ``"fallback"`` when the hint was non-empty but matched
        nothing recognized.
        """
        if not hint or not hint.strip():
            return self.model, None
        cleaned = hint.strip()
        if cleaned in self.model_roles:
            return self.model_roles[cleaned], "role"
        if "/" in cleaned and " " not in cleaned:
            return cleaned, "literal"
        logger.warning(
            "Subagent model hint {!r} did not match any role and is not a "
            "provider/model literal; falling back to default model {!r}",
            cleaned,
            self.model,
        )
        return self.model, "fallback"

    async def spawn(
        self,
        task: str,
        label: str | None = None,
        mode: str = "implement",
        origin_channel: str = "cli",
        origin_chat_id: str = "direct",
        session_key: str | None = None,
        sender_id: str = "user",
        model: str | None = None,
    ) -> str:
        """Spawn a subagent to execute a task in the background."""
        task_id = str(uuid.uuid4())[:8]
        display_label = label or task[:30] + ("..." if len(task) > 30 else "")
        normalized_mode = self._normalize_mode(mode)
        effective_session_key = session_key or f"{origin_channel}:{origin_chat_id}"
        approval_context = self.approval_store.current_context()
        if (
            approval_context is None
            or approval_context.session_key != effective_session_key
            or approval_context.sender_id != sender_id
            or approval_context.channel != origin_channel
            or approval_context.chat_id != origin_chat_id
        ):
            approval_context = self.approval_store.make_context(
                session_key=effective_session_key,
                sender_id=sender_id,
                channel=origin_channel,
                chat_id=origin_chat_id,
            )
        origin = {
            "channel": origin_channel,
            "chat_id": origin_chat_id,
            "session_key": effective_session_key,
            "sender_id": sender_id,
            "approval_context": approval_context,
        }
        resolved_model, model_source = self.resolve_model(model)
        self._task_meta[task_id] = {
            "task_id": task_id,
            "label": display_label,
            "mode": normalized_mode,
            "origin_channel": origin_channel,
            "origin_chat_id": origin_chat_id,
            "session_key": effective_session_key,
            "sender_id": sender_id,
            "model": resolved_model,
            "model_source": model_source or "default",
        }

        create_task = (
            self.workspace_gate.spawn if self.workspace_gate is not None else asyncio.create_task
        )
        bg_task = create_task(
            self._run_subagent(
                task_id,
                task,
                display_label,
                normalized_mode,
                origin,
                resolved_model,
            )
        )
        self._running_tasks[task_id] = bg_task
        if effective_session_key:
            self._session_tasks.setdefault(effective_session_key, set()).add(task_id)

        def _cleanup(_: asyncio.Task) -> None:
            self._running_tasks.pop(task_id, None)
            self._task_meta.pop(task_id, None)
            self._injections.pop(task_id, None)
            if effective_session_key and (ids := self._session_tasks.get(effective_session_key)):
                ids.discard(task_id)
                if not ids:
                    del self._session_tasks[effective_session_key]

        bg_task.add_done_callback(_cleanup)

        model_label = f" model={resolved_model}" if model_source else ""
        logger.info(
            "Spawned subagent [{}] [{}]{}: {}",
            task_id,
            normalized_mode,
            model_label,
            display_label,
        )
        return (
            f"Subagent [{display_label}] started in {normalized_mode} mode (id: {task_id}). "
            "I'll notify you when it completes."
        )

    async def _run_subagent(
        self,
        task_id: str,
        task: str,
        label: str,
        mode: str,
        origin: dict[str, Any],
        model: str | None = None,
    ) -> None:
        """Execute the subagent task and announce the result."""
        effective_model = model or self.model
        logger.info(
            "Subagent [{}] starting task [{} model={}]: {}",
            task_id,
            mode,
            effective_model,
            label,
        )

        try:
            tools = self._build_tools_for_mode(mode, origin=origin)
            system_prompt = self._build_subagent_prompt(mode, task)
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": task},
            ]

            result = await self.runner.run(
                AgentRunSpec(
                    initial_messages=messages,
                    tools=tools,
                    model=effective_model,
                    max_iterations=15,
                    max_tool_result_chars=self.max_tool_result_chars,
                    hook=_SubagentHook(task_id, injection_pop=self._pop_injections),
                    max_iterations_message="Task completed but no final response was generated.",
                    error_message=None,
                    fail_on_tool_error=True,
                )
            )
            if result.stop_reason == "tool_error":
                await self._announce_result(
                    task_id,
                    label,
                    task,
                    self._format_partial_progress(result),
                    origin,
                    "error",
                )
                return
            if result.stop_reason in {"error", "content_filter"}:
                await self._announce_result(
                    task_id,
                    label,
                    task,
                    result.error or "Error: subagent execution failed.",
                    origin,
                    "error",
                )
                return
            final_result = (
                result.final_content or "Task completed but no final response was generated."
            )

            logger.info("Subagent [{}] completed successfully", task_id)
            await self._announce_result(task_id, label, task, final_result, origin, "ok")

        except Exception as e:
            error_msg = f"Error: {str(e)}"
            logger.error("Subagent [{}] failed: {}", task_id, e)
            await self._announce_result(task_id, label, task, error_msg, origin, "error")

    async def _announce_result(
        self,
        task_id: str,
        label: str,
        task: str,
        result: str,
        origin: dict[str, Any],
        status: str,
    ) -> None:
        """Announce the subagent result to the main agent via the message bus."""
        context = origin.get("approval_context")
        if isinstance(context, ExecApprovalContext) and not self.approval_store.context_is_current(
            context
        ):
            return
        status_text = "completed successfully" if status == "ok" else "failed"

        announce_content = render_template(
            "agent/subagent_announce.md",
            label=label,
            status_text=status_text,
            task=task,
            result=result,
        )

        # Inject as system message to trigger main agent
        msg = InboundMessage(
            channel="system",
            sender_id="subagent",
            chat_id=f"{origin['channel']}:{origin['chat_id']}",
            content=announce_content,
            metadata={
                "injected_event": "subagent_result",
                "subagent_task_id": task_id,
                "subagent_status": status,
                "subagent_label": label,
                "origin_sender_id": origin.get("sender_id") or "user",
            },
        )

        if isinstance(context, ExecApprovalContext):
            # Delivery stays on the original channel/chat. Transcript ownership can
            # differ (a thread, temporary conversation, or unified session).
            msg.metadata["_subagent_session_key"] = context.session_key
            msg.metadata["_subagent_generation"] = context.generation
        if self.record_result is not None:
            self.record_result(msg)
            if self.workspace_gate is not None and not self.bus.inbound.can_accept(msg):
                # The durable result remains in A. Never hold its workspace lease
                # while an SDK without an inbound consumer is trying to switch.
                queued = asyncio.create_task(self.bus.publish_inbound(msg))
                switch = asyncio.create_task(self.workspace_gate.wait_for_switch())
                try:
                    await asyncio.wait((queued, switch), return_when=asyncio.FIRST_COMPLETED)
                    if queued.done():
                        await queued
                finally:
                    queued.cancel()
                    switch.cancel()
                    await asyncio.gather(queued, switch, return_exceptions=True)
                return
        await self.bus.publish_inbound(msg)
        logger.debug(
            "Subagent [{}] announced result to {}:{}", task_id, origin["channel"], origin["chat_id"]
        )

    @staticmethod
    def _format_partial_progress(result) -> str:
        completed = [e for e in result.tool_events if e["status"] == "ok"]
        failure = next((e for e in reversed(result.tool_events) if e["status"] == "error"), None)
        lines: list[str] = []
        if completed:
            lines.append("Completed steps:")
            for event in completed[-3:]:
                lines.append(f"- {event['name']}: {event['detail']}")
        if failure:
            if lines:
                lines.append("")
            lines.append("Failure:")
            lines.append(f"- {failure['name']}: {failure['detail']}")
        if result.error and not failure:
            if lines:
                lines.append("")
            lines.append("Failure:")
            lines.append(f"- {result.error}")
        return "\n".join(lines) or (result.error or "Error: subagent execution failed.")

    @staticmethod
    def _normalize_mode(mode: str | None) -> str:
        normalized = (mode or "implement").strip().lower()
        if normalized in {"explore", "verify"}:
            return normalized
        return "implement"

    def _build_tools_for_mode(
        self,
        mode: str,
        *,
        origin: dict[str, Any] | None = None,
    ) -> ToolRegistry:
        """Build one subagent tool registry for the selected mode."""
        tools = ToolRegistry()
        from hahobot.config.schema import ImageGenConfig, WebSearchConfig, WebToolsConfig

        policy = RuntimeToolPolicy(
            workspace=self.workspace,
            restrict_to_workspace=self.restrict_to_workspace,
            web_config=WebToolsConfig(
                enable=self.web_enabled,
                proxy=self.web_proxy,
                search=WebSearchConfig(
                    provider=self.web_search_provider,
                    api_key=self.brave_api_key or "",
                    base_url=self.web_search_base_url or "",
                    max_results=self.web_search_max_results,
                ),
            ),
            exec_config=self.exec_config,
            image_gen_config=ImageGenConfig(),
            builtin_read_dirs=(BUILTIN_SKILLS_DIR,),
        )
        scope = policy.workspace_scope()
        allowed_dir = scope.allowed_dir
        extra_read = list(scope.extra_read_dirs) if scope.extra_read_dirs else None

        tools.register(
            ReadFileTool(
                workspace=self.workspace,
                allowed_dir=allowed_dir,
                extra_allowed_dirs=extra_read,
            )
        )
        tools.register(ListDirTool(workspace=self.workspace, allowed_dir=allowed_dir))
        tools.register(GlobTool(workspace=self.workspace, allowed_dir=allowed_dir))
        tools.register(GrepTool(workspace=self.workspace, allowed_dir=allowed_dir))

        if mode == "implement":
            tools.register(WriteFileTool(workspace=self.workspace, allowed_dir=allowed_dir))
            tools.register(EditFileTool(workspace=self.workspace, allowed_dir=allowed_dir))
            tools.register(NotebookEditTool(workspace=self.workspace, allowed_dir=allowed_dir))

        if mode in {"implement", "verify"} and policy.exec().enabled:
            exec_tool = ExecTool(
                working_dir=str(self.workspace),
                timeout=self.exec_config.timeout,
                restrict_to_workspace=self.restrict_to_workspace,
                sandbox=self.exec_config.sandbox,
                path_append=self.exec_config.path_append,
                allowed_env_keys=self.exec_config.allowed_env_keys,
                confirmation_mode=self.exec_config.confirmation_mode,
                approval_store=self.approval_store,
            )
            if origin is not None:
                origin_channel = origin.get("channel") or "cli"
                origin_chat_id = origin.get("chat_id") or "direct"
                approval_context = origin.get("approval_context")
                if isinstance(approval_context, ExecApprovalContext):
                    exec_tool.bind_approval_context(approval_context)
                else:
                    exec_tool.set_context(
                        origin_channel,
                        origin_chat_id,
                        origin.get("session_key") or f"{origin_channel}:{origin_chat_id}",
                        origin.get("sender_id") or "user",
                        refresh=True,
                    )
            self._exec_tools.add(exec_tool)
            tools.register(exec_tool)

        if policy.web().enabled:
            tools.register(
                WebSearchTool(
                    provider=self.web_search_provider,
                    api_key=self.brave_api_key,
                    base_url=self.web_search_base_url,
                    max_results=self.web_search_max_results,
                    proxy=self.web_proxy,
                )
            )
            tools.register(WebFetchTool(proxy=self.web_proxy))

        return tools

    def _build_subagent_prompt(self, mode: str, task: str = "") -> str:
        """Build a focused system prompt for the subagent."""
        from hahobot.agent.context import ContextBuilder
        from hahobot.agent.skills import SkillsLoader

        time_ctx = ContextBuilder._build_runtime_context(None, None)
        skills_summary = SkillsLoader(
            self.workspace,
            disabled_skills=set(self.disabled_skills),
        ).build_skills_summary(query=task)
        return render_template(
            "agent/subagent_system.md",
            time_ctx=time_ctx,
            mode=mode,
            workspace=str(self.workspace),
            skills_summary=skills_summary or "",
        )

    def inject_message(self, task_id: str, content: str) -> bool:
        """Queue an admin-authored system message for *task_id*.

        Drained by ``_SubagentHook.before_iteration`` so the next LLM call
        sees the new message. Returns False when the task is unknown or no
        longer running (cleanup may race the request).
        """
        body = (content or "").strip()
        if not body:
            return False
        if task_id not in self._running_tasks:
            return False
        self._injections.setdefault(task_id, []).append(body)
        return True

    def _pop_injections(self, task_id: str) -> list[str]:
        return self._injections.pop(task_id, [])

    def pending_injections(self, task_id: str) -> int:
        """Return how many injections are queued for *task_id* (for tests / UI)."""
        return len(self._injections.get(task_id, []))

    async def cancel_task(self, task_id: str) -> bool:
        """Cancel a single in-flight subagent task. Returns False if not running."""
        bg = self._running_tasks.get(task_id)
        if bg is None or bg.done():
            return False
        bg.cancel()
        try:
            await bg
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        return True

    async def cancel_by_session(self, session_key: str) -> int:
        """Cancel all subagents for the given session. Returns count cancelled."""
        tasks = [
            self._running_tasks[tid]
            for tid in self._session_tasks.get(session_key, [])
            if tid in self._running_tasks and not self._running_tasks[tid].done()
        ]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    def get_running_count(self) -> int:
        """Return the number of currently running subagents."""
        return len(self._running_tasks)

    def running_tasks_snapshot(self, session_key: str | None = None) -> list[dict[str, str]]:
        """Return a stable snapshot of currently running subagent tasks."""
        snapshot: list[dict[str, str]] = []
        for task_id, task in self._running_tasks.items():
            if task.done():
                continue
            meta = dict(self._task_meta.get(task_id) or {})
            meta.setdefault("task_id", task_id)
            if session_key and meta.get("session_key") != session_key:
                continue
            snapshot.append(meta)
        return sorted(snapshot, key=lambda item: item.get("task_id", ""))
