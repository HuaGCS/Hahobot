"""Tests for companion scene slash commands."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hahobot.agent.tools.base import Tool
from hahobot.bus.events import InboundMessage


class _RecordingImageTool(Tool):
    def __init__(self, result: str) -> None:
        self._result = result
        self.calls: list[dict] = []

    @property
    def name(self) -> str:
        return "image_gen"

    @property
    def description(self) -> str:
        return "image_gen"

    @property
    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "reference_image": {"type": "string"},
            },
            "required": ["prompt"],
        }

    async def execute(self, **kwargs) -> str:
        self.calls.append(kwargs)
        return self._result


def _make_loop(workspace: Path):
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus

    bus = MessageBus()
    provider = MagicMock()
    provider.get_default_model.return_value = "test-model"

    with patch("hahobot.agent.loop.SubagentManager"):
        return AgentLoop(bus=bus, provider=provider, workspace=workspace)


@pytest.mark.asyncio
async def test_scene_daily_returns_generated_media_with_scene_reference(tmp_path: Path) -> None:
    persona_dir = tmp_path / "personas" / "Aria"
    assets_dir = persona_dir / "assets"
    metadata_dir = persona_dir / ".hahobot"
    assets_dir.mkdir(parents=True)
    metadata_dir.mkdir()
    (assets_dir / "daily.png").write_bytes(b"png")
    (metadata_dir / "st_manifest.json").write_text(
        json.dumps({"reference_images": {"daily": "assets/daily.png"}}),
        encoding="utf-8",
    )

    output_path = tmp_path / "out" / "image_gen" / "scene_daily.png"
    output_path.parent.mkdir(parents=True)
    output_path.write_bytes(b"png")

    loop = _make_loop(tmp_path)
    tool = _RecordingImageTool(
        "Image generated successfully.\n"
        f"File path: {output_path}\n\n"
        "Next step: call the 'message' tool with media=['scene_daily.png'] to send it to the user."
    )
    loop.tools.register(tool)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)

    response = await loop._process_message(
        InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/scene daily")
    )

    assert response is not None
    assert response.content == "Aria sent over a quiet daily snapshot."
    assert response.media == [str(output_path)]
    assert len(tool.calls) == 1
    assert tool.calls[0]["reference_image"] == "__default__:daily"
    assert "shared-life snapshot" in tool.calls[0]["prompt"]


@pytest.mark.asyncio
async def test_scene_generate_omits_reference_when_none_is_configured(tmp_path: Path) -> None:
    output_path = tmp_path / "out" / "image_gen" / "scene_custom.png"
    output_path.parent.mkdir(parents=True)
    output_path.write_bytes(b"png")

    loop = _make_loop(tmp_path)
    tool = _RecordingImageTool(
        "Image generated successfully.\n"
        f"File path: {output_path}\n\n"
        "Next step: call the 'message' tool with media=['scene_custom.png'] to send it to the user."
    )
    loop.tools.register(tool)

    response = await loop._process_message(
        InboundMessage(
            channel="cli",
            sender_id="user",
            chat_id="direct",
            content="/scene generate rainy bookstore evening together",
        )
    )

    assert response is not None
    assert response.content == "your companion turned your idea into a companion scene."
    assert response.media == [str(output_path)]
    assert "reference_image" not in tool.calls[0]
    assert "rainy bookstore evening together" in tool.calls[0]["prompt"]


@pytest.mark.asyncio
async def test_scene_uses_persona_manifest_prompt_and_caption_overrides(tmp_path: Path) -> None:
    persona_dir = tmp_path / "personas" / "Aria"
    metadata_dir = persona_dir / ".hahobot"
    metadata_dir.mkdir(parents=True)
    (metadata_dir / "st_manifest.json").write_text(
        json.dumps(
            {
                "scene_prompts": {
                    "comfort": "Prefer a quiet sofa corner, blanket, and gentle posture."
                },
                "scene_captions": {"comfort": "{persona} stayed with you on the sofa."},
            }
        ),
        encoding="utf-8",
    )

    output_path = tmp_path / "out" / "image_gen" / "scene_comfort.png"
    output_path.parent.mkdir(parents=True)
    output_path.write_bytes(b"png")

    loop = _make_loop(tmp_path)
    tool = _RecordingImageTool(
        "Image generated successfully.\n"
        f"File path: {output_path}\n\n"
        "Next step: call the 'message' tool with media=['scene_comfort.png'] to send it to the user."
    )
    loop.tools.register(tool)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)

    response = await loop._process_message(
        InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/scene comfort")
    )

    assert response is not None
    assert response.content == "Aria stayed with you on the sofa."
    assert response.media == [str(output_path)]
    assert "quiet sofa corner" in tool.calls[0]["prompt"]


@pytest.mark.asyncio
async def test_scene_list_includes_builtin_and_custom_scene_names(tmp_path: Path) -> None:
    persona_dir = tmp_path / "personas" / "Aria"
    metadata_dir = persona_dir / ".hahobot"
    metadata_dir.mkdir(parents=True)
    (metadata_dir / "st_manifest.json").write_text(
        json.dumps(
            {
                "scene_prompts": {"rainy_walk": "Umbrella, wet street reflections, close walk."},
                "reference_images": {"festival": "assets/festival.png"},
            }
        ),
        encoding="utf-8",
    )

    loop = _make_loop(tmp_path)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)

    response = await loop._process_message(
        InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/scene list")
    )

    assert response is not None
    assert "Available scenes for Aria:" in response.content
    assert "- daily" in response.content
    assert "- comfort" in response.content
    assert "- date" in response.content
    assert "- rainy_walk" in response.content
    assert "- festival" in response.content


@pytest.mark.asyncio
async def test_scene_custom_scene_name_uses_manifest_guidance(tmp_path: Path) -> None:
    persona_dir = tmp_path / "personas" / "Aria"
    assets_dir = persona_dir / "assets"
    metadata_dir = persona_dir / ".hahobot"
    assets_dir.mkdir(parents=True)
    metadata_dir.mkdir()
    (assets_dir / "rainy_walk.png").write_bytes(b"png")
    (metadata_dir / "st_manifest.json").write_text(
        json.dumps(
            {
                "scene_prompts": {"rainy_walk": "Umbrella, wet street reflections, close walk."},
                "reference_images": {"rainy_walk": "assets/rainy_walk.png"},
            }
        ),
        encoding="utf-8",
    )

    output_path = tmp_path / "out" / "image_gen" / "scene_rainy_walk.png"
    output_path.parent.mkdir(parents=True)
    output_path.write_bytes(b"png")

    loop = _make_loop(tmp_path)
    tool = _RecordingImageTool(
        "Image generated successfully.\n"
        f"File path: {output_path}\n\n"
        "Next step: call the 'message' tool with media=['scene_rainy_walk.png'] to send it to the user."
    )
    loop.tools.register(tool)
    session = loop.sessions.get_or_create("cli:direct")
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)

    response = await loop._process_message(
        InboundMessage(
            channel="cli", sender_id="user", chat_id="direct", content="/scene rainy_walk"
        )
    )

    assert response is not None
    assert response.content == "Aria made a rainy walk scene for you."
    assert response.media == [str(output_path)]
    assert tool.calls[0]["reference_image"] == "__default__:rainy_walk"
    assert "Scene theme: rainy_walk" in tool.calls[0]["prompt"]
    assert "Umbrella, wet street reflections" in tool.calls[0]["prompt"]


@pytest.mark.asyncio
async def test_scene_unknown_scene_reports_available_scenes(tmp_path: Path) -> None:
    loop = _make_loop(tmp_path)

    response = await loop._process_message(
        InboundMessage(
            channel="cli", sender_id="user", chat_id="direct", content="/scene missing_scene"
        )
    )

    assert response is not None
    assert "Unknown scene: missing_scene" in response.content
    assert "- daily" in response.content


@pytest.mark.asyncio
async def test_scene_reports_disabled_image_generation(tmp_path: Path) -> None:
    loop = _make_loop(tmp_path)

    response = await loop._process_message(
        InboundMessage(channel="cli", sender_id="user", chat_id="direct", content="/scene comfort")
    )

    assert response is not None
    assert (
        response.content == "Image generation is not enabled. Turn on tools.imageGen.enabled first."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["sdk", "channel"])
async def test_generated_scene_is_one_durable_persona_exchange(tmp_path, surface):
    from hahobot.hahobot import Hahobot
    from hahobot.session.manager import SessionManager

    loop = _make_loop(tmp_path)
    metadata = tmp_path / "personas" / "Aria" / ".hahobot"
    metadata.mkdir(parents=True)
    (metadata / "st_manifest.json").write_text(
        json.dumps(
            {"scene_captions": {"generate": "{persona} in the park <private>quiet note</private>"}}
        )
    )
    artifact = tmp_path / "out" / "image_gen" / "park.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"png")
    loop.tools.register(_RecordingImageTool(f"File path: {artifact}"))
    key = "sdk:chat" if surface == "sdk" else "telegram:42"
    session = loop.sessions.get_or_create(key)
    session.metadata["persona"] = "Aria"
    loop.sessions.save(session)
    command = "/scene generate park <private>exact meeting address</private>"
    if surface == "sdk":
        async with Hahobot(loop) as agent:
            result = await agent.run(command, session_key=key)
    else:
        await loop._dispatch(InboundMessage("telegram", "owner", "42", command))
        result = await loop.bus.consume_outbound()
        await loop.close_mcp()
    assert result.content.startswith("Aria in the park")

    saved = SessionManager(tmp_path).get_or_create(key)
    user, assistant = saved.messages
    assert user["role"] == "user"
    assert user["content"] == "/scene generate park [private redacted]"
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "Aria in the park [private redacted]"
    assert assistant["media"] == [str(artifact)]
    assert assistant["persona"] == "Aria"
    assert assistant["delivered_event"] == "scene_generated"
    assert saved.get_history()[-1]["content"] == assistant["content"] + f"\n[file: {artifact}]"


async def test_failed_and_temporary_scenes_leave_no_experience(tmp_path):
    loop = _make_loop(tmp_path)
    outside = tmp_path / "not-a-delivery-artifact.png"
    outside.write_bytes(b"unrelated")
    loop.tools.register(_RecordingImageTool(f"File path: {outside}"))
    response = await loop.process_direct("/scene daily")
    assert not response.media
    regular = loop.sessions.get_or_create("cli:direct")
    assert regular.messages == []

    valid = tmp_path / "out" / "image_gen" / "daily.png"
    valid.parent.mkdir(parents=True)
    valid.write_bytes(b"png")
    tool = _RecordingImageTool(f"Error generating scene.\nFile path: {valid}")
    loop.tools.register(tool)
    failed = await loop.process_direct("/scene daily")
    assert not failed.media and regular.messages == []
    assert not loop.sessions._get_session_path(regular.key).exists()
    tool._result = f"File path: {valid}"
    key = "webui:__temporary__-scene"
    transient = await loop.process_direct("/scene daily", session_key=key)
    assert transient.media == [str(valid)]
    assert loop.sessions.get_or_create(key).messages == []
    assert not loop.sessions._get_session_path(key).exists()
    await loop.close_mcp()


async def test_scene_history_write_failure_preserves_original_transcript(tmp_path, monkeypatch):
    from hahobot.session.manager import SessionManager

    loop = _make_loop(tmp_path)
    artifact = tmp_path / "out" / "image_gen" / "a.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"png")
    loop.tools.register(_RecordingImageTool(f"File path: {artifact}"))
    session = loop.sessions.get_or_create("cli:direct")
    session.add_message("user", "existing history")
    loop.sessions.save(session)

    def disk_error(*args):
        raise OSError("no space")

    monkeypatch.setattr(loop.sessions, "_rewrite_session_file", disk_error)
    with pytest.raises(OSError, match="no space"):
        await loop.process_direct("/scene daily")
    assert [message["content"] for message in session.messages] == ["existing history"]
    assert SessionManager(tmp_path).get_or_create("cli:direct").messages == session.messages
    await loop.close_mcp()
