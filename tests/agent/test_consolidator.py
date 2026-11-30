"""Tests for the lightweight Consolidator — append-only to HISTORY.md."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from hahobot.agent.memory import Consolidator, MemoryStore


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path)


@pytest.fixture
def mock_provider():
    p = MagicMock()
    p.chat_with_retry = AsyncMock()
    return p


@pytest.fixture
def consolidator(store, mock_provider):
    sessions = MagicMock()
    sessions.save = MagicMock()
    return Consolidator(
        store=store,
        provider=mock_provider,
        model="test-model",
        sessions=sessions,
        context_window_tokens=1000,
        build_messages=MagicMock(return_value=[]),
        get_tool_definitions=MagicMock(return_value=[]),
        max_completion_tokens=100,
    )


class TestConsolidatorSummarize:
    async def test_summarize_appends_to_history(self, consolidator, mock_provider, store):
        """Consolidator should call LLM to summarize, then append to HISTORY.md."""
        mock_provider.chat_with_retry.return_value = MagicMock(
            content="User fixed a bug in the auth module."
        )
        messages = [
            {"role": "user", "content": "fix the auth bug"},
            {"role": "assistant", "content": "Done, fixed the race condition."},
        ]
        result = await consolidator.archive(messages)
        assert result is True
        entries = store.read_unprocessed_history(since_cursor=0)
        assert len(entries) == 1

    async def test_summarize_raw_dumps_on_llm_failure(self, consolidator, mock_provider, store):
        """On LLM failure, raw-dump messages to HISTORY.md."""
        mock_provider.chat_with_retry.side_effect = Exception("API error")
        messages = [{"role": "user", "content": "hello"}]
        result = await consolidator.archive(messages)
        assert result is True  # always succeeds
        entries = store.read_unprocessed_history(since_cursor=0)
        assert len(entries) == 1
        assert "[RAW]" in entries[0]["content"]

    async def test_summarize_skips_empty_messages(self, consolidator):
        result = await consolidator.archive([])
        assert result is False


class TestConsolidatorTokenBudget:
    async def test_prompt_below_threshold_does_not_consolidate(self, consolidator):
        """No consolidation when tokens are within budget."""
        session = MagicMock()
        session.last_consolidated = 0
        session.messages = [{"role": "user", "content": "hi"}]
        session.key = "test:key"
        consolidator.sessions.get_or_create.return_value = session
        consolidator.estimate_session_prompt_tokens = MagicMock(return_value=(100, "tiktoken"))
        consolidator.archive = AsyncMock(return_value=True)
        await consolidator.maybe_consolidate_by_tokens(session)
        consolidator.archive.assert_not_called()


async def test_archive_retries_and_raw_fallback_belong_to_one_batch(
    consolidator, mock_provider, store
):
    """A's exhausted batch must reach disk even when B succeeds between every attempt."""
    import asyncio
    import json

    from hahobot.providers.base import LLMResponse, ToolCallRequest
    from hahobot.session.manager import Session

    failing = Session(key="cli:a")
    failing.add_message("user", "unlucky batch")
    successful = Session(key="cli:b")
    successful.add_message("user", "successful batch")
    attempts = asyncio.Queue()
    resume = asyncio.Event()
    failure_count = 0

    async def chat(*, messages, **kwargs):
        nonlocal failure_count
        if "unlucky batch" in messages[-1]["content"]:
            failure_count += 1
            attempts.put_nowait(failure_count)
            await resume.wait()
            resume.clear()
            return LLMResponse(content="no summary", tool_calls=[])
        return LLMResponse(
            content=None,
            tool_calls=[
                ToolCallRequest(
                    id="ok", name="save_memory", arguments={"history_entry": "B summary"}
                )
            ],
        )

    mock_provider.chat_with_retry = AsyncMock(side_effect=chat)
    async with asyncio.timeout(3):
        task = asyncio.create_task(consolidator.archive_messages(failing, failing.messages))
        for attempt in (1, 2, 3):
            assert await attempts.get() == attempt
            successful.add_message("user", f"new B input {attempt}")
            assert await consolidator.archive_messages(successful, successful.messages[-1:])
            resume.set()
        assert await task

    entries = store.read_unprocessed_history(since_cursor=0)
    assert [e["content"] for e in entries[:-1]] == ["B summary"] * 3
    assert "[RAW]" in entries[-1]["content"] and "unlucky batch" in entries[-1]["content"]
    archive = consolidator._get_archive_store(failing)
    records = [json.loads(row) for row in archive._index_path.read_text().splitlines()]
    assert [r["sessionKey"] for r in records] == ["cli:b", "cli:b", "cli:b", "cli:a"]
    assert records[-1]["rawArchive"] is True
