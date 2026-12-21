"""A pseudo-channel that delivers outbound messages to connected WebUI clients.

Registered into ``ChannelManager.channels`` under the name ``webui`` so that a
proactive ``OutboundMessage(channel="webui", chat_id="<id>")`` (from cron,
heartbeat, or the cross-session ``message`` tool) is routed by the existing
``_dispatch_outbound`` loop to ``send()`` here, which fans the message out to
live ``/app/ws`` clients via the shared :class:`WebUIBroadcaster`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from hahobot.agent.working_checkpoint import normalize_working_checkpoint
from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import BaseChannel
from hahobot.gateway.webui.app import _media_url_for
from hahobot.gateway.webui.broadcast import WebUIBroadcaster
from hahobot.session.manager import SessionManager
from hahobot.session.temporary import is_temporary_session_key

_WEBUI_SESSION_PREFIX = "webui:"


class WebUIChannel(BaseChannel):
    """Deliver proactive output to connected WebUI clients (best-effort)."""

    name = "webui"
    display_name = "WebUI"

    def __init__(
        self,
        broadcaster: WebUIBroadcaster,
        bus: MessageBus,
        workspace: Path,
        session_manager: SessionManager | None = None,
        *,
        record_restart: Callable[[OutboundMessage], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(config=None, bus=bus)
        self._broadcaster = broadcaster
        self._workspace = Path(workspace)
        # Optional: lets proactive pushes carry the turn's working checkpoint so
        # the panel updates live instead of only on the next page reload.
        self._session_manager = session_manager
        self._record_restart = record_restart
        self._stop = asyncio.Event()

    async def start(self) -> None:
        # Idle for the process lifetime so ChannelManager's outbound dispatcher
        # stays running even when the WebUI is the only enabled surface.
        self._stop.clear()
        self._running = True
        try:
            await self._stop.wait()
        finally:
            self._running = False

    async def stop(self) -> None:
        self._stop.set()

    async def send(self, msg: OutboundMessage) -> None:
        session_key = f"{_WEBUI_SESSION_PREFIX}{msg.chat_id}"
        if "_restart_workspace" not in msg.metadata:
            await self._push(session_key, msg)
            return

        # Startup notices bypass the normal outbox drain. Hold the workspace
        # lease so persistence and push see the same root across a hot reload.
        sm = self._session_manager
        if sm is None or is_temporary_session_key(session_key):
            return
        async with sm.workspace_gate.use():
            if (
                msg.metadata["_restart_workspace"] != str(sm.workspace.resolve())
                or sm.file_revision(session_key) is None
            ):
                return
            if self._record_restart is not None and not msg.metadata.get("_restart_recorded"):
                await self._record_restart(msg)
                msg.metadata["_restart_recorded"] = True
            await self._push(session_key, msg)

    async def _push(self, session_key: str, msg: OutboundMessage) -> None:
        media: list[str] = []
        for item in msg.media or []:
            url = _media_url_for(str(item), self._workspace / "out")
            if url:
                media.append(url)
        frame = {
            "event": "push",
            "text": msg.content or "",
            "media": media,
            "checkpoint": self._checkpoint_for(session_key),
        }
        if author := msg.metadata.get("proactive_persona"):
            frame["author"] = author
        await self._broadcaster.broadcast(session_key, frame)

    def _checkpoint_for(self, session_key: str) -> dict | None:
        """Best-effort current working checkpoint for a proactive-push session."""
        sm = self._session_manager
        if sm is None:
            return None
        try:
            session = sm.get_or_create(session_key)
            return normalize_working_checkpoint(session.metadata.get("working_checkpoint"))
        except Exception:  # noqa: BLE001 - push must never fail on checkpoint lookup
            return None
