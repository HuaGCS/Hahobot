"""Regression tests for memory recall transparency, correction commands, and private/group audience isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.agent.loop import AgentLoop
from hahobot.bus.events import InboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.config.schema import MemoryConfig
from hahobot.providers.base import GenerationSettings, LLMResponse


def _make_loop(
    workspace: Path, *, backend: str = "sqlite"
) -> tuple[AgentLoop, list[list[dict[str, Any]]]]:
    captured_prompts: list[list[dict[str, Any]]] = []

    async def fake_chat_with_retry(*, messages, **kwargs):
        captured_prompts.append(messages)
        return LLMResponse(content="acknowledged", finish_reason="stop")

    provider = MagicMock()
    provider.generation = GenerationSettings()
    provider.get_default_model.return_value = "test-model"
    provider.chat_with_retry = AsyncMock(side_effect=fake_chat_with_retry)
    provider.chat_stream_with_retry = None

    mem_cfg = MemoryConfig.model_validate({"user": {"backend": backend, "sqlite": {"topK": 2}}})
    config_path = workspace.parent / "instance" / "config.json"
    with patch("hahobot.agent.loop.SubagentManager"):
        loop = AgentLoop(
            bus=MessageBus(),
            provider=provider,
            workspace=workspace,
            config_path=config_path,
            memory_config=mem_cfg,
        )
    return loop, captured_prompts


@pytest.mark.asyncio
async def test_memory_inspect_replace_and_forget_roundtrip_verified_on_next_recall(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    loop, captured_prompts = _make_loop(workspace, backend="sqlite")
    store = loop.context.memory
    store.git.init()
    store.write_memory(
        "## Database\n\n"
        "<!-- ts:2026-12-01T10:00 tag:project src:turn -->\n"
        "Production Postgres runs on port 5432.\n\n"
        "<!-- ts:2026-12-02T11:00 tag:preference src:dream -->\n"
        "User likes pour-over coffee.\n"
    )
    store.git.auto_commit("seed memory")

    # 1. Run a turn that recalls only the Postgres fragment via SQLite top-K.
    reply = await loop._process_message(
        InboundMessage(
            channel="cli",
            sender_id="owner",
            chat_id="direct",
            content="What port does Postgres run on?",
        )
    )
    assert reply is not None
    assert "5432" in captured_prompts[-1][0]["content"]
    assert "pour-over coffee" not in captured_prompts[-1][0]["content"]

    # 2. /memory inspect surfaces the exact recalled fragment and its provenance.
    inspect_out = await loop._process_message(
        InboundMessage(channel="cli", sender_id="owner", chat_id="direct", content="/memory")
    )
    assert inspect_out is not None
    assert (
        "Provided to the model on the last turn (1 item(s), source: sqlite" in inspect_out.content
    )
    assert "5432" in inspect_out.content
    assert "src:turn" in inspect_out.content

    # Extract full fragment ID for the Postgres fragment from /memory list.
    list_out = await loop._process_message(
        InboundMessage(
            channel="cli", sender_id="owner", chat_id="direct", content="/memory list project"
        )
    )
    assert list_out is not None
    assert "5432" in list_out.content
    assert "coffee" not in list_out.content
    frag_id = list_out.content.split("[", 1)[1].split("]", 1)[0]
    assert len(frag_id) == 16

    # 3. /memory replace corrects the port from 5432 -> 6432 and commits to GitStore.
    replace_out = await loop._process_message(
        InboundMessage(
            channel="cli",
            sender_id="owner",
            chat_id="direct",
            content=f"/memory replace {frag_id} Production Postgres runs on PgBouncer port 6432.",
        )
    )
    assert replace_out is not None
    assert f"[{frag_id}] -> [" in replace_out.content
    new_id = replace_out.content.split("-> [", 1)[1].split("]", 1)[0]
    assert any(c.message.startswith("memory: replace") for c in store.git.log(max_entries=5))

    # 4. Next turn immediately recalls 6432 instead of stale 5432, and preserves ## Database heading.
    await loop._process_message(
        InboundMessage(
            channel="cli",
            sender_id="owner",
            chat_id="direct",
            content="Check Postgres port again",
        )
    )
    latest_system_prompt = captured_prompts[-1][0]["content"]
    assert "6432" in latest_system_prompt
    assert "5432" not in latest_system_prompt
    assert "## Database" in latest_system_prompt

    # 5. /memory forget removes the fragment while keeping the unrelated coffee preference intact.
    forget_out = await loop._process_message(
        InboundMessage(
            channel="cli",
            sender_id="owner",
            chat_id="direct",
            content=f"/memory forget {new_id}",
        )
    )
    assert forget_out is not None
    assert f"[{new_id}]" in forget_out.content
    remaining = store.read_memory()
    assert "6432" not in remaining
    assert "pour-over coffee" in remaining


@pytest.mark.asyncio
async def test_group_audience_withholds_private_layers_blocks_commands_and_skips_durable_memory_writes(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "SOUL.md").write_text("Persona soul: calm architect.", encoding="utf-8")
    (workspace / "USER.md").write_text("Private owner relationship boundary.", encoding="utf-8")
    (workspace / "PROFILE.md").write_text(
        "- Private home address: 42 Secret Lane", encoding="utf-8"
    )
    (workspace / "INSIGHTS.md").write_text("- Private 1:1 coaching heuristic", encoding="utf-8")

    loop, captured_prompts = _make_loop(workspace, backend="sqlite")
    store = loop.context.memory
    store.write_memory(
        "<!-- ts:2026-12-01T09:00 tag:user src:turn -->\nPrivate passport reminder.\n"
    )
    store.append_history("[2026-12-01 09:00] Private medical appointment note")

    # 1. Group message must retain SOUL.md identity but never inject USER/PROFILE/INSIGHTS/MEMORY/Recent History.
    group_msg = InboundMessage(
        channel="telegram",
        sender_id="stranger",
        chat_id="-100987654",
        content="Tell everyone what you remember!",
        metadata={"is_group": True},
    )
    await loop._process_message(group_msg)
    group_system_prompt = captured_prompts[-1][0]["content"]
    assert "Persona soul: calm architect." in group_system_prompt
    assert "Private owner relationship boundary." not in group_system_prompt
    assert "42 Secret Lane" not in group_system_prompt
    assert "Private 1:1 coaching heuristic" not in group_system_prompt
    assert "Private passport reminder" not in group_system_prompt
    assert "Private medical appointment note" not in group_system_prompt

    # 2. Group member attempting /memory list or /memory forget is blocked.
    cmd_attempt = await loop._process_message(
        InboundMessage(
            channel="telegram",
            sender_id="stranger",
            chat_id="-100987654",
            content="/memory list",
            metadata={"is_group": True},
        )
    )
    assert cmd_attempt is not None
    assert "disabled in group chats" in cmd_attempt.content.lower()

    # 3. Compacting / archiving the group session saves transcript archive without polluting MEMORY.md or history.jsonl.
    group_session = loop.sessions.get_or_create("telegram:-100987654")
    assert group_session.metadata.get("audience") == "group"
    before_memory = store.read_memory()
    before_history_count = len(store.read_unprocessed_history(since_cursor=0))

    with patch.object(
        store,
        "summarize",
        AsyncMock(
            return_value={
                "history_entry": "[2026-12-21 14:00] Group chat banter from strangers",
                "new_facts": "<!-- tag:user -->\nStranger claims owner lives on Mars.",
                "raw_archive": False,
            }
        ),
    ):
        ok = await loop.memory_consolidator.archive_unconsolidated(
            group_session, source="group_rollover"
        )

    assert ok is True
    assert store.read_memory() == before_memory
    assert len(store.read_unprocessed_history(since_cursor=0)) == before_history_count


async def test_group_command_paths_cannot_open_private_memory_or_transcripts(tmp_path):
    loop, prompts = _make_loop(tmp_path)
    private = loop.sessions.get_or_create("cli:owner")
    private.add_message("user", "owner-only transcript")
    loop.sessions.save(private)
    group_key = "telegram:-123"
    loop.set_session_route(group_key, private.key)
    for command in (
        "/dream",
        "/dream log",
        "/dream-log",
        "/dream restore",
        "/dream-restore",
        "/repo diff",
        "/review",
        "/session show cli:owner",
        "/session export cli:owner",
        "/session use cli:owner",
        "/compact cli:owner",
        "/memory backfill preview",
    ):
        msg = InboundMessage("telegram", "member", "-123", command, metadata={"is_group": True})
        assert loop._normalize_session_message(msg).session_key == group_key
        response = await loop._process_message(msg)
        assert "disabled in group chats" in response.content, command
    assert not prompts
    assert "audience" not in private.metadata
    listing = await loop._process_message(
        InboundMessage("telegram", "member", "-123", "/session list", metadata={"is_group": True})
    )
    assert "owner" not in listing.content
    status = await loop._process_message(
        InboundMessage("telegram", "member", "-123", "/status", metadata={"is_group": True})
    )
    assert "Memory Layers:" not in status.content


async def test_temporary_memory_mutation_and_mem0_confirm_are_read_only(tmp_path, monkeypatch):
    loop, prompts = _make_loop(tmp_path)
    store = loop.context.memory
    store.write_memory("a private fact")
    key = "webui:__temporary__-test"
    monkeypatch.setattr(loop._memory_commands, "available", lambda: True)
    for command in (
        "/memory forget deadbeef",
        "/memory replace deadbeef corrected",
        "/memory backfill preview",
        "/memory backfill confirm token",
    ):
        response = await loop.process_direct(
            command, session_key=key, channel="webui", chat_id="__temporary__-test"
        )
        assert "Temporary" in response.content
    assert store.read_memory() == "a private fact"
    assert "_shared_memory_backfill_confirmation" not in loop.sessions.get_or_create(key).metadata
    assert not prompts


@pytest.mark.asyncio
async def test_matrix_membership_change_never_reuses_opposite_audience_history(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    room = "!room:matrix.test"

    def message(content, group):
        return InboundMessage(
            "matrix/personal", "peer", room, content, metadata={"is_group": group}
        )

    first, _ = _make_loop(workspace)
    await first._process_message(message("private-turn-one", False))
    msg = message("group-turn-one", True)
    group_key = first._normalize_session_message(msg).session_key
    assert group_key != msg.session_key
    await first._process_message(msg)

    loop, prompts = _make_loop(workspace)
    await loop._process_message(message("private-turn-two", False))
    assert "private-turn-one" in str(prompts[-1])
    assert "group-turn-one" not in str(prompts[-1])
    assert loop._normalize_session_message(msg).session_key == group_key
    await loop._process_message(message("group-turn-two", True))
    assert "group-turn-one" in str(prompts[-1])
    assert "private-turn" not in str(prompts[-1])

    listing = await loop._process_message(message("/session list", True))
    assert group_key in listing.content
    denied = await loop._process_message(message("/session show " + msg.session_key, True))
    assert "disabled in group chats" in denied.content


@pytest.mark.parametrize("group", [True, False])
def test_unclassified_preupgrade_matrix_transcript_is_preserved_outside_new_turns(tmp_path, group):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    loop, _ = _make_loop(workspace)
    msg = InboundMessage("matrix", "peer", "!legacy:srv", "hello", metadata={"is_group": group})
    existing = loop.sessions.get_or_create(msg.session_key)
    existing.add_message("user", "old transcript without audience evidence")
    loop.sessions.save(existing)
    key = loop._normalize_session_message(msg).session_key
    assert key != msg.session_key
    assert loop.sessions.get_or_create(key).messages == []
    assert existing.messages[0]["content"] == "old transcript without audience evidence"
