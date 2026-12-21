"""Matrix (Element) channel — inbound sync + outbound message/media delivery."""

import asyncio
import json
import logging
import mimetypes
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeAlias, cast

from loguru import logger

try:
    import nh3
    from mistune import HTMLRenderer, create_markdown
    from nio import (
        Api,
        AsyncClient,
        AsyncClientConfig,
        DownloadError,
        InviteEvent,
        JoinError,
        JoinResponse,
        LoginResponse,
        MatrixRoom,
        MemoryDownloadResponse,
        RoomEncryptedMedia,
        RoomMessage,
        RoomMessageMedia,
        RoomMessageText,
        RoomSendError,
        RoomSendResponse,
        RoomTypingError,
        SyncError,
        SyncResponse,
        UploadError,
    )
    from nio.crypto.attachments import decrypt_attachment
    from nio.exceptions import EncryptionError
except ImportError as e:
    raise ImportError(
        'Matrix dependencies not installed. Run: pip install "hahobot-ai[matrix]"'
    ) from e

from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import BaseChannel, NonRetriableSendError
from hahobot.channels.streaming import StreamBufferMixin, StreamBuffers, stream_buffer_key
from hahobot.config.paths import get_data_dir
from hahobot.config.schema import MatrixConfig, MatrixInstanceConfig
from hahobot.utils.helpers import _write_text_atomic, safe_filename

TYPING_NOTICE_TIMEOUT_MS = 30_000
# Must stay below TYPING_NOTICE_TIMEOUT_MS so the indicator doesn't expire mid-processing.
TYPING_KEEPALIVE_INTERVAL_MS = 20_000
MATRIX_HTML_FORMAT = "org.matrix.custom.html"
_ATTACH_MARKER = "[attachment: {}]"
_ATTACH_TOO_LARGE = "[attachment: {} - too large]"
_ATTACH_FAILED = "[attachment: {} - download failed]"
_ATTACH_UPLOAD_FAILED = "[attachment: {} - upload failed]"
_DEFAULT_ATTACH_NAME = "attachment"
_MSGTYPE_MAP = {"m.image": "image", "m.audio": "audio", "m.video": "video", "m.file": "file"}

MATRIX_MEDIA_EVENT_FILTER = (RoomMessageMedia, RoomEncryptedMedia)
MatrixMediaEvent: TypeAlias = RoomMessageMedia | RoomEncryptedMedia

MATRIX_MARKDOWN = create_markdown(
    renderer=HTMLRenderer(escape=True, allow_harmful_protocols=("mxc://",)),
    plugins=["table", "strikethrough", "url", "superscript", "subscript"],
)

MATRIX_ALLOWED_HTML_TAGS = {
    "p",
    "a",
    "strong",
    "em",
    "del",
    "code",
    "pre",
    "blockquote",
    "ul",
    "ol",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "br",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "caption",
    "sup",
    "sub",
    "img",
}
MATRIX_ALLOWED_HTML_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href"},
    "code": {"class"},
    "ol": {"start"},
    "img": {"src", "alt", "title", "width", "height"},
}
MATRIX_ALLOWED_URL_SCHEMES = {"https", "http", "matrix", "mailto", "mxc"}


def _filter_matrix_html_attribute(tag: str, attr: str, value: str) -> str | None:
    """Filter attribute values to a safe Matrix-compatible subset."""
    if tag == "a" and attr == "href":
        return (
            value
            if value.lower().startswith(("https://", "http://", "matrix:", "mailto:"))
            else None
        )
    if tag == "img" and attr == "src":
        return value if value.lower().startswith("mxc://") else None
    if tag == "code" and attr == "class":
        classes = [
            c for c in value.split() if c.startswith("language-") and not c.startswith("language-_")
        ]
        return " ".join(classes) if classes else None
    return value


MATRIX_HTML_CLEANER = nh3.Cleaner(
    tags=MATRIX_ALLOWED_HTML_TAGS,
    attributes=MATRIX_ALLOWED_HTML_ATTRIBUTES,
    attribute_filter=_filter_matrix_html_attribute,
    url_schemes=MATRIX_ALLOWED_URL_SCHEMES,
    strip_comments=True,
    link_rel="noopener noreferrer",
)


@dataclass
class _StreamBuf(StreamBufferMixin):
    """
    Represents a buffer for managing LLM response stream data.

    :ivar text: Stores the text content of the buffer.
    :type text: str
    :ivar event_id: Identifier for the associated event. None indicates no
        specific event association.
    :type event_id: str | None
    :ivar last_edit: Timestamp of the most recent edit to the buffer.
    :type last_edit: float
    """

    event_id: str | None = None
    last_edit: float = 0.0


