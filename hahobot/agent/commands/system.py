"""Lightweight system command helpers for AgentLoop."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

from hahobot import __version__
from hahobot.agent.i18n import help_lines, text
from hahobot.agent.memory_metadata import (
    format_status_memory_layers,
    load_persona_memory_layer_status,
)
from hahobot.agent.memory_models import is_group_memory_turn
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.command.catalog import SHARED_MEMORY_BACKFILL_CAPABILITY
from hahobot.session.temporary import is_temporary_session_key
from hahobot.utils.helpers import build_status_content

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.session.manager import Session


class SystemCommandHandler:
    """Encapsulates lightweight `/new`, `/help`, and `/status` behavior for AgentLoop."""

    def __init__(self, loop: AgentLoop) -> None:
        self.loop = loop

    @staticmethod
    def _response(
        msg: InboundMessage,
        content: str,
        *,
        metadata: dict[str, str] | None = None,
    ) -> OutboundMessage:
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=content,
            metadata=metadata,
        )

    def help(self, msg: InboundMessage, language: str) -> OutboundMessage:
        capabilities = (
            {SHARED_MEMORY_BACKFILL_CAPABILITY} if self.loop._memory_commands.available() else set()
        )
        return self._response(
            msg,
            "\n".join(help_lines(language, capabilities=capabilities)),
            metadata={"render_as": "text"},
        )

    def new_session(self, msg: InboundMessage, session: Session, language: str) -> OutboundMessage:
        outgoing = None
        if session.messages[session.last_consolidated :] and not is_temporary_session_key(
            session.key
        ):
            outgoing = copy.deepcopy(session)
            if not self.loop.memory_consolidator.capture_before_reset(
                outgoing, source="new_session"
            ):
                return self._response(msg, text(language, "memory_archive_reset_failed"))

        self.loop.exec_approval_store.clear_session(session.key)
        session.clear()
        self.loop._clear_working_checkpoint(session)
        self.loop.sessions.save(session)
        self.loop.sessions.invalidate(session.key)

        if outgoing is not None:
            self.loop._schedule_background(
                self.loop.memory_consolidator.archive_messages(
                    outgoing,
                    outgoing.messages[outgoing.last_consolidated :],
                    source="new_session",
                )
            )

        return self._response(msg, text(language, "new_session_started"))

    def status(self, msg: InboundMessage, session: Session) -> OutboundMessage:
        ctx_est = 0
        try:
            ctx_est, _ = self.loop.memory_consolidator.estimate_session_prompt_tokens(session)
        except Exception:
            pass
        if ctx_est <= 0:
            ctx_est = self.loop._last_usage.get("prompt_tokens", 0)
        memory_layers_text: str | None = None
        if not is_group_memory_turn(msg, session):
            try:
                persona = self.loop._get_session_persona(session)
                memory_layers_text = format_status_memory_layers(
                    load_persona_memory_layer_status(self.loop.workspace, persona)
                )
            except Exception:
                pass
        return self._response(
            msg,
            build_status_content(
                version=__version__,
                model=self.loop.model,
                start_time=self.loop._start_time,
                last_usage=self.loop._last_usage,
                context_window_tokens=self.loop.context_window_tokens,
                session_msg_count=len(session.get_history(max_messages=0)),
                context_tokens_estimate=ctx_est,
                memory_layers_text=memory_layers_text,
            ),
            metadata={"render_as": "text"},
        )
