"""Group turns must not read the private persona through an alternate memory owner."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.agent.history_archive import HistoryArchiveStore
from hahobot.agent.loop import AgentLoop
from hahobot.agent.memory_backends.sqlite_backend import SQLiteUserMemoryBackend
from hahobot.agent.memory_models import MemoryScope
from hahobot.agent.memory_router import MemoryRouter
from hahobot.agent.tools.context import bind_tool_context, group_memory_session, tool_context_scope
from hahobot.agent.tools.filesystem import ReadFileTool, WriteFileTool
from hahobot.agent.tools.history import HistoryExpandTool, HistorySearchTool, HistoryTimelineTool
from hahobot.agent.tools.search import GlobTool, GrepTool
from hahobot.bus.events import InboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.providers.base import LLMResponse


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
async def test_group_history_tools_only_serve_their_bound_session(tmp_path, backend):
    store = HistoryArchiveStore(tmp_path, index_backend=backend)

    def seed(key, fact):
        return store.write_archive(
            session_key=key,
            messages=[{"role": "user", "content": fact}],
            history_entry=fact,
            source="test",
        )

    own = seed("matrix:room", "event in room")
    private = seed("cli:direct", "event in private")
    store.rebuild_sqlite_index()
    search, timeline, expand = (
        tool(tmp_path, index_backend=backend)
        for tool in (HistorySearchTool, HistoryTimelineTool, HistoryExpandTool)
    )
    with tool_context_scope():
        bind_tool_context(group_memory_session, "matrix:room")
        assert "event in room" in await search.execute(query="event")
        assert "private" not in await search.execute(query="event")
        assert (await search.execute(query="event", sessionKey="cli:direct")).startswith("Error")
        assert (await timeline.execute(anchor=private)).startswith("Error")
        assert "event in private" not in await timeline.execute(query="event")
        assert "event in room" in await expand.execute(id=own)
        assert (await expand.execute(id=private)).startswith("Error")
    assert "event in private" in await expand.execute(id=private)


async def test_group_file_tools_and_grep_worker_exclude_private_stores(tmp_path):
    child = tmp_path / "personas/alice/memory"
    child.mkdir(parents=True)
    secret = child / "MEMORY.md"
    secret.write_text("needle: private")
    (tmp_path / "SOUL.md").write_text("needle: public")
    alias = tmp_path / "link.md"
    alias.symlink_to(secret)
    with tool_context_scope():
        bind_tool_context(group_memory_session, "matrix:room")
        for path in (alias, secret):
            assert (await ReadFileTool(workspace=tmp_path).execute(path=str(path))).startswith(
                "Error:"
            )
            assert (
                await WriteFileTool(workspace=tmp_path).execute(path=str(path), content="changed")
            ).startswith("Error:")
        assert "MEMORY.md" not in await GlobTool(workspace=tmp_path).execute(pattern="**/*.md")
        result = await GrepTool(workspace=tmp_path).execute(pattern="needle", output_mode="content")
        assert "needle: public" in result and "needle: private" not in result
        assert secret.read_text() == "needle: private"


async def test_group_turn_omits_memorix_and_group_summary_excludes_private_memory(tmp_path):
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.chat_with_retry = AsyncMock(
        return_value=LLMResponse(content="ok", finish_reason="stop")
    )
    provider.chat_stream_with_retry = None
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path)
    loop.context.memory.write_memory("private marker")
    loop._maybe_start_memorix_session = AsyncMock(return_value="private Memorix")
    private_tool = MagicMock()
    private_tool.name = "mcp_custom_memorix_search"
    loop.tools.register(private_tool)
    msg = InboundMessage(
        "telegram", "sender", "-123", "group question", metadata={"is_group": True}
    )
    await loop._process_message(msg)
    loop._maybe_start_memorix_session.assert_not_awaited()
    request = provider.chat_with_retry.await_args.kwargs
    assert "private marker" not in str(request["messages"])
    assert "private Memorix" not in str(request["messages"])
    assert all(defn["function"]["name"] != private_tool.name for defn in request["tools"])
    session = loop.sessions.get_or_create(msg.session_key)
    used = []
    original = loop.context.memory.summarize

    async def summarize(*args, **kwargs):
        used.append(kwargs)
        return await original(*args, **kwargs)

    store = loop.memory_consolidator._get_store(session)
    with patch.object(store, "summarize", side_effect=summarize):
        assert await loop.memory_consolidator.archive_unconsolidated(session)
    assert used and all(k == {"include_private_memory": False} for k in used)
    assert "private marker" not in str(provider.chat_with_retry.await_args.kwargs["messages"])


async def test_group_flush_skips_shadow_backend(tmp_path):
    backend = AsyncMock()
    router = MemoryRouter(backend, shadow_backends=[backend])
    scope = MemoryScope(
        tmp_path, "group:room", "group", "room", None, "default", "en", audience="group"
    )
    await router.flush_session(scope)
    backend.flush_session.assert_not_awaited()


def test_sqlite_receipt_previews_only_chars_provided_to_model():
    backend = SQLiteUserMemoryBackend(max_fragment_chars=10, max_context_chars=200)
    block, items = backend._format_block_with_items(
        [
            {
                "id": "fact",
                "fragment": "1234567-hidden text",
                "tag": "project",
                "src": "turn",
                "ts": "2026",
            },
        ]
    )
    assert "hidden" not in block
    assert [item.preview for item in items] == ["1234567..."]


def test_group_voice_profile_uses_identity_without_private_relationship(tmp_path):
    from hahobot.agent.voice_reply import VoiceReplyHandler

    (tmp_path / "USER.md").write_text("private relationship guidance")
    (tmp_path / "SOUL.md").write_text("shared tone")
    voice = VoiceReplyHandler(workspace=tmp_path, channels_config=None, provider=MagicMock())
    with tool_context_scope():
        bind_tool_context(group_memory_session, "telegram:-123")
        instructions = voice.profile("default").instructions
        assert "shared tone" in instructions and "private relationship" not in instructions
    assert "private relationship" in voice.profile("default").instructions


async def test_prepared_but_unsent_recall_does_not_replace_previous_receipt(tmp_path):
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.chat_with_retry = AsyncMock(
        return_value=LLMResponse(content="ok", finish_reason="stop")
    )
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path)
    session = loop.sessions.get_or_create("cli:direct")
    previous = {"items": [{"id": "previous"}]}
    session.metadata["last_memory_recall"] = previous
    loop.sessions.save(session)
    loop.context.memory.write_memory("newly retrieved fact")
    with patch.object(loop, "_build_turn_messages", side_effect=RuntimeError("prompt failed")):
        with pytest.raises(RuntimeError, match="prompt failed"):
            await loop.process_direct("retrieve the fact")
    assert session.metadata["last_memory_recall"] == previous
    provider.chat_with_retry.assert_not_awaited()


@pytest.mark.parametrize("backend", ["sqlite", "file"])
async def test_recall_receipt_excludes_fragment_removed_only_from_memory_section(tmp_path, backend):
    from hahobot.config.schema import MemoryConfig

    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"
    provider.chat_with_retry = AsyncMock(
        return_value=LLMResponse(content="ok", finish_reason="stop")
    )
    config = MemoryConfig.model_validate({"user": {"backend": backend}})
    loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path, memory_config=config)
    kept = "needle alpha"
    removed = "needle beta"
    loop.context.memory.write_memory(
        f"<!-- tag:project src:turn -->\n{kept}\n\n<!-- tag:project src:turn -->\n{removed}"
    )
    prepare = loop._prepare_request_messages

    def prune(messages, tools):
        messages = list(prepare(messages, tools))
        system = messages[0]["content"].replace(removed, "[removed]")
        # A copy in another section must not be attributed to durable memory recall.
        messages[0] = {**messages[0], "content": system + "\n\n---\n\n# Other\n\n- " + removed}
        return messages

    with patch.object(loop, "_prepare_request_messages", side_effect=prune):
        await loop.process_direct("needle")
    receipt = loop.sessions.get_or_create("cli:direct").metadata["last_memory_recall"]
    assert [item["preview"] for item in receipt["items"]] == [kept]
    assert receipt["source"] == backend
