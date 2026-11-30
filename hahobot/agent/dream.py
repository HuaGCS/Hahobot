"""Scheduled Dream reflection over a persona's memory and history."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.memory_metadata import format_memory_metadata_summary
from hahobot.agent.memory_store import MemoryStore
from hahobot.agent.runner import AgentRunner, AgentRunSpec
from hahobot.agent.tools.registry import ToolRegistry
from hahobot.utils.prompt_templates import render_template

if TYPE_CHECKING:
    from hahobot.providers.base import LLMProvider


class Dream:
    """Two-phase memory processor: analyze history.jsonl, then update files via AgentRunner.

    Phase 1 produces an analysis summary (plain LLM call).
    Phase 2 delegates to AgentRunner with read_file / edit_file / write_file
    tools so the LLM can make targeted, incremental edits and create optional
    profile / insight layers without replacing entire files.
    """

    def __init__(
        self,
        store: MemoryStore,
        provider: LLMProvider,
        model: str,
        max_batch_size: int = 20,
        max_iterations: int = 10,
        max_tool_result_chars: int = 16_000,
    ):
        self.store = store
        self.provider = provider
        self.model = model
        self.max_batch_size = max_batch_size
        self.max_iterations = max_iterations
        self.max_tool_result_chars = max_tool_result_chars
        self._runner = AgentRunner(provider)
        self._tools = self._build_tools()

    def for_store(self, store: MemoryStore) -> Dream:
        """Bind a run to its persona workspace and a snapshot of the current settings."""
        return Dream(
            store,
            self.provider,
            self.model,
            self.max_batch_size,
            self.max_iterations,
            self.max_tool_result_chars,
        )

    # -- tool registry -------------------------------------------------------

    def _build_tools(self) -> ToolRegistry:
        """Build a minimal tool registry for the Dream agent."""
        from hahobot.agent.tools.filesystem import EditFileTool, ReadFileTool, WriteFileTool

        tools = ToolRegistry()
        workspace = self.store.workspace
        tools.register(ReadFileTool(workspace=workspace, allowed_dir=workspace))
        tools.register(EditFileTool(workspace=workspace, allowed_dir=workspace))
        tools.register(WriteFileTool(workspace=workspace, allowed_dir=workspace))
        return tools

    # -- main entry ----------------------------------------------------------

    async def run(self) -> bool:
        """Process unprocessed history entries. Returns True if work was done."""
        last_cursor = self.store.get_last_dream_cursor()
        entries = self.store.read_unprocessed_history(since_cursor=last_cursor)
        if not entries:
            return False

        batch = entries[: self.max_batch_size]
        logger.info(
            "Dream: processing {} entries (cursor {}→{}), batch={}",
            len(entries),
            last_cursor,
            batch[-1]["cursor"],
            len(batch),
        )

        # Build history text for LLM
        history_text = "\n".join(f"[{e['timestamp']}] {e['content']}" for e in batch)

        # Current file contents
        current_date = datetime.now().strftime("%Y-%m-%d")
        current_memory = self.store.read_memory() or "(empty)"
        current_soul = self.store.read_soul() or "(empty)"
        current_user = self.store.read_user() or "(empty)"
        current_profile = self.store.read_profile() or "(empty)"
        current_insights = self.store.read_insights() or "(empty)"
        profile_metadata = format_memory_metadata_summary(
            "" if current_profile == "(empty)" else current_profile
        )
        insights_metadata = format_memory_metadata_summary(
            "" if current_insights == "(empty)" else current_insights
        )
        file_context = (
            f"## Current Date\n{current_date}\n\n"
            f"## Current MEMORY.md ({len(current_memory)} chars)\n{current_memory}\n\n"
            f"## Current SOUL.md ({len(current_soul)} chars)\n{current_soul}\n\n"
            f"## Current USER.md ({len(current_user)} chars)\n{current_user}\n\n"
            f"## Current PROFILE.md ({len(current_profile)} chars)\n{current_profile}\n\n"
            f"## PROFILE.md Metadata Summary\n{profile_metadata}\n\n"
            f"## Current INSIGHTS.md ({len(current_insights)} chars)\n{current_insights}\n\n"
            f"## INSIGHTS.md Metadata Summary\n{insights_metadata}"
        )

        # Phase 1: Analyze
        phase1_prompt = f"## Conversation History\n{history_text}\n\n{file_context}"

        try:
            phase1_response = await self.provider.chat_with_retry(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": render_template("agent/dream_phase1.md", strip=True),
                    },
                    {"role": "user", "content": phase1_prompt},
                ],
                tools=None,
                tool_choice=None,
            )
            analysis = phase1_response.content or ""
            logger.debug("Dream Phase 1 analysis ({} chars): {}", len(analysis), analysis[:500])
        except Exception:
            logger.exception("Dream Phase 1 failed")
            return False

        # Phase 2: Delegate to AgentRunner with read_file / edit_file / write_file
        phase2_prompt = f"## Analysis Result\n{analysis}\n\n{file_context}"

        tools = self._tools
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": render_template("agent/dream_phase2.md", strip=True),
            },
            {"role": "user", "content": phase2_prompt},
        ]

        try:
            result = await self._runner.run(
                AgentRunSpec(
                    initial_messages=messages,
                    tools=tools,
                    model=self.model,
                    max_iterations=self.max_iterations,
                    max_tool_result_chars=self.max_tool_result_chars,
                    fail_on_tool_error=False,
                )
            )
            logger.debug(
                "Dream Phase 2 complete: stop_reason={}, tool_events={}",
                result.stop_reason,
                len(result.tool_events),
            )
            for ev in result.tool_events or []:
                logger.info(
                    "Dream tool_event: name={}, status={}, detail={}",
                    ev.get("name"),
                    ev.get("status"),
                    ev.get("detail", "")[:200],
                )
        except Exception:
            logger.exception("Dream Phase 2 failed")
            result = None

        # Build changelog from tool events
        changelog: list[str] = []
        if result and result.tool_events:
            for event in result.tool_events:
                if event["status"] == "ok":
                    changelog.append(f"{event['name']}: {event['detail']}")

        new_cursor = batch[-1]["cursor"]
        if result and result.stop_reason == "completed":
            # Only acknowledge a batch once Phase 2 completed. An exception or
            # iteration limit may have left the memory edits incomplete; keeping
            # the cursor in place makes the same history retryable next run.
            self.store.set_last_dream_cursor(new_cursor)
            self.store.compact_history()
            logger.info(
                "Dream done: {} change(s), cursor advanced to {}",
                len(changelog),
                new_cursor,
            )
        else:
            reason = result.stop_reason if result else "exception"
            logger.warning(
                "Dream incomplete ({}): cursor remains at {} for retry",
                reason,
                last_cursor,
            )

        # Git auto-commit only acknowledges completed batches with actual changes.
        if (
            result
            and result.stop_reason == "completed"
            and changelog
            and self.store.git.is_initialized()
        ):
            ts = batch[-1]["timestamp"]
            sha = self.store.git.auto_commit(f"dream: {ts}, {len(changelog)} change(s)")
            if sha:
                logger.info("Dream commit: {}", sha)

        return True