def _render_markdown_html(text: str) -> str | None:
    """Render markdown to sanitized HTML; returns None for plain text."""
    try:
        formatted = MATRIX_HTML_CLEANER.clean(MATRIX_MARKDOWN(text)).strip()
    except Exception:
        return None
    if not formatted:
        return None
    # Skip formatted_body for plain <p>text</p> to keep payload minimal.
    if formatted.startswith("<p>") and formatted.endswith("</p>"):
        inner = formatted[3:-4]
        if "<" not in inner and ">" not in inner:
            return None
    return formatted


def _build_matrix_text_content(
    text: str,
    event_id: str | None = None,
    thread_relates_to: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    Constructs and returns a dictionary representing the matrix text content with optional
    HTML formatting and reference to an existing event for replacement. This function is
    primarily used to create content payloads compatible with the Matrix messaging protocol.

    :param text: The plain text content to include in the message.
    :type text: str
    :param event_id: Optional ID of the event to replace. If provided, the function will
        include information indicating that the message is a replacement of the specified
        event.
    :type event_id: str | None
    :param thread_relates_to: Optional Matrix thread relation metadata. For edits this is
        stored in ``m.new_content`` so the replacement remains in the same thread.
    :type thread_relates_to: dict[str, object] | None
    :return: A dictionary containing the matrix text content, potentially enriched with
        HTML formatting and replacement metadata if applicable.
    :rtype: dict[str, object]
    """
    content: dict[str, object] = {"msgtype": "m.text", "body": text, "m.mentions": {}}
    if html := _render_markdown_html(text):
        content["format"] = MATRIX_HTML_FORMAT
        content["formatted_body"] = html
    if event_id:
        content["m.new_content"] = {
            "body": text,
            "msgtype": "m.text",
        }
        content["m.relates_to"] = {
            "rel_type": "m.replace",
            "event_id": event_id,
        }
        if thread_relates_to:
            content["m.new_content"]["m.relates_to"] = thread_relates_to
    elif thread_relates_to:
        content["m.relates_to"] = thread_relates_to

    return content


class _NioLoguruHandler(logging.Handler):
    """Route matrix-nio stdlib logs into Loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame, depth = frame.f_back, depth + 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _configure_nio_logging_bridge() -> None:
    """Bridge matrix-nio logs to Loguru (idempotent)."""
    nio_logger = logging.getLogger("nio")
    if not any(isinstance(h, _NioLoguruHandler) for h in nio_logger.handlers):
        nio_logger.handlers = [_NioLoguruHandler()]
        nio_logger.propagate = False


class MatrixChannel(BaseChannel):
    """Matrix (Element) channel using long-polling sync."""

    name = "matrix"
    display_name = "Matrix"
    _STREAM_EDIT_INTERVAL = 2  # min seconds between edit_message_text calls
    monotonic_time = time.monotonic

    @classmethod
    def default_config(cls) -> dict[str, Any]:
        return MatrixConfig().model_dump(by_alias=True)

    def __init__(
        self,
        config: Any,
        bus: MessageBus,
        *,
        restrict_to_workspace: bool = False,
        workspace: str | Path | None = None,
    ):
        if isinstance(config, dict):
            config = MatrixConfig.model_validate(config)
        super().__init__(config, bus)
        self.config: MatrixConfig | MatrixInstanceConfig = config
        self.client: AsyncClient | None = None
        self._sync_task: asyncio.Task | None = None
        self._typing_tasks: dict[str, asyncio.Task] = {}
        self._direct_peers: set[tuple[str, str]] = set()
        self._direct_invites: dict[str, str] = {}
        self._direct_invites_path: Path | None = None
        self._restrict_to_workspace = restrict_to_workspace
        self._workspace = Path(workspace).expanduser() if workspace is not None else None
        self._server_upload_limit_bytes: int | None = None
        self._server_upload_limit_checked = False
        self._stream_bufs: StreamBuffers[_StreamBuf] = StreamBuffers()

    def _get_store_path(self) -> Path:
        """Return the Matrix sync/encryption store path for this channel instance."""
        base = get_data_dir() / "matrix-store"
        instance_name = getattr(self.config, "name", "") or (
            self.name.split("/", 1)[1] if "/" in self.name else ""
        )
        if not instance_name:
            return base
        return base / safe_filename(instance_name)

    async def start(self) -> None:
        """Start Matrix client and begin sync loop."""
        if self._running:
            return
        self._running = True
        self._sync_task = asyncio.create_task(self._run_client())
        try:
            await self._sync_task
        finally:
            if self._running:
                await self.stop()

    async def _run_client(self) -> None:
        _configure_nio_logging_bridge()

        store_path = self._get_store_path()
        store_path.mkdir(parents=True, exist_ok=True)
        self.store_path = store_path
        self.session_path = store_path / "session.json"
        self._direct_invites_path = store_path / "direct-invites.json"
        self._load_direct_invites()

        self.client = AsyncClient(
            homeserver=self.config.homeserver,
            user=self.config.user_id,
            store_path=self.store_path,
            config=AsyncClientConfig(
                store_sync_tokens=True, encryption_enabled=self.config.e2ee_enabled
            ),
        )

        self._register_event_callbacks()
        self._register_response_callbacks()

        if not self.config.e2ee_enabled:
            logger.warning("Matrix E2EE disabled; encrypted rooms may be undecryptable.")

        if self.config.password:
            if self.config.access_token or self.config.device_id:
                logger.warning(
                    "Password-based Matrix login active; access_token and device_id fields will be ignored."
                )

            create_new_session = True
            if self.session_path.exists():
                logger.info(
                    "Found session.json at {}; attempting to use existing session...",
                    self.session_path,
                )
                try:
                    with open(self.session_path, encoding="utf-8") as f:
                        session = json.load(f)
                    self.client.user_id = self.config.user_id
                    self.client.access_token = session["access_token"]
                    self.client.device_id = session["device_id"]
                    self.client.load_store()
                    logger.info("Successfully loaded from existing session")
                    create_new_session = False
                except Exception as e:
                    logger.warning("Failed to load from existing session: {}", e)
                    logger.info("Falling back to password login...")

            if create_new_session:
                logger.info("Using password login...")
                resp = await self.client.login(self.config.password)
                if isinstance(resp, LoginResponse):
                    logger.info("Logged in using a password; saving details to disk")
                    self._write_session_to_disk(resp)
                else:
                    logger.error("Failed to log in: {}", resp)
                    return

        elif self.config.access_token and self.config.device_id:
            try:
                self.client.user_id = self.config.user_id
                self.client.access_token = self.config.access_token
                self.client.device_id = self.config.device_id
                self.client.load_store()
                logger.info("Successfully loaded from existing session")
            except Exception as e:
                logger.warning("Failed to load from existing session: {}", e)

        else:
            logger.warning(
                "Unable to load a Matrix session due to missing password, access_token, or device_id; encryption may not work"
            )
            return

        # Incremental sync may start after the last m.direct event. Load the account
        # mapping before delivering the first message; a missing mapping fails closed.
        self._direct_peers.clear()
        try:
            async with asyncio.timeout(5):
                rooms = await self.client.list_direct_rooms()
            self._set_direct_rooms(getattr(rooms, "rooms", None))
        except Exception:
            logger.warning("Matrix direct-room mapping unavailable")
        await self._sync_loop()

    async def stop(self) -> None:
        """Stop the Matrix channel with graceful sync shutdown."""
        self._stream_bufs.clear()
        self._running = False
        for room_id in list(self._typing_tasks):
            await self._stop_typing_keepalive(room_id, clear_typing=False)
        if self.client:
            self.client.stop_sync_forever()
        if self._sync_task and not self._sync_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._sync_task), timeout=self.config.sync_stop_grace_seconds
                )
            except (TimeoutError, asyncio.CancelledError):
                self._sync_task.cancel()
                try:
                    await self._sync_task
                except asyncio.CancelledError:
                    pass
        if self.client:
            await self.client.close()
            self.client = None
        self._sync_task = None

    def _write_session_to_disk(self, resp: LoginResponse) -> None:
        """Save login session to disk for persistence across restarts."""
        session = {
            "access_token": resp.access_token,
            "device_id": resp.device_id,
        }
        try:
            _write_text_atomic(self.session_path, json.dumps(session, indent=2), mode_mask=0o600)
            logger.info("Session saved to {}", self.session_path)
        except Exception as e:
            logger.warning("Failed to save session: {}", e)

    def _collect_outbound_media_candidates(self, media: list[str]) -> list[Path]:
        """Deduplicate and resolve outbound attachment paths."""
        seen: set[str] = set()
        candidates: list[Path] = []
        for raw in media:
            if not isinstance(raw, str) or not raw.strip():
                continue
            path = Path(raw.strip())
            resolved = self.resolve_outbound_media(path)
            key = str(resolved or path)
            if key not in seen:
                seen.add(key)
                candidates.append(path)
        return candidates

    @staticmethod
    def _build_outbound_attachment_content(
        *,
        filename: str,
        mime: str,
        size_bytes: int,
        mxc_url: str,
        encryption_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build Matrix content payload for an uploaded file/image/audio/video."""
        prefix = mime.split("/")[0]
        msgtype = {"image": "m.image", "audio": "m.audio", "video": "m.video"}.get(prefix, "m.file")
        content: dict[str, Any] = {
            "msgtype": msgtype,
            "body": filename,
            "filename": filename,
            "info": {"mimetype": mime, "size": size_bytes},
            "m.mentions": {},
        }
        if encryption_info:
            content["file"] = {**encryption_info, "url": mxc_url}
        else:
            content["url"] = mxc_url
        return content

    def _is_encrypted_room(self, room_id: str) -> bool:
        if not self.client:
            return False
        room = getattr(self.client, "rooms", {}).get(room_id)
        return bool(getattr(room, "encrypted", False))

    async def _send_room_content(
        self, room_id: str, content: dict[str, Any]
    ) -> RoomSendResponse | RoomSendError:
        """Send m.room.message with E2EE options."""
        if not self.client:
            raise RuntimeError("Matrix client is not initialized")
        kwargs: dict[str, Any] = {
            "room_id": room_id,
            "message_type": "m.room.message",
            "content": content,
        }

        if self.config.e2ee_enabled:
            kwargs["ignore_unverified_devices"] = True
        return await self.client.room_send(**kwargs)

    @staticmethod
    def _raise_for_room_send_error(
        response: RoomSendResponse | RoomSendError | None,
        *,
        operation: str,
    ) -> None:
        """Turn SDK error/empty responses into retryable delivery failures."""
        if isinstance(response, RoomSendError):
            raise RuntimeError(f"Matrix {operation} was not delivered: {response}")
        if response is None:
            raise RuntimeError(f"Matrix {operation} returned no delivery response")

    async def _resolve_server_upload_limit_bytes(self) -> int | None:
        """Query homeserver upload limit once per channel lifecycle."""
        if self._server_upload_limit_checked:
            return self._server_upload_limit_bytes
        self._server_upload_limit_checked = True
        if not self.client:
            return None
        try:
            response = await self.client.content_repository_config()
        except Exception:
            return None
        upload_size = getattr(response, "upload_size", None)
        if isinstance(upload_size, int) and upload_size > 0:
            self._server_upload_limit_bytes = upload_size
            return upload_size
        return None

    async def _effective_media_limit_bytes(self) -> int:
        """min(local config, server advertised) — 0 blocks all uploads."""
        local_limit = max(int(self.config.max_media_bytes), 0)
        server_limit = await self._resolve_server_upload_limit_bytes()
        if server_limit is None:
            return local_limit
        return min(local_limit, server_limit) if local_limit else 0

    async def _upload_and_send_attachment(
        self,
        room_id: str,
        path: Path,
        limit_bytes: int,
        relates_to: dict[str, Any] | None = None,
    ) -> str | None:
        """Upload one local file to Matrix and send it as a media message. Returns failure marker or None."""
        if not self.client:
            return _ATTACH_UPLOAD_FAILED.format(path.name or _DEFAULT_ATTACH_NAME)

        resolved = self.resolve_outbound_media(path)
        filename = safe_filename((resolved or path).name) or _DEFAULT_ATTACH_NAME
        fail = _ATTACH_UPLOAD_FAILED.format(filename)

        if resolved is None:
            return fail
        try:
            size_bytes = resolved.stat().st_size
        except OSError:
            return fail
        if limit_bytes <= 0 or size_bytes > limit_bytes:
            return _ATTACH_TOO_LARGE.format(filename)

        mime = mimetypes.guess_type(filename, strict=False)[0] or "application/octet-stream"
        try:
            with resolved.open("rb") as f:
                upload_result = await self.client.upload(
                    f,
                    content_type=mime,
                    filename=filename,
                    encrypt=self.config.e2ee_enabled and self._is_encrypted_room(room_id),
                    filesize=size_bytes,
                )
        except Exception:
            return fail

        upload_response = upload_result[0] if isinstance(upload_result, tuple) else upload_result
        encryption_info = (
            upload_result[1]
            if isinstance(upload_result, tuple) and isinstance(upload_result[1], dict)
            else None
        )
        if isinstance(upload_response, UploadError):
            return fail
        mxc_url = getattr(upload_response, "content_uri", None)
        if not isinstance(mxc_url, str) or not mxc_url.startswith("mxc://"):
            return fail

        content = self._build_outbound_attachment_content(
            filename=filename,
            mime=mime,
            size_bytes=size_bytes,
            mxc_url=mxc_url,
            encryption_info=encryption_info,
        )
        if relates_to:
            content["m.relates_to"] = relates_to
        try:
            response = await self._send_room_content(room_id, content)
            self._raise_for_room_send_error(response, operation="attachment")
        except Exception:
            return fail
        return None

    async def send(self, msg: OutboundMessage) -> None:
        """Send outbound content; clear typing for non-progress messages."""
        if "_proactive_private_peer" in msg.metadata and not self.permits_private_proactive(
            msg.chat_id, msg.metadata["_proactive_private_peer"]
        ):
            raise NonRetriableSendError("Private Matrix delivery audience is no longer confirmed")
        if not self.client:
            raise RuntimeError("Matrix client is not initialized")
        text = msg.content or ""
        candidates = self._collect_outbound_media_candidates(msg.media)
        relates_to = self._build_thread_relates_to(msg.metadata)
        metadata = msg.metadata or {}
        try:
            failures: list[str] = []
            if candidates:
                limit_bytes = await self._effective_media_limit_bytes()
                for path in candidates:
                    if fail := await self._upload_and_send_attachment(
                        room_id=msg.chat_id,
                        path=path,
                        limit_bytes=limit_bytes,
                        relates_to=relates_to,
                    ):
                        failures.append(fail)
            if failures:
                text = (
                    f"{text.rstrip()}\n{chr(10).join(failures)}"
                    if text.strip()
                    else "\n".join(failures)
                )
            if text or not candidates:
                content = _build_matrix_text_content(text)
                if relates_to:
                    content["m.relates_to"] = relates_to
                response = await self._send_room_content(msg.chat_id, content)
                self._raise_for_room_send_error(response, operation="message")
        finally:
            if not metadata.get("_progress") and not metadata.get("_inbound_busy"):
                await self._stop_typing_keepalive(msg.chat_id, clear_typing=True)

    async def send_delta(
        self, chat_id: str, delta: str, metadata: dict[str, Any] | None = None
    ) -> None:
        if not self.client:
            raise RuntimeError("Matrix client is not initialized")
        meta = metadata or {}
        key = stream_buffer_key(chat_id, meta)
        relates_to = self._build_thread_relates_to(metadata)

        if meta.get("_stream_end"):
            buf = self._stream_bufs.get(key)
            if not buf:
                return
            if not buf.text:
                self._stream_bufs.pop(key, None)
                return

            await self._stop_typing_keepalive(chat_id, clear_typing=True)

            content = _build_matrix_text_content(
                buf.text,
                buf.event_id,
                thread_relates_to=relates_to,
            )
            response = await self._send_room_content(chat_id, content)
            self._raise_for_room_send_error(response, operation="final stream message")
            self._stream_bufs.pop(key, None)
            return

        buf = self._stream_bufs.get(key)
        if buf is None:
            buf = _StreamBuf()
            self._stream_bufs[key] = buf
        buf.append_delta(delta, meta.get("_delivery_id"))

        if not buf.text.strip():
            return

        now = self.monotonic_time()

        if not buf.last_edit or (now - buf.last_edit) >= self._STREAM_EDIT_INTERVAL:
            try:
                content = _build_matrix_text_content(
                    buf.text,
                    buf.event_id,
                    thread_relates_to=relates_to,
                )
                response = await self._send_room_content(chat_id, content)
                self._raise_for_room_send_error(response, operation="stream message")
                buf.last_edit = now
                if not buf.event_id and isinstance(response, RoomSendResponse):
                    # we are editing the same message all the time, so only the first time the event id needs to be set
                    buf.event_id = response.event_id
            except Exception:
                await self._stop_typing_keepalive(chat_id, clear_typing=True)
                raise

    def _register_event_callbacks(self) -> None:
        self.client.add_event_callback(self._on_message, RoomMessageText)
        self.client.add_event_callback(self._on_media_message, MATRIX_MEDIA_EVENT_FILTER)
        self.client.add_event_callback(self._on_room_invite, InviteEvent)

    def _register_response_callbacks(self) -> None:
        self.client.add_response_callback(self._on_sync_error, SyncError)
        self.client.add_response_callback(self._on_join_error, JoinError)
        self.client.add_response_callback(self._on_send_error, RoomSendError)
        self.client.add_response_callback(self._on_sync_invite_fallback, SyncResponse)

    def _log_response_error(self, label: str, response: Any) -> None:
        """Log Matrix response errors — auth errors at ERROR level, rest at WARNING."""
        code = getattr(response, "status_code", None)
        is_auth = code in {"M_UNKNOWN_TOKEN", "M_FORBIDDEN", "M_UNAUTHORIZED"}
        is_fatal = is_auth or getattr(response, "soft_logout", False)
        (logger.error if is_fatal else logger.warning)("Matrix {} failed: {}", label, response)

    async def _on_sync_error(self, response: SyncError) -> None:
        self._log_response_error("sync", response)

    async def _on_join_error(self, response: JoinError) -> None:
        self._log_response_error("join", response)

    async def _on_send_error(self, response: RoomSendError) -> None:
        self._log_response_error("send", response)

    async def _set_typing(self, room_id: str, typing: bool) -> None:
        """Best-effort typing indicator update."""
        if not self.client:
            return
        try:
            response = await self.client.room_typing(
                room_id=room_id, typing_state=typing, timeout=TYPING_NOTICE_TIMEOUT_MS
            )
            if isinstance(response, RoomTypingError):
                logger.debug("Matrix typing failed for {}: {}", room_id, response)
        except Exception:
            pass

    async def _start_typing_keepalive(self, room_id: str) -> None:
        """Start periodic typing refresh (spec-recommended keepalive)."""
        if (task := self._typing_tasks.get(room_id)) is not None and not task.done():
            return
        if not self._running:
            await self._set_typing(room_id, True)
            return

        async def loop() -> None:
            try:
                while self._running:
                    await self._set_typing(room_id, True)
                    await asyncio.sleep(TYPING_KEEPALIVE_INTERVAL_MS / 1000)
            except asyncio.CancelledError:
                pass

        # Track the initial request too: finishing this turn can cancel an outstanding
        # typing update before clearing it, without leaving a late keepalive.
        self._typing_tasks[room_id] = asyncio.create_task(loop())

    async def _stop_typing_keepalive(self, room_id: str, *, clear_typing: bool) -> None:
        if task := self._typing_tasks.pop(room_id, None):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if clear_typing:
            await self._set_typing(room_id, False)

    async def _sync_loop(self) -> None:
        while self._running:
            try:
                await self.client.sync_forever(timeout=30000, full_state=True)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(2)

    async def _join_room_safe(self, room_id: str) -> bool:
        """Join with a non-empty JSON body for strict Matrix homeservers."""
        if not self.client:
            return False
        method, path = Api.join(self.client.access_token, room_id)
        try:
            response = cast(
                JoinResponse | JoinError,
                await self.client._send(  # type: ignore[attr-defined]
                    JoinResponse,
                    method,
                    path,
                    data="{}",
                ),
            )
        except Exception:
            logger.exception("Matrix join request failed for {}", room_id)
            return False
        if isinstance(response, JoinError):
            logger.error("Matrix auto-join failed for {}: {}", room_id, response)
            return False
        logger.info("Matrix auto-join succeeded for {}", room_id)
        return True

    async def _on_sync_invite_fallback(self, response: SyncResponse) -> None:
        """Retry an allowed invite found in the same sync response."""
        for event in getattr(response, "account_data_events", ()):
            if getattr(event, "type", None) == "m.direct":
                self._set_direct_rooms(event.content)
        rooms = getattr(response, "rooms", None)
        invites = getattr(rooms, "invite", None)
        if not invites:
            return
        for room_id, invite_info in invites.items():
            for event in cast(list[Any], getattr(invite_info, "invite_state", ())):
                sender = getattr(event, "sender", None)
                if sender and self.is_allowed(cast(str, sender)):
                    await self._join_room_safe(room_id)
                    break

    async def _on_room_invite(self, room: MatrixRoom, event: InviteEvent) -> None:
        if self.is_allowed(event.sender):
            if (
                getattr(event, "membership", None) == "invite"
                and getattr(event, "state_key", None) == self.config.user_id
                and getattr(event, "content", {}).get("is_direct") is True
            ):
                self._remember_direct_invite(room.room_id, event.sender)
            await self._join_room_safe(room.room_id)

    def _load_direct_invites(self) -> None:
        """Homeservers need not mirror the inviter's is_direct flag into our m.direct."""
        self._direct_invites = {}
        if self._direct_invites_path is None:
            return
        try:
            data = json.loads(self._direct_invites_path.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and data.get("homeserver") == self.config.homeserver
                and data.get("user_id") == self.config.user_id
                and isinstance(data.get("rooms"), dict)
            ):
                self._direct_invites = {
                    room: peer for room, peer in data["rooms"].items() if isinstance(peer, str)
                }
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            logger.warning("Matrix direct invite history unavailable")

    def _remember_direct_invite(self, room_id: str, peer: str) -> None:
        if self._direct_invites.get(room_id) == peer:
            return
        self._direct_invites[room_id] = peer
        if self._direct_invites_path is not None:
            try:
                _write_text_atomic(
                    self._direct_invites_path,
                    json.dumps(
                        {
                            "homeserver": self.config.homeserver,
                            "user_id": self.config.user_id,
                            "rooms": self._direct_invites,
                        }
                    ),
                    mode_mask=0o600,
                )
            except OSError:
                logger.warning("Could not persist Matrix direct invite history")

    def _set_direct_rooms(self, rooms: Any) -> None:
        self._direct_peers = {
            (room_id, peer)
            for peer, room_ids in (rooms.items() if isinstance(rooms, dict) else ())
            if isinstance(peer, str) and isinstance(room_ids, list)
            for room_id in room_ids
            if isinstance(room_id, str)
        }

    def _is_direct_room(self, room: MatrixRoom) -> bool:
        count = getattr(room, "member_count", None)
        return isinstance(count, int) and count <= 2

    def _is_bot_mentioned(self, event: RoomMessage) -> bool:
        """Check m.mentions payload for bot mention."""
        source = getattr(event, "source", None)
        if not isinstance(source, dict):
            return False
        mentions = (source.get("content") or {}).get("m.mentions")
        if not isinstance(mentions, dict):
            return False
        user_ids = mentions.get("user_ids")
        if isinstance(user_ids, list) and self.config.user_id in user_ids:
            return True
        return bool(self.config.allow_room_mentions and mentions.get("room") is True)

    def _should_process_message(self, room: MatrixRoom, event: RoomMessage) -> bool:
        """Apply sender and room policy checks."""
        if not self.is_allowed(event.sender):
            return False
        if self._is_direct_room(room):
            return True
        policy = self.config.group_policy
        if policy == "open":
            return True
        if policy == "allowlist":
            return room.room_id in (self.config.group_allow_from or [])
        if policy == "mention":
            return self._is_bot_mentioned(event)
        return False

    def _media_dir(self) -> Path:
        base = get_data_dir() / "media" / "matrix"
        instance_name = getattr(self.config, "name", "") or (
            self.name.split("/", 1)[1] if "/" in self.name else ""
        )
        media_dir = base / safe_filename(instance_name) if instance_name else base
        media_dir.mkdir(parents=True, exist_ok=True)
        return media_dir

    @staticmethod
    def _event_source_content(event: RoomMessage) -> dict[str, Any]:
        source = getattr(event, "source", None)
        if not isinstance(source, dict):
            return {}
        content = source.get("content")
        return content if isinstance(content, dict) else {}

    def _event_thread_root_id(self, event: RoomMessage) -> str | None:
        relates_to = self._event_source_content(event).get("m.relates_to")
        if not isinstance(relates_to, dict) or relates_to.get("rel_type") != "m.thread":
            return None
        root_id = relates_to.get("event_id")
        return root_id if isinstance(root_id, str) and root_id else None

    def _thread_metadata(self, event: RoomMessage) -> dict[str, str] | None:
        if not (root_id := self._event_thread_root_id(event)):
            return None
        meta: dict[str, str] = {"thread_root_event_id": root_id}
        if isinstance(reply_to := getattr(event, "event_id", None), str) and reply_to:
            meta["thread_reply_to_event_id"] = reply_to
        return meta

    def _thread_session_key(self, room_id: str, event: RoomMessage) -> str | None:
        """Keep each Matrix thread's conversation history independent."""
        if not (root_id := self._event_thread_root_id(event)):
            return None
        return f"{self.name}:{room_id}:thread:{root_id}"

    @staticmethod
    def _build_thread_relates_to(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
        if not metadata:
            return None
        root_id = metadata.get("thread_root_event_id")
        if not isinstance(root_id, str) or not root_id:
            return None
        reply_to = metadata.get("thread_reply_to_event_id") or metadata.get("event_id")
        if not isinstance(reply_to, str) or not reply_to:
            return None
        return {
            "rel_type": "m.thread",
            "event_id": root_id,
            "m.in_reply_to": {"event_id": reply_to},
            "is_falling_back": True,
        }

    def _event_attachment_type(self, event: MatrixMediaEvent) -> str:
        msgtype = self._event_source_content(event).get("msgtype")
        return _MSGTYPE_MAP.get(msgtype, "file")

    @staticmethod
    def _is_encrypted_media_event(event: MatrixMediaEvent) -> bool:
        return (
            isinstance(getattr(event, "key", None), dict)
            and isinstance(getattr(event, "hashes", None), dict)
            and isinstance(getattr(event, "iv", None), str)
        )

    def _event_declared_size_bytes(self, event: MatrixMediaEvent) -> int | None:
        info = self._event_source_content(event).get("info")
        size = info.get("size") if isinstance(info, dict) else None
        return size if isinstance(size, int) and size >= 0 else None

    def _event_mime(self, event: MatrixMediaEvent) -> str | None:
        info = self._event_source_content(event).get("info")
        if isinstance(info, dict) and isinstance(m := info.get("mimetype"), str) and m:
            return m
        m = getattr(event, "mimetype", None)
        return m if isinstance(m, str) and m else None

    def _event_filename(self, event: MatrixMediaEvent, attachment_type: str) -> str:
        body = getattr(event, "body", None)
        if isinstance(body, str) and body.strip():
            if candidate := safe_filename(Path(body).name):
                return candidate
        return _DEFAULT_ATTACH_NAME if attachment_type == "file" else attachment_type

    def _build_attachment_path(
        self, event: MatrixMediaEvent, attachment_type: str, filename: str, mime: str | None
    ) -> Path:
        safe_name = safe_filename(Path(filename).name) or _DEFAULT_ATTACH_NAME
        suffix = Path(safe_name).suffix
        if not suffix and mime:
            if guessed := mimetypes.guess_extension(mime, strict=False):
                safe_name, suffix = f"{safe_name}{guessed}", guessed
        stem = (Path(safe_name).stem or attachment_type)[:72]
        suffix = suffix[:16]
        event_id = safe_filename(str(getattr(event, "event_id", "") or "evt").lstrip("$"))
        event_prefix = (event_id[:24] or "evt").strip("_")
        return self._media_dir() / f"{event_prefix}_{stem}{suffix}"

    async def _download_media_bytes(self, mxc_url: str) -> bytes | None:
        if not self.client:
            return None
        response = await self.client.download(mxc=mxc_url)
        if isinstance(response, DownloadError):
            logger.warning("Matrix download failed for {}: {}", mxc_url, response)
            return None
        body = getattr(response, "body", None)
        if isinstance(body, (bytes, bytearray)):
            return bytes(body)
        if isinstance(response, MemoryDownloadResponse):
            return bytes(response.body)
        if isinstance(body, (str, Path)):
            path = Path(body)
            if path.is_file():
                try:
                    return path.read_bytes()
                except OSError:
                    return None
        return None

    def _decrypt_media_bytes(self, event: MatrixMediaEvent, ciphertext: bytes) -> bytes | None:
        key_obj, hashes, iv = (
            getattr(event, "key", None),
            getattr(event, "hashes", None),
            getattr(event, "iv", None),
        )
        key = key_obj.get("k") if isinstance(key_obj, dict) else None
        sha256 = hashes.get("sha256") if isinstance(hashes, dict) else None
        if not all(isinstance(v, str) for v in (key, sha256, iv)):
            return None
        try:
            return decrypt_attachment(ciphertext, key, sha256, iv)
        except (EncryptionError, ValueError, TypeError):
            logger.warning("Matrix decrypt failed for event {}", getattr(event, "event_id", ""))
            return None

    async def _fetch_media_attachment(
        self,
        room: MatrixRoom,
        event: MatrixMediaEvent,
    ) -> tuple[dict[str, Any] | None, str]:
        """Download, decrypt if needed, and persist a Matrix attachment."""
        atype = self._event_attachment_type(event)
        mime = self._event_mime(event)
        filename = self._event_filename(event, atype)
        mxc_url = getattr(event, "url", None)
        fail = _ATTACH_FAILED.format(filename)

        if not isinstance(mxc_url, str) or not mxc_url.startswith("mxc://"):
            return None, fail

        limit_bytes = await self._effective_media_limit_bytes()
        declared = self._event_declared_size_bytes(event)
        if declared is not None and declared > limit_bytes:
            return None, _ATTACH_TOO_LARGE.format(filename)

        downloaded = await self._download_media_bytes(mxc_url)
        if downloaded is None:
            return None, fail

        encrypted = self._is_encrypted_media_event(event)
        data = downloaded
        if encrypted:
            if (data := self._decrypt_media_bytes(event, downloaded)) is None:
                return None, fail

        if len(data) > limit_bytes:
            return None, _ATTACH_TOO_LARGE.format(filename)

        path = self._build_attachment_path(event, atype, filename, mime)
        try:
            path.write_bytes(data)
        except OSError:
            return None, fail

        attachment = {
            "type": atype,
            "mime": mime,
            "filename": filename,
            "event_id": str(getattr(event, "event_id", "") or ""),
            "encrypted": encrypted,
            "size_bytes": len(data),
            "path": str(path),
            "mxc_url": mxc_url,
        }
        return attachment, _ATTACH_MARKER.format(path)

    def _private_room_for_peer(self, room: MatrixRoom, peer: str) -> bool:
        return (
            (
                (room.room_id, peer) in self._direct_peers
                or self._direct_invites.get(room.room_id) == peer
            )
            and getattr(room, "member_count", None) == 2
            and getattr(room, "join_rule", None) == "invite"
            and getattr(room, "history_visibility", None) != "world_readable"
        )

    def permits_private_proactive(self, room_id: str, peer: str | None) -> bool:
        """Require the same partner in a currently synchronized private room."""
        room = self.client.rooms.get(room_id) if self.client is not None else None
        return bool(
            peer and room and peer in room.users and self._private_room_for_peer(room, peer)
        )

    def _base_metadata(self, room: MatrixRoom, event: RoomMessage) -> dict[str, Any]:
        private = self._private_room_for_peer(room, event.sender)
        meta: dict[str, Any] = {
            "room": getattr(room, "display_name", room.room_id),
            "is_group": not private,
        }
        if isinstance(eid := getattr(event, "event_id", None), str) and eid:
            meta["event_id"] = eid
        if thread := self._thread_metadata(event):
            meta.update(thread)
        return meta

    async def _on_message(self, room: MatrixRoom, event: RoomMessageText) -> None:
        if event.sender == self.config.user_id or not self._should_process_message(room, event):
            return
        accepted = await self._handle_message(
            sender_id=event.sender,
            chat_id=room.room_id,
            content=event.body,
            metadata=self._base_metadata(room, event),
            session_key=self._thread_session_key(room.room_id, event),
        )
        if accepted:
            await self._start_typing_keepalive(room.room_id)

    async def _on_media_message(self, room: MatrixRoom, event: MatrixMediaEvent) -> None:
        if event.sender == self.config.user_id or not self._should_process_message(room, event):
            return
        attachment, marker = await self._fetch_media_attachment(room, event)
        parts: list[str] = []
        if isinstance(body := getattr(event, "body", None), str) and body.strip():
            parts.append(body.strip())

        if attachment and attachment.get("type") == "audio":
            transcription = await self.transcribe_audio(attachment["path"])
            if transcription:
                parts.append(f"[transcription: {transcription}]")
            else:
                parts.append(marker)
        elif marker:
            parts.append(marker)

        meta = self._base_metadata(room, event)
        meta["attachments"] = [attachment] if attachment else []
        accepted = await self._handle_message(
            sender_id=event.sender,
            chat_id=room.room_id,
            content="\n".join(parts),
            media=[attachment["path"]] if attachment else [],
            metadata=meta,
            session_key=self._thread_session_key(room.room_id, event),
        )
        if accepted:
            await self._start_typing_keepalive(room.room_id)
