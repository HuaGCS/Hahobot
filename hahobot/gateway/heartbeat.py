"""Bind one heartbeat decision, isolated agent session and outbound delivery together."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from hahobot.heartbeat.service import HeartbeatCycle, heartbeat_file_for_persona
from hahobot.session.origin import TurnOrigin, is_internal_session_key
from hahobot.session.temporary import is_temporary_session_key

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.bus.queue import MessageBus
    from hahobot.channels.manager import ChannelManager
    from hahobot.session.manager import SessionManager


def _pick_origin(sessions: SessionManager, channels: ChannelManager) -> TurnOrigin:
    enabled = set(channels.enabled_channels)
    for item in sessions.list_sessions():
        key = item["key"]
        if is_temporary_session_key(key) or is_internal_session_key(key):
            continue
        try:
            origin = TurnOrigin.for_saved_session(sessions.get_or_create(key))
            # A private persona plan has no implied grant to publish into a group.
            if origin is None or origin.channel not in enabled or origin.audience != "private":
                continue
            channels.validate_proactive_origin(origin)
        except (TypeError, ValueError):
            # A stale binding (e.g. a former Matrix DM) is ineligible for this cycle.
            logger.debug("Skipping a heartbeat candidate without a usable private route")
            continue
        return origin
    return TurnOrigin.from_session(
        sessions.get_or_create("cli:direct"), channel="cli", chat_id="direct"
    )


def prepare_heartbeat_cycle(
    workspace: Path,
    *,
    agent: AgentLoop,
    sessions: SessionManager,
    channels: ChannelManager,
    bus: MessageBus,
    keep_recent_messages: int,
) -> HeartbeatCycle:
    origin = _pick_origin(sessions, channels)
    plan = heartbeat_file_for_persona(workspace, origin.persona)
    # Keep bounded working history per recipient and persona, even across restarts.
    scope = json.dumps(
        [
            origin.session_key,
            origin.persona,
            origin.channel,
            origin.chat_id,
            origin.thread,
            origin.peer,
        ]
    )
    key = "heartbeat:" + hashlib.sha256(scope.encode()).hexdigest()

    async def silent_progress(*_args, **_kwargs) -> None:
        pass

    async def execute(tasks: str, deliver: bool) -> str:
        if origin.channel != "cli":
            channels.validate_proactive_origin(origin)
        result = await agent.process_direct(
            tasks,
            session_key=key,
            channel=origin.channel,
            chat_id=origin.chat_id,
            origin=origin,
            on_progress=silent_progress,
        )
        session = sessions.get_or_create(key)
        session.retain_recent_legal_suffix(keep_recent_messages)
        sessions.save(session)
        if result and (result.content or result.media) and deliver and origin.channel != "cli":
            channels.validate_proactive_origin(origin)
            outbound = origin.outbound(result)
            await bus.publish_outbound(outbound)
            await agent._record_proactive_delivery(outbound, session_key=origin.session_key)
        return result.content if result else ""

    return HeartbeatCycle(plan, execute)
