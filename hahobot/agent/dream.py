"""Scheduled Dream reflection over a persona's memory and history."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.dream_draft import DreamDraft
from hahobot.agent.memory_metadata import format_memory_metadata_summary
from hahobot.agent.memory_store import MemoryStore
from hahobot.agent.runner import AgentRunner, AgentRunSpec
from hahobot.utils.memory_lock import persona_write_lock
from hahobot.utils.prompt_templates import render_template

if TYPE_CHECKING:
    from hahobot.providers.base import LLMProvider


class DreamBatchError(RuntimeError):
    """A stage failed. Keep its summary safe for cron history and chat."""

    def __init__(self, stage: str, reason: str):
        super().__init__(f"{stage}: {reason}")
        self.stage = stage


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

    async def run(self) -> bool:
        """Legacy boolean result: False for no input or failed analysis, True after analysis."""
        try:
            return await self.run_batch()
        except DreamBatchError as exc:
            return exc.stage != "analysis"

    async def run_batch(self) -> bool:
        """Return False for no input, True for success, and raise on failure."""
        with ExitStack() as cleanup:
            with persona_write_lock(self.store.workspace):
                last_cursor = self.store.get_last_dream_cursor()
                entries = self.store.read_unprocessed_history(since_cursor=last_cursor)
                if not entries:
                    return False
                directory = cleanup.enter_context(TemporaryDirectory(prefix="hahobot-dream-"))
                draft = DreamDraft(self.store, Path(directory))
            return await self._reflect(draft, last_cursor, entries)

    async def _reflect(
        self, draft: DreamDraft, last_cursor: int, entries: list[dict[str, Any]]
    ) -> bool:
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
        current_memory = draft.text("memory/MEMORY.md") or "(empty)"
        current_soul = draft.text("SOUL.md") or "(empty)"
        current_user = draft.text("USER.md") or "(empty)"
        current_profile = draft.text("PROFILE.md") or "(empty)"
        current_insights = draft.text("INSIGHTS.md") or "(empty)"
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
        except Exception as exc:
            logger.exception("Dream Phase 1 failed")
            raise DreamBatchError("analysis", type(exc).__name__) from exc
        finish = getattr(phase1_response, "finish_reason", None)
        if finish in ("error", "length", "content_filter"):
            logger.warning("Dream analysis incomplete ({})", finish)
            raise DreamBatchError("analysis", finish)

        # Phase 2: Delegate to AgentRunner with read_file / edit_file / write_file
        phase2_prompt = f"## Analysis Result\n{analysis}\n\n{file_context}"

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
                    tools=draft.tools,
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
        except Exception as exc:
            logger.exception("Dream Phase 2 failed")
            raise DreamBatchError("editing", type(exc).__name__) from exc

        if result.stop_reason != "completed":
            logger.warning("Dream incomplete ({}): discarded draft for retry", result.stop_reason)
            raise DreamBatchError("editing", result.stop_reason)

        try:
            draft.publish(last_cursor, batch)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("Dream could not publish batch: {}", exc)
            raise DreamBatchError("publication", type(exc).__name__) from exc

        logger.info("Dream batch complete through cursor {}", batch[-1]["cursor"])
        try:
            self.store.compact_history()
        except OSError as exc:
            logger.warning("Dream batch saved; history compaction failed: {}", exc)
            raise DreamBatchError("post-publication compaction", type(exc).__name__) from exc
        return True
