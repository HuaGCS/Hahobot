"""Receive Feishu events in a process that owns the SDK's global event loop."""

from multiprocessing.connection import Connection
from typing import Any


def register_optional_event(builder: Any, method_name: str, handler: Any) -> Any:
    method = getattr(builder, method_name, None)
    return method(handler) if callable(method) else builder


def receive_feishu_events(
    sender: Connection, app_id: str, app_secret: str, encrypt_key: str, verification_token: str
) -> None:
    import lark_oapi as lark
    from lark_oapi.core.json import JSON

    def forward_message(event: Any) -> None:
        sender.send_bytes(JSON.marshal(event).encode("utf-8"))

    with sender:
        builder = lark.EventDispatcherHandler.builder(
            encrypt_key, verification_token
        ).register_p2_im_message_receive_v1(forward_message)
        for name in (
            "register_p2_im_message_reaction_created_v1",
            "register_p2_im_message_reaction_deleted_v1",
            "register_p2_im_message_message_read_v1",
            "register_p2_im_chat_access_event_bot_p2p_chat_entered_v1",
        ):
            builder = register_optional_event(builder, name, lambda _: None)
        lark.ws.Client(
            app_id, app_secret, event_handler=builder.build(), log_level=lark.LogLevel.INFO
        ).start()
