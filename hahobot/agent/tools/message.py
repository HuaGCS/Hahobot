"""Message tool for sending messages to users."""

from asyncio import Event
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from loguru import logger

from hahobot.agent.tools.base import Tool, tool_parameters
from hahobot.agent.tools.context import bind_tool_context, proactive_execution
from hahobot.agent.tools.schema import ArraySchema, StringSchema, tool_parameters_schema
from hahobot.bus.events import OutboundMessage


@tool_parameters(
    tool_parameters_schema(
        content=StringSchema("The message content to send"),
        channel=StringSchema("Optional: target channel (telegram, discord, etc.)"),
        chat_id=StringSchema("Optional: target chat/user ID"),
        media=ArraySchema(
            StringSchema(""),
            description="Optional: list of file paths to attach (images, audio, documents)",
        ),
        required=["content"],
    )
)
class MessageTool(Tool):
    """Tool to send messages to users on chat channels."""

    def __init__(
        self,
        send_callback: Callable[[OutboundMessage], Awaitable[None]] | None = None,
        default_channel: str = "",
        default_chat_id: str = "",
        default_message_id: str | None = None,
        record_callback: Callable[[OutboundMessage], Awaitable[None]] | None = None,
        default_session_key: str | None = None,
    ):
        self._send_callback = send_callback
        self._record_callback = record_callback
        self._context: ContextVar[tuple[str, str, str | None, str]] = ContextVar(
            "message_context",
            default=(
                default_channel,
                default_chat_id,
                default_message_id,
                default_session_key or self._target_session_key(default_channel, default_chat_id),
            ),
        )
        # Child tasks inherit the receipt object, so a send in a tool batch is
        # visible to the turn that awaits it. Each new turn gets a fresh receipt.
        self._delivery: ContextVar[Event | None] = ContextVar("message_delivery", default=None)

    def set_context(
        self,
        channel: str,
        chat_id: str,
        message_id: str | None = None,
        session_key: str | None = None,
    ) -> None:
        """Set the current message context."""
        bind_tool_context(
            self._context,
            (
                channel,
                chat_id,
                message_id,
                session_key or self._target_session_key(channel, chat_id),
            ),
        )
        if self._delivery.get() is None:
            self.start_turn()

    def set_send_callback(self, callback: Callable[[OutboundMessage], Awaitable[None]]) -> None:
        """Set the callback for sending messages."""
        self._send_callback = callback

    def set_record_callback(self, callback: Callable[[OutboundMessage], Awaitable[None]]) -> None:
        """Set the callback for recording proactive deliveries."""
        self._record_callback = callback

    @staticmethod
    def _target_session_key(channel: str, chat_id: str) -> str:
        return f"{channel}:{chat_id}" if channel and chat_id else ""

    def start_turn(self) -> Event:
        """Reset per-turn send tracking."""
        receipt = Event()
        bind_tool_context(self._delivery, receipt)
        return receipt

    @property
    def sent_in_turn(self) -> bool:
        receipt = self._delivery.get()
        return receipt is not None and receipt.is_set()

    @property
    def name(self) -> str:
        return "message"

    @property
    def description(self) -> str:
        return (
            "Send a message to the user, optionally with file attachments. "
            "Use the 'media' parameter to attach files. "
            "Generated local files should be written under workspace/out first."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "The message content to send"},
                "channel": {
                    "type": "string",
                    "description": "Optional: target channel (telegram, discord, etc.)",
                },
                "chat_id": {"type": "string", "description": "Optional: target chat/user ID"},
                "media": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional: list of file paths or remote URLs to attach. "
                        "Generated local files should be written under workspace/out first."
                    ),
                },
            },
            "required": ["content"],
        }

    async def execute(
        self,
        content: str,
        channel: str | None = None,
        chat_id: str | None = None,
        message_id: str | None = None,
        media: list[str] | None = None,
        **kwargs: Any,
    ) -> str:
        from hahobot.utils.helpers import strip_think

        content = strip_think(content)

        default_channel, default_chat_id, default_message_id, session_key = self._context.get()
        channel = channel or default_channel
        chat_id = chat_id or default_chat_id
        same_target = channel == default_channel and chat_id == default_chat_id
        # Only inherit default message_id when targeting the same channel+chat.
        # Cross-chat sends must not carry the original message_id, because
        # some channels (e.g. Feishu) use it to determine the target
        # conversation via their Reply API, which would route the message
        # to the wrong chat entirely.
        if same_target:
            message_id = message_id or default_message_id
        else:
            message_id = None

        if not channel or not chat_id:
            return "Error: No target channel/chat specified"

        if not self._send_callback:
            return "Error: Message sending not configured"

        msg = OutboundMessage(
            channel=channel,
            chat_id=chat_id,
            content=content,
            media=media or [],
            metadata={
                "message_id": message_id,
            }
            if message_id
            else {},
        )

        if origin := proactive_execution.get():
            if (channel, chat_id) != (origin.channel, origin.chat_id):
                return "Error: a proactive turn can deliver only to its bound conversation"
            msg = origin.outbound(msg)

        receipt = self._delivery.get() or self.start_turn()
        try:
            await self._send_callback(msg)
            if same_target:
                receipt.set()
            if (
                self._record_callback
                and session_key
                and self._target_session_key(channel, chat_id) != session_key
            ):
                try:
                    await self._record_callback(msg)
                except Exception as exc:
                    logger.warning("Failed to record proactive message delivery: {}", exc)
            media_info = f" with {len(media)} attachments" if media else ""
            return f"Message sent to {channel}:{chat_id}{media_info}"
        except Exception as e:
            return f"Error sending message: {str(e)}"
