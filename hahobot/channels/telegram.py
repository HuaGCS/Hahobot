"""Telegram channel implementation using python-telegram-bot."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from loguru import logger
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReactionTypeEmoji,
    ReplyParameters,
    Update,
)
from telegram.error import BadRequest, InvalidToken, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import BaseRequest, HTTPXRequest

from hahobot.agent.i18n import (
    help_lines,
    normalize_language_code,
    telegram_command_descriptions,
    text,
)
from hahobot.bus.events import OutboundMessage
from hahobot.bus.queue import MessageBus
from hahobot.channels.base import BaseChannel
from hahobot.command.catalog import (
    normalize_telegram_command_text,
    telegram_forwardable_commands,
    telegram_menu_specs,
)
from hahobot.config.paths import get_media_dir
from hahobot.config.schema import TelegramConfig, TelegramInstanceConfig
from hahobot.security.network import validate_url_target

TELEGRAM_MAX_MESSAGE_LEN = 4000  # Telegram message character limit
TELEGRAM_HTML_MAX_LEN = 4096  # Telegram's rendered HTML payload limit
TELEGRAM_REPLY_CONTEXT_MAX_LEN = (
    TELEGRAM_MAX_MESSAGE_LEN  # Max length for reply context in user message
)

# A healthy getUpdates long poll completes every few seconds even when idle.
# PTB retries transport failures internally, so detect a pool that has stopped
# completing round trips and rebuild the whole application around fresh pools.
POLL_STALE_SECONDS = 120.0
POLL_WATCH_INTERVAL = 1.0
RESTART_BACKOFF_INITIAL_SECONDS = 5.0
RESTART_BACKOFF_MAX_SECONDS = 300.0
APP_RESTART_SEND_WAIT_SECONDS = 2.0
TEARDOWN_STEP_TIMEOUT_SECONDS = 5.0
TYPING_MAX_SECONDS = 300.0
_URL_USERINFO_RE = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)
_SENSITIVE_LIBRARY_LOG_LEVELS = {
    "telegram.Bot": logging.INFO,
    "telegram.ext.ExtBot": logging.INFO,
    # httpx logs full request URLs at INFO; Telegram embeds the bot token in
    # every Bot API URL. httpcore may include proxy credentials at DEBUG.
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
}


class _LivenessTrackedRequest(BaseRequest):
    """Wrap the getUpdates request pool and report completed round trips."""

    __slots__ = ("inner", "_on_round_trip")

    def __init__(self, inner: BaseRequest, on_round_trip: Callable[[], None]) -> None:
        super().__init__()
        self.inner = inner
        self._on_round_trip = on_round_trip

    @property
    def read_timeout(self) -> float | None:
        return self.inner.read_timeout

    async def initialize(self) -> None:
        await self.inner.initialize()

    async def shutdown(self) -> None:
        await self.inner.shutdown()

    async def do_request(self, *args: Any, **kwargs: Any) -> tuple[int, bytes]:
        result = await self.inner.do_request(*args, **kwargs)
        self._on_round_trip()
        return result


def _split_telegram_markdown(content: str, max_len: int) -> list[str]:
    """Split raw Telegram Markdown without leaving fenced code blocks unbalanced."""
    if not content:
        return []
    content = content.lstrip()
    if not content:
        return []
    if len(content) <= max_len:
        return [content]

    def fence_line(fence_pos: int) -> str:
        line_end = content.find("\n", fence_pos)
        if line_end < 0:
            return content[fence_pos:]
        return content[fence_pos:line_end]

    def split_inside_fenced_code_block(pos: int) -> tuple[bool, int, str]:
        if content[:pos].count("```") % 2 == 0:
            return False, -1, ""
        opening = content.rfind("```", 0, pos)
        if opening < 0:
            return True, -1, "```"
        return True, opening, fence_line(opening)

    chunks: list[str] = []
    while content:
        if len(content) <= max_len:
            chunks.append(content)
            break

        cut = content[:max_len]
        pos = cut.rfind("\n")
        if pos <= 0:
            pos = cut.rfind(" ")
        if pos <= 0:
            pos = max_len

        inside_code, opening, fence = split_inside_fenced_code_block(pos)
        if inside_code:
            if opening > 0:
                pos = opening
            else:
                closing = "\n```"
                min_code_pos = len(fence)
                if content.startswith(fence + "\n"):
                    min_code_pos += 1
                # A break on the opening fence line would re-emit the same
                # prefix forever. Re-cut inside the body or hard-cut when the
                # adaptive budget cannot fit both the body prefix and closer.
                if pos < min_code_pos:
                    if min_code_pos + len(closing) >= max_len:
                        chunks.append(content[:max_len])
                        content = content[max_len:].lstrip()
                        continue
                    budget = max_len - len(closing)
                    recut = content[:budget]
                    adjusted = recut.rfind("\n", min_code_pos)
                    if adjusted < min_code_pos:
                        adjusted = recut.rfind(" ", min_code_pos)
                    pos = adjusted if adjusted > min_code_pos else budget
                elif pos + len(closing) > max_len:
                    budget = max_len - len(closing)
                    if budget <= min_code_pos:
                        chunks.append(content[:max_len])
                        content = content[max_len:].lstrip()
                        continue
                    recut = content[:budget]
                    adjusted = recut.rfind("\n", min_code_pos)
                    if adjusted < min_code_pos:
                        adjusted = recut.rfind(" ", min_code_pos)
                    pos = adjusted if adjusted > min_code_pos else budget
                if pos <= min_code_pos:
                    chunks.append(content[:max_len])
                    content = content[max_len:].lstrip()
                    continue
                chunks.append(content[:pos] + closing)
                remainder = content[pos:]
                if remainder.startswith("\n"):
                    remainder = remainder[1:]
                content = f"{fence}\n{remainder}"
                continue

        chunks.append(content[:pos])
        content = content[pos:].lstrip()
    return chunks


def _escape_telegram_html(text: str) -> str:
    """Escape text for Telegram HTML parse mode."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _tool_hint_to_telegram_blockquote(text: str) -> str:
    """Render tool hints as an expandable blockquote (collapsed by default)."""
    return f"<blockquote expandable>{_escape_telegram_html(text)}</blockquote>" if text else ""


def _strip_md(s: str) -> str:
    """Strip markdown inline formatting from text."""
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"__(.+?)__", r"\1", s)
    s = re.sub(r"~~(.+?)~~", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return s.strip()


def _render_table_box(table_lines: list[str]) -> str:
    """Convert markdown pipe-table to compact aligned text for <pre> display."""

    def dw(s: str) -> int:
        return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)

    rows: list[list[str]] = []
    has_sep = False
    for line in table_lines:
        cells = [_strip_md(c) for c in line.strip().strip("|").split("|")]
        if all(re.match(r"^:?-+:?$", c) for c in cells if c):
            has_sep = True
            continue
        rows.append(cells)
    if not rows or not has_sep:
        return "\n".join(table_lines)

    ncols = max(len(r) for r in rows)
    for r in rows:
        r.extend([""] * (ncols - len(r)))
    widths = [max(dw(r[c]) for r in rows) for c in range(ncols)]

    def dr(cells: list[str]) -> str:
        return "  ".join(f"{c}{' ' * (w - dw(c))}" for c, w in zip(cells, widths, strict=False))

    out = [dr(rows[0])]
    out.append("  ".join("─" * w for w in widths))
    for row in rows[1:]:
        out.append(dr(row))
    return "\n".join(out)


def _markdown_to_telegram_html(text: str) -> str:
    """
    Convert markdown to Telegram-safe HTML.
    """
    if not text:
        return ""

    # 1. Extract and protect code blocks (preserve content from other processing)
    code_blocks: list[str] = []

    def save_code_block(m: re.Match) -> str:
        code_blocks.append(m.group(1))
        return f"\x00CB{len(code_blocks) - 1}\x00"

    text = re.sub(r"```(?:[^\n]*\n)?([\s\S]*?)```", save_code_block, text)

    # 1.5. Convert markdown tables to box-drawing (reuse code_block placeholders)
    lines = text.split("\n")
    rebuilt: list[str] = []
    li = 0
    while li < len(lines):
        if re.match(r"^\s*\|.+\|", lines[li]):
            tbl: list[str] = []
            while li < len(lines) and re.match(r"^\s*\|.+\|", lines[li]):
                tbl.append(lines[li])
                li += 1
            box = _render_table_box(tbl)
            if box != "\n".join(tbl):
                code_blocks.append(box)
                rebuilt.append(f"\x00CB{len(code_blocks) - 1}\x00")
            else:
                rebuilt.extend(tbl)
        else:
            rebuilt.append(lines[li])
            li += 1
    text = "\n".join(rebuilt)

    # 2. Extract and protect inline code
    inline_codes: list[str] = []

    def save_inline_code(m: re.Match) -> str:
        inline_codes.append(m.group(1))
        return f"\x00IC{len(inline_codes) - 1}\x00"

    text = re.sub(r"`([^`]+)`", save_inline_code, text)

    # 3. Headers # Title -> just the title text
    text = re.sub(r"^#{1,6}\s+(.+)$", r"\1", text, flags=re.MULTILINE)

    # 4. Blockquotes > text -> just the text (before HTML escaping)
    text = re.sub(r"^>\s*(.*)$", r"\1", text, flags=re.MULTILINE)

    # 5. Escape HTML special characters
    text = _escape_telegram_html(text)

    # 6. Links [text](url) - must be before bold/italic to handle nested cases
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)

    # 7. Bold **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # 8. Italic _text_ (avoid matching inside words like some_var_name)
    text = re.sub(r"(?<![a-zA-Z0-9])_([^_]+)_(?![a-zA-Z0-9])", r"<i>\1</i>", text)

    # 9. Strikethrough ~~text~~
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)

    # 10. Bullet lists - item -> • item
    text = re.sub(r"^[-*]\s+", "• ", text, flags=re.MULTILINE)

    # 11. Restore inline code with HTML tags
    for i, code in enumerate(inline_codes):
        # Escape HTML in code content
        escaped = _escape_telegram_html(code)
        text = text.replace(f"\x00IC{i}\x00", f"<code>{escaped}</code>")

    # 12. Restore code blocks with HTML tags
    for i, code in enumerate(code_blocks):
        # Escape HTML in code content
        escaped = _escape_telegram_html(code)
        text = text.replace(f"\x00CB{i}\x00", f"<pre><code>{escaped}</code></pre>")

    return text


def _split_telegram_markdown_html_chunks(
    content: str,
    max_html_len: int,
) -> list[tuple[str, str]]:
    """Return raw Markdown and rendered HTML chunks within Telegram's limit."""
    chunks: list[tuple[str, str]] = []
    pending = _split_telegram_markdown(content, TELEGRAM_MAX_MESSAGE_LEN)
    while pending:
        chunk = pending.pop(0)
        html = _markdown_to_telegram_html(chunk)
        if len(html) <= max_html_len:
            chunks.append((chunk, html))
            continue

        # HTML tags and escaped entities can make rendered text longer than
        # its raw Markdown. Re-split the Markdown instead of slicing HTML and
        # risking an invalid tag/entity boundary.
        next_limit = max(1, int(len(chunk) * max_html_len / len(html)) - 8)
        next_limit = min(next_limit, len(chunk) - 1)
        if next_limit <= 0:
            raise ValueError("A rendered Telegram HTML token exceeds the message limit")
        parts = _split_telegram_markdown(chunk, next_limit)
        if len(parts) == 1 and parts[0] == chunk:
            raise ValueError("Unable to split Telegram Markdown within the HTML limit")
        pending = parts + pending
    return chunks


_SEND_MAX_RETRIES = 3
_SEND_RETRY_BASE_DELAY = 0.5  # seconds, doubled each retry


@dataclass
class _StreamBuf:
    """Per-chat streaming accumulator for progressive message editing."""

    text: str = ""
    message_id: int | None = None
    last_edit: float = 0.0
    stream_id: str | None = None
    last_delivery_id: str | None = None
    overflow_chunks: list[tuple[str, str]] | None = None
    overflow_next_index: int = 0
    overflow_primary_applied: bool = False
    overflow_last_message_id: int | None = None


class TelegramChannel(BaseChannel):
    """
    Telegram channel using long polling.

    Simple and reliable - no webhook/public IP needed.
    """

    name = "telegram"
    display_name = "Telegram"

    @classmethod
    def default_config(cls) -> dict[str, object]:
        return TelegramConfig().model_dump(by_alias=True)

    def __init__(
        self,
        config: Any,
        bus: MessageBus,
        *,
        command_capabilities: Collection[str] | None = None,
    ):
        if isinstance(config, dict):
            config = TelegramConfig.model_validate(config)
        super().__init__(config, bus)
        self.config: TelegramConfig | TelegramInstanceConfig = config
        self._app: Application | None = None
        self._app_requests: list[BaseRequest] = []
        self._chat_ids: dict[str, int] = {}  # Map sender_id to chat_id for replies
        self._typing_tasks: dict[str, asyncio.Task] = {}  # chat_id -> typing loop task
        self._media_group_buffers: dict[str, dict] = {}
        self._media_group_tasks: dict[str, asyncio.Task] = {}
        self._message_threads: dict[tuple[str, int], int] = {}
        self._bot_user_id: int | None = None
        self._bot_username: str | None = None
        self._stream_bufs: dict[str, _StreamBuf] = {}  # chat_id -> streaming state
        self._command_capabilities = frozenset(command_capabilities or ())
        self._command_menu_registered = False
        self._command_refresh_task: asyncio.Task[None] | None = None
        self._last_poll_ok = 0.0
        self._app_ready = asyncio.Event()
        self._teardown_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._run_stop_event: asyncio.Event | None = None
        self._start_task: asyncio.Task[None] | None = None
        self._startup_task: asyncio.Task[None] | None = None

    def is_allowed(self, sender_id: str) -> bool:
        """Preserve Telegram's legacy id|username allowlist matching."""
        if super().is_allowed(sender_id):
            return True

        allow_list = getattr(self.config, "allow_from", [])
        if not allow_list or "*" in allow_list:
            return False

        sender_str = str(sender_id)
        if sender_str.count("|") != 1:
            return False

        sid, username = sender_str.split("|", 1)
        if not sid.isdigit() or not username:
            return False

        return sid in allow_list or username in allow_list

    @staticmethod
    def _normalize_telegram_command(content: str) -> str:
        """Map Telegram-safe command aliases back to canonical hahobot commands."""
        return normalize_telegram_command_text(content)

    @classmethod
    def _build_bot_commands(
        cls,
        language: str,
        *,
        capabilities: Collection[str] | None = None,
    ) -> list[BotCommand]:
        """Build localized command menu entries."""
        labels = telegram_command_descriptions(language)
        commands = [BotCommand("start", labels["start"])]
        commands.extend(
            BotCommand(spec.telegram_name(), labels[spec.telegram_name()])
            for spec in telegram_menu_specs(capabilities=capabilities)
        )
        return commands

    async def _register_bot_commands(
        self,
        capabilities: Collection[str],
        *,
        app: Application | None = None,
    ) -> bool:
        """Register both localized command menus for one capability snapshot."""
        target = app or self._app
        if target is None:
            return False
        try:
            await target.bot.set_my_commands(
                self._build_bot_commands("en", capabilities=capabilities)
            )
            await target.bot.set_my_commands(
                self._build_bot_commands("zh", capabilities=capabilities),
                language_code="zh-hans",
            )
            if target is self._app:
                self._command_menu_registered = True
            logger.debug("Telegram bot commands registered")
            return True
        except Exception as e:
            logger.warning("Failed to register bot commands: {}", self._safe_startup_error(e))
            return False

    def set_command_capabilities(self, capabilities: Collection[str]) -> None:
        """Hot-reload optional help/menu entries without restarting Telegram."""
        updated = frozenset(capabilities)
        if updated == self._command_capabilities:
            return
        self._command_capabilities = updated
        if not self._running or not self._command_menu_registered:
            return
        if self._command_refresh_task is None or self._command_refresh_task.done():
            task = asyncio.create_task(self._refresh_command_menu())
            self._command_refresh_task = task
            task.add_done_callback(self._command_refresh_finished)

    async def _refresh_command_menu(self) -> None:
        """Keep refreshing until the registered menu matches the latest config."""
        while self._running:
            capabilities = self._command_capabilities
            if not await self._register_bot_commands(capabilities):
                return
            if capabilities == self._command_capabilities:
                return

    def _command_refresh_finished(self, task: asyncio.Task[None]) -> None:
        if self._command_refresh_task is task:
            self._command_refresh_task = None
        if task.cancelled():
            return
        if error := task.exception():
            logger.warning(
                "Failed to refresh Telegram command capabilities: {}",
                self._safe_startup_error(error),
            )

    @staticmethod
    def _preferred_language(user) -> str:
        """Map Telegram's user language code to a supported locale."""
        return normalize_language_code(getattr(user, "language_code", None)) or "en"

    async def start(self) -> None:
        """Start the Telegram bot, rebuilding it whenever polling stalls."""
        if not self.config.token:
            logger.error("Telegram bot token not configured")
            return
        if self._running:
            return

        async with self._lifecycle_lock:
            if self._running:
                return
            owner_task = asyncio.current_task()
            stop_event = asyncio.Event()
            self._start_task = owner_task
            self._run_stop_event = stop_event
            self._running = True
            try:
                await self._supervise_polling()
            except asyncio.CancelledError:
                stop_event.set()
                self._running = False
                raise
            finally:
                stop_event.set()
                self._running = False
                try:
                    await self._teardown_app()
                finally:
                    if self._run_stop_event is stop_event:
                        self._run_stop_event = None
                    if self._start_task is owner_task:
                        self._start_task = None

    async def _supervise_polling(self) -> None:
        """Run startup/backoff/watchdog cycles until the channel is stopped."""

        backoff = RESTART_BACKOFF_INITIAL_SECONDS
        while self._running:
            try:
                await self._start_app()
            except InvalidToken:
                await self._teardown_app()
                self._running = False
                logger.error("Telegram bot token was rejected by the server")
                raise RuntimeError("Telegram bot token was rejected by the server") from None
            except Exception as exc:
                await self._teardown_app()
                if not self._running:
                    break
                summary = self._safe_startup_error(exc)
                if not self._is_transient_startup_error(exc):
                    self._running = False
                    logger.error("Telegram startup failed: {}", summary)
                    raise self._sanitized_startup_exception(exc, summary) from None
                retry_delay = self._startup_retry_delay(exc, backoff)
                logger.error(
                    "Telegram startup failed: {}; retrying in {:.0f}s",
                    summary,
                    retry_delay,
                )
                await self._idle(retry_delay)
                backoff = min(backoff * 2, RESTART_BACKOFF_MAX_SECONDS)
                continue

            backoff = RESTART_BACKOFF_INITIAL_SECONDS
            if not self._running:
                # stop() may have run while the application was being initialized.
                await self._teardown_app()
                break
            stalled = await self._watch_polling()
            if not stalled or not self._running:
                break
            logger.warning(
                "Telegram polling stalled: no getUpdates round trip for {:.0f}s; "
                "rebuilding connection pools",
                time.monotonic() - self._last_poll_ok,
            )
            await self._teardown_app()

    async def _start_app(self) -> None:
        """Run one cancellable startup operation and track it for stop()."""
        startup_task = asyncio.create_task(self._start_app_once())
        self._startup_task = startup_task
        try:
            await startup_task
        except asyncio.CancelledError:
            if self._running:
                raise
        finally:
            if self._startup_task is startup_task:
                self._startup_task = None

    async def _start_app_once(self) -> None:
        """Build, initialize, and start one Telegram application."""
        self._app_ready.clear()
        self._suppress_sensitive_library_logs()

        proxy = self.config.proxy or None

        # Separate pools so long-polling (getUpdates) never starves outbound sends.
        self._app_requests = []
        api_request = HTTPXRequest(
            connection_pool_size=self.config.connection_pool_size,
            pool_timeout=self.config.pool_timeout,
            connect_timeout=30.0,
            read_timeout=30.0,
            proxy=proxy,
        )
        self._app_requests.append(api_request)
        poll_request = HTTPXRequest(
            connection_pool_size=4,
            pool_timeout=self.config.pool_timeout,
            connect_timeout=30.0,
            read_timeout=30.0,
            proxy=proxy,
        )
        self._app_requests.append(poll_request)
        tracked_poll_request = _LivenessTrackedRequest(poll_request, self._note_poll_ok)
        builder = (
            Application.builder()
            .token(self.config.token)
            .request(api_request)
            .get_updates_request(tracked_poll_request)
        )
        app = builder.build()
        self._app = app
        app.add_error_handler(self._on_error)

        # Add command handlers
        app.add_handler(CommandHandler("start", self._on_start))
        for command_name in telegram_forwardable_commands():
            app.add_handler(CommandHandler(command_name, self._forward_command))
        app.add_handler(CommandHandler("help", self._on_help))
        if self.config.inline_keyboards:
            app.add_handler(CallbackQueryHandler(self._on_callback_query))

        # Add message handler for text, photos, voice, documents, and locations
        app.add_handler(
            MessageHandler(
                (
                    filters.TEXT
                    | filters.PHOTO
                    | filters.VOICE
                    | filters.AUDIO
                    | filters.Document.ALL
                    | filters.LOCATION
                )
                & ~filters.COMMAND,
                self._on_message,
            )
        )

        logger.info("Starting Telegram bot (polling mode)...")

        # Initialize and start polling
        await app.initialize()
        if not self._running or self._app is not app:
            return
        await app.start()
        if not self._running or self._app is not app:
            return

        # Get bot info and register command menu
        bot_info = await app.bot.get_me()
        if not self._running or self._app is not app:
            return
        self._bot_user_id = getattr(bot_info, "id", None)
        self._bot_username = getattr(bot_info, "username", None)
        logger.info("Telegram bot @{} connected", bot_info.username)

        await self._register_bot_commands(self._command_capabilities, app=app)
        if not self._running or self._app is not app:
            return

        # Start polling (this runs until stopped)
        self._last_poll_ok = time.monotonic()
        await app.updater.start_polling(
            allowed_updates=["message", "callback_query"]
            if self.config.inline_keyboards
            else ["message"],
            drop_pending_updates=False,  # Process pending messages on startup
            error_callback=self._on_polling_error,
        )
        if self._running and self._app is app:
            self._app_ready.set()

    @staticmethod
    def _is_transient_startup_error(exc: Exception) -> bool:
        """Return whether rebuilding later may recover this startup failure."""
        return isinstance(exc, (NetworkError, RetryAfter, TimedOut, TimeoutError))

    @staticmethod
    def _retry_after_seconds(value: Any) -> float | None:
        """Normalize PTB's int/timedelta retry-after representations."""
        total_seconds = getattr(value, "total_seconds", None)
        if callable(total_seconds):
            value = total_seconds()
        try:
            seconds = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return seconds

    def _startup_retry_delay(self, exc: Exception, backoff: float) -> float:
        if not isinstance(exc, RetryAfter):
            return backoff
        retry_after = self._retry_after_seconds(exc.retry_after)
        if retry_after is None:
            return backoff
        return min(
            RESTART_BACKOFF_MAX_SECONDS,
            max(backoff, retry_after + 0.5),
        )

    @staticmethod
    def _suppress_sensitive_library_logs() -> None:
        """Prevent dependency debug logs from printing token-bearing URLs."""
        for logger_name, minimum_level in _SENSITIVE_LIBRARY_LOG_LEVELS.items():
            dependency_logger = logging.getLogger(logger_name)
            if dependency_logger.level == logging.NOTSET or dependency_logger.level < minimum_level:
                dependency_logger.setLevel(minimum_level)

    def _safe_startup_error(self, exc: Exception) -> str:
        """Format a Telegram failure without exposing configured credentials."""
        summary = self._format_telegram_error(exc)
        summary = _URL_USERINFO_RE.sub(r"\1<redacted>@", summary)
        secrets = [self.config.token]
        proxy = self.config.proxy or ""
        if proxy:
            summary = summary.replace(proxy, "<redacted-proxy>")
        try:
            parsed_proxy = urlsplit(proxy if "://" in proxy else f"//{proxy}")
        except ValueError:
            parsed_proxy = None
        if parsed_proxy is not None:
            for value in (parsed_proxy.username, parsed_proxy.password):
                if value and len(value) >= 3:
                    secrets.extend((value, unquote(value)))
        for secret in sorted(filter(None, secrets), key=len, reverse=True):
            summary = summary.replace(secret, "<redacted>")
        return summary

    def _sanitized_startup_exception(self, exc: Exception, summary: str) -> Exception:
        """Recreate a terminal startup error without retaining secret-bearing text."""
        try:
            sanitized = type(exc)(summary)
        except Exception:
            sanitized = RuntimeError(f"{type(exc).__name__}: {summary}")
        token = self.config.token
        if token and token in str(sanitized):
            return RuntimeError(f"{type(exc).__name__}: Telegram startup failed")
        return sanitized

    async def _wait_for_app(self) -> Application:
        """Return the live app, briefly waiting for an in-flight rebuild."""
        if self._app_ready.is_set() and self._app is not None:
            return self._app
        if not self._running:
            raise RuntimeError("Telegram bot is not running")
        try:
            await asyncio.wait_for(self._app_ready.wait(), APP_RESTART_SEND_WAIT_SECONDS)
        except TimeoutError:
            pass
        if not self._app_ready.is_set() or self._app is None:
            raise RuntimeError("Telegram application is restarting; message not delivered")
        return self._app

    def _note_poll_ok(self) -> None:
        self._last_poll_ok = time.monotonic()

    async def _watch_polling(self) -> bool:
        """Wait until stop or until getUpdates round trips become stale."""
        while self._running:
            stop_event = self._run_stop_event
            if stop_event is not None and stop_event.is_set():
                return False
            if stop_event is None or POLL_WATCH_INTERVAL <= 0:
                await asyncio.sleep(POLL_WATCH_INTERVAL)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=POLL_WATCH_INTERVAL)
                    return False
                except TimeoutError:
                    pass
            if time.monotonic() - self._last_poll_ok > POLL_STALE_SECONDS:
                return True
        return False

    async def _idle(self, seconds: float) -> None:
        """Sleep in short steps so stop() remains responsive during backoff."""
        deadline = time.monotonic() + seconds
        while self._running and time.monotonic() < deadline:
            stop_event = self._run_stop_event
            if stop_event is not None and stop_event.is_set():
                return
            delay = min(POLL_WATCH_INTERVAL, max(0.0, deadline - time.monotonic()))
            if stop_event is None or delay <= 0:
                await asyncio.sleep(delay)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                    return
                except TimeoutError:
                    pass

    async def _teardown_app(self) -> None:
        """Finish teardown even when the caller is being cancelled."""
        teardown_task = asyncio.create_task(self._teardown_app_impl())
        try:
            await asyncio.shield(teardown_task)
        except asyncio.CancelledError:
            await teardown_task
            raise

    async def _teardown_app_impl(self) -> None:
        """Best-effort shutdown for fully or partially initialized applications."""
        async with self._teardown_lock:
            self._app_ready.clear()
            self._command_menu_registered = False
            refresh_task = self._command_refresh_task
            self._command_refresh_task = None
            if refresh_task is not None and not refresh_task.done():
                refresh_task.cancel()
                await self._await_teardown_task(refresh_task, "command refresh")

            app, self._app = self._app, None
            app_requests, self._app_requests = self._app_requests, []
            if app is not None:
                for label, step in (
                    ("updater stop", app.updater.stop),
                    ("application stop", app.stop),
                    ("application shutdown", app.shutdown),
                ):
                    await self._run_teardown_step(label, step)
                await self._run_teardown_step("bot shutdown", app.bot.shutdown)

            # PTB marks its request pair initialized only after both pools
            # initialize. If cancellation/failure lands inside that gather,
            # Application.shutdown() and Bot.shutdown() both return early even
            # though one pool may already be open. Close the exact pools we
            # created as an idempotent final fallback.
            for index, request in enumerate(app_requests, start=1):
                await self._run_teardown_step(f"request pool {index} shutdown", request.shutdown)

    @staticmethod
    def _consume_detached_task(task: asyncio.Task[Any]) -> None:
        """Retrieve a late teardown result without logging secret-bearing text."""
        try:
            task.exception()
        except asyncio.CancelledError:
            pass

    async def _await_teardown_task(self, task: asyncio.Task[Any], label: str) -> None:
        done, _ = await asyncio.wait({task}, timeout=TEARDOWN_STEP_TIMEOUT_SECONDS)
        if not done:
            task.cancel()
            task.add_done_callback(self._consume_detached_task)
            logger.warning(
                "Telegram {} exceeded {:.1f}s; cancellation requested",
                label,
                TEARDOWN_STEP_TIMEOUT_SECONDS,
            )
            return
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(
                "Telegram {} failed: {}",
                label,
                self._safe_startup_error(exc),
            )

    async def _run_teardown_step(self, label: str, step: Callable[[], Any]) -> None:
        task = asyncio.create_task(step())
        await self._await_teardown_task(task, label)

    async def stop(self) -> None:
        """Stop the Telegram bot."""
        self._running = False
        if self._run_stop_event is not None:
            self._run_stop_event.set()

        # Cancel all typing indicators
        for chat_id in list(self._typing_tasks):
            self._stop_typing(chat_id)

        for task in self._media_group_tasks.values():
            task.cancel()
        self._media_group_tasks.clear()
        self._media_group_buffers.clear()

        startup_task = self._startup_task
        if (
            startup_task is not None
            and startup_task is not asyncio.current_task()
            and not startup_task.done()
        ):
            startup_task.cancel()
            try:
                await startup_task
            except asyncio.CancelledError:
                pass

        logger.info("Stopping Telegram bot...")
        owner_task = self._start_task
        if (
            owner_task is not None
            and owner_task is not asyncio.current_task()
            and not owner_task.done()
        ):
            try:
                await asyncio.shield(owner_task)
            except asyncio.CancelledError:
                if not owner_task.cancelled():
                    raise
            except Exception as exc:
                logger.debug(
                    "Telegram supervisor stopped with error: {}",
                    self._safe_startup_error(exc),
                )
            return

        # A direct/partial setup can exist without a supervisor owner in tests
        # and defensive integrations. Join any teardown in that case too.
        await self._teardown_app()

    @staticmethod
    def _get_media_type(path: str) -> str:
        """Guess media type from file extension."""
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if ext in ("jpg", "jpeg", "png", "gif", "webp"):
            return "photo"
        if ext == "ogg":
            return "voice"
        if ext in ("mp3", "m4a", "wav", "aac"):
            return "audio"
        return "document"

    @staticmethod
    def _is_remote_media_url(path: str) -> bool:
        return path.startswith(("http://", "https://"))

    async def send(self, msg: OutboundMessage) -> None:
        """Send a message through Telegram."""
        app = await self._wait_for_app()

        # Only stop typing indicator and remove reaction for final responses
        if not msg.metadata.get("_progress", False):
            self._stop_typing(msg.chat_id)
            if reply_to_message_id := msg.metadata.get("message_id"):
                try:
                    await self._remove_reaction(msg.chat_id, int(reply_to_message_id))
                except ValueError:
                    pass

        try:
            chat_id = int(msg.chat_id)
        except ValueError:
            logger.error("Invalid chat_id: {}", msg.chat_id)
            return
        reply_to_message_id = msg.metadata.get("message_id")
        message_thread_id = msg.metadata.get("message_thread_id")
        if message_thread_id is None and reply_to_message_id is not None:
            message_thread_id = self._message_threads.get((msg.chat_id, reply_to_message_id))
        thread_kwargs = {}
        if message_thread_id is not None:
            thread_kwargs["message_thread_id"] = message_thread_id

        reply_params = None
        if self.config.reply_to_message:
            if reply_to_message_id:
                reply_params = ReplyParameters(
                    message_id=reply_to_message_id, allow_sending_without_reply=True
                )

        # Send media files
        for media_path in msg.media or []:
            try:
                media_type = self._get_media_type(media_path)
                sender = {
                    "photo": app.bot.send_photo,
                    "voice": app.bot.send_voice,
                    "audio": app.bot.send_audio,
                }.get(media_type, app.bot.send_document)
                param = (
                    "photo"
                    if media_type == "photo"
                    else media_type
                    if media_type in ("voice", "audio")
                    else "document"
                )

                # Telegram Bot API accepts HTTP(S) URLs directly for media params.
                if self._is_remote_media_url(media_path):
                    ok, error = await validate_url_target(media_path)
                    if not ok:
                        raise ValueError(f"unsafe media URL: {error}")
                    await self._call_with_retry(
                        sender,
                        chat_id=chat_id,
                        **{param: media_path},
                        reply_parameters=reply_params,
                        **thread_kwargs,
                    )
                    continue

                local_path = self.resolve_outbound_media(media_path)
                if local_path is None:
                    raise ValueError("local attachment unavailable in delivery directory")
                with local_path.open("rb") as f:
                    await sender(
                        chat_id=chat_id,
                        **{param: f},
                        reply_parameters=reply_params,
                        **thread_kwargs,
                    )
            except Exception as e:
                filename = media_path.rsplit("/", 1)[-1]
                logger.error(
                    "Failed to send media {}: {}",
                    media_path,
                    self._safe_startup_error(e),
                )
                await app.bot.send_message(
                    chat_id=chat_id,
                    text=f"[Failed to send: {filename}]",
                    reply_parameters=reply_params,
                    **thread_kwargs,
                )

        # Send text content
        if msg.content and msg.content != "[empty message]":
            render_as_blockquote = bool(msg.metadata.get("_tool_hint"))
            buttons = msg.buttons or []
            reply_markup = self._build_keyboard(buttons) if buttons else None
            text = msg.content
            if buttons and reply_markup is None:
                text = f"{text}\n\n{self._buttons_as_text(buttons)}"
            chunks = _split_telegram_markdown(text, TELEGRAM_MAX_MESSAGE_LEN)
            for index, chunk in enumerate(chunks):
                await self._send_text(
                    chat_id,
                    chunk,
                    reply_params,
                    thread_kwargs,
                    render_as_blockquote=render_as_blockquote,
                    reply_markup=reply_markup if index == len(chunks) - 1 else None,
                    app=app,
                )

    async def _call_with_retry(self, fn, *args, **kwargs):
        """Call an async Telegram API function with retry on pool/network timeout and RetryAfter."""
        for attempt in range(1, _SEND_MAX_RETRIES + 1):
            try:
                return await fn(*args, **kwargs)
            except TimedOut:
                if attempt == _SEND_MAX_RETRIES:
                    raise
                delay = _SEND_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    "Telegram timeout (attempt {}/{}), retrying in {:.1f}s",
                    attempt,
                    _SEND_MAX_RETRIES,
                    delay,
                )
                await asyncio.sleep(delay)
            except RetryAfter as e:
                if attempt == _SEND_MAX_RETRIES:
                    raise
                delay = self._retry_after_seconds(e.retry_after)
                if delay is None:
                    delay = _SEND_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    "Telegram Flood Control (attempt {}/{}), retrying in {:.1f}s",
                    attempt,
                    _SEND_MAX_RETRIES,
                    delay,
                )
                await asyncio.sleep(delay)
        return None

    async def _send_text(
        self,
        chat_id: int,
        text: str,
        reply_params=None,
        thread_kwargs: dict | None = None,
        render_as_blockquote: bool = False,
        reply_markup=None,
        app: Application | None = None,
    ) -> None:
        """Send a plain text message with HTML fallback."""
        target = app or self._app
        if target is None:
            raise RuntimeError("Telegram bot is not running")
        try:
            html = (
                _tool_hint_to_telegram_blockquote(text)
                if render_as_blockquote
                else _markdown_to_telegram_html(text)
            )
            await self._call_with_retry(
                target.bot.send_message,
                chat_id=chat_id,
                text=html,
                parse_mode="HTML",
                reply_parameters=reply_params,
                reply_markup=reply_markup,
                **(thread_kwargs or {}),
            )
        except Exception as e:
            logger.warning(
                "HTML parse failed, falling back to plain text: {}",
                self._safe_startup_error(e),
            )
            try:
                await self._call_with_retry(
                    target.bot.send_message,
                    chat_id=chat_id,
                    text=text,
                    reply_parameters=reply_params,
                    reply_markup=reply_markup,
                    **(thread_kwargs or {}),
                )
            except Exception as e2:
                logger.error(
                    "Error sending Telegram message: {}",
                    self._safe_startup_error(e2),
                )
                raise

    @staticmethod
    def _is_not_modified_error(exc: Exception) -> bool:
        return isinstance(exc, BadRequest) and "message is not modified" in str(exc).lower()

    async def send_delta(
        self, chat_id: str, delta: str, metadata: dict[str, Any] | None = None
    ) -> None:
        """Progressive message editing: send on first delta, edit on subsequent ones."""
        app = await self._wait_for_app()
        meta = metadata or {}
        int_chat_id = int(chat_id)
        stream_id = meta.get("_stream_id")

        if meta.get("_stream_end"):
            buf = self._stream_bufs.get(chat_id)
            if not buf or not buf.message_id or not buf.text:
                return
            if stream_id is not None and buf.stream_id is not None and buf.stream_id != stream_id:
                return
            self._stop_typing(chat_id)
            if reply_to_message_id := meta.get("message_id"):
                try:
                    await self._remove_reaction(chat_id, int(reply_to_message_id))
                except ValueError:
                    pass
            thread_kwargs = {}
            if message_thread_id := meta.get("message_thread_id"):
                thread_kwargs["message_thread_id"] = message_thread_id
            if await self._flush_stream_overflow(int_chat_id, buf, thread_kwargs, app=app):
                self._stream_bufs.pop(chat_id, None)
                return

            primary_markdown = buf.text
            primary_html = _markdown_to_telegram_html(buf.text)
            try:
                await self._call_with_retry(
                    app.bot.edit_message_text,
                    chat_id=int_chat_id,
                    message_id=buf.message_id,
                    text=primary_html,
                    parse_mode="HTML",
                )
            except Exception as e:
                if self._is_not_modified_error(e):
                    logger.debug("Final stream edit already applied for {}", chat_id)
                else:
                    logger.debug(
                        "Final stream edit failed (HTML), trying plain: {}",
                        self._safe_startup_error(e),
                    )
                    try:
                        await self._call_with_retry(
                            app.bot.edit_message_text,
                            chat_id=int_chat_id,
                            message_id=buf.message_id,
                            text=primary_markdown,
                        )
                    except Exception as e2:
                        if self._is_not_modified_error(e2):
                            logger.debug("Final stream plain edit already applied for {}", chat_id)
                        else:
                            logger.warning(
                                "Final stream edit failed: {}",
                                self._safe_startup_error(e2),
                            )
                            raise  # Let ChannelManager handle retry
            self._stream_bufs.pop(chat_id, None)
            return

        buf = self._stream_bufs.get(chat_id)
        if buf is None or (
            stream_id is not None and buf.stream_id is not None and buf.stream_id != stream_id
        ):
            buf = _StreamBuf(stream_id=stream_id)
            self._stream_bufs[chat_id] = buf
        elif buf.stream_id is None:
            buf.stream_id = stream_id

        # Finish any previously interrupted overflow flush before accepting a
        # newer delta. Otherwise completing the old flush would overwrite the
        # newly appended tail when it re-anchors the stream message.
        thread_kwargs = {}
        if message_thread_id := meta.get("message_thread_id"):
            thread_kwargs["message_thread_id"] = message_thread_id
        if buf.overflow_chunks is not None:
            await self._flush_stream_overflow(int_chat_id, buf, thread_kwargs, app=app)

        delivery_id = meta.get("_delivery_id")
        if delivery_id is None or buf.last_delivery_id != delivery_id:
            buf.text += delta
            buf.last_delivery_id = delivery_id

        if not buf.text.strip():
            return

        now = time.monotonic()
        if buf.message_id is None:
            initial_chunks = _split_telegram_markdown(buf.text, TELEGRAM_MAX_MESSAGE_LEN)
            initial_text = initial_chunks[0] if initial_chunks else buf.text
            try:
                sent = await self._call_with_retry(
                    app.bot.send_message,
                    chat_id=int_chat_id,
                    text=initial_text,
                    **thread_kwargs,
                )
                buf.message_id = sent.message_id
                buf.last_edit = now
            except Exception as e:
                logger.warning("Stream initial send failed: {}", self._safe_startup_error(e))
                raise  # Let ChannelManager handle retry
        elif (now - buf.last_edit) >= self.config.stream_edit_interval:
            if len(buf.text) > TELEGRAM_MAX_MESSAGE_LEN:
                await self._flush_stream_overflow(int_chat_id, buf, thread_kwargs, app=app)
                buf.last_edit = now
                return
            try:
                await self._call_with_retry(
                    app.bot.edit_message_text,
                    chat_id=int_chat_id,
                    message_id=buf.message_id,
                    text=buf.text,
                )
                buf.last_edit = now
            except Exception as e:
                if self._is_not_modified_error(e):
                    buf.last_edit = now
                    return
                logger.warning("Stream edit failed: {}", self._safe_startup_error(e))
                raise  # Let ChannelManager handle retry

    async def _send_stream_chunk(
        self,
        chat_id: int,
        markdown: str,
        html: str,
        thread_kwargs: dict[str, Any],
        *,
        app: Application | None = None,
    ) -> Any:
        """Send one pre-rendered stream chunk with a plain-text fallback."""
        target = app or self._app
        if target is None:
            raise RuntimeError("Telegram bot is not running")
        try:
            return await self._call_with_retry(
                target.bot.send_message,
                chat_id=chat_id,
                text=html,
                parse_mode="HTML",
                **thread_kwargs,
            )
        except BadRequest as exc:
            logger.warning(
                "Telegram stream HTML send failed, falling back to plain text: {}",
                self._safe_startup_error(exc),
            )
            return await self._call_with_retry(
                target.bot.send_message,
                chat_id=chat_id,
                text=markdown,
                **thread_kwargs,
            )

    async def _flush_stream_overflow(
        self,
        chat_id: int,
        buf: _StreamBuf,
        thread_kwargs: dict[str, Any],
        *,
        app: Application | None = None,
    ) -> bool:
        """Flush completed chunks and keep the raw Markdown tail streamable.

        Progress is stored on the buffer so a manager retry resumes at the
        first unsent follow-up instead of duplicating chunks that Telegram
        already accepted.
        """
        target = app or self._app
        if target is None:
            raise RuntimeError("Telegram bot is not running")

        chunks = buf.overflow_chunks
        if chunks is None:
            chunks = _split_telegram_markdown_html_chunks(buf.text, TELEGRAM_HTML_MAX_LEN)
            if len(chunks) <= 1:
                return False
            buf.overflow_chunks = chunks
            buf.overflow_next_index = 1
            buf.overflow_primary_applied = False
            buf.overflow_last_message_id = None

        first_markdown, first_html = chunks[0]
        if not buf.overflow_primary_applied:
            try:
                await self._call_with_retry(
                    target.bot.edit_message_text,
                    chat_id=chat_id,
                    message_id=buf.message_id,
                    text=first_html,
                    parse_mode="HTML",
                )
            except BadRequest as exc:
                if not self._is_not_modified_error(exc):
                    logger.warning(
                        "Telegram stream overflow HTML edit failed, falling back to plain text: {}",
                        self._safe_startup_error(exc),
                    )
                    try:
                        await self._call_with_retry(
                            target.bot.edit_message_text,
                            chat_id=chat_id,
                            message_id=buf.message_id,
                            text=first_markdown,
                        )
                    except Exception as plain_error:
                        if not self._is_not_modified_error(plain_error):
                            logger.warning(
                                "Telegram stream overflow plain edit failed: {}",
                                self._safe_startup_error(plain_error),
                            )
                            raise
            except Exception as exc:
                logger.warning(
                    "Telegram stream overflow edit failed: {}",
                    self._safe_startup_error(exc),
                )
                raise
            buf.overflow_primary_applied = True

        while buf.overflow_next_index < len(chunks):
            markdown, html = chunks[buf.overflow_next_index]
            sent = await self._send_stream_chunk(
                chat_id,
                markdown,
                html,
                thread_kwargs,
                app=target,
            )
            buf.overflow_last_message_id = sent.message_id
            buf.overflow_next_index += 1

        buf.message_id = buf.overflow_last_message_id
        buf.text = chunks[-1][0]
        buf.overflow_chunks = None
        buf.overflow_next_index = 0
        buf.overflow_primary_applied = False
        buf.overflow_last_message_id = None
        return True

    async def _on_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /start command."""
        if not update.message or not update.effective_user:
            return

        user = update.effective_user
        if not self.is_allowed(self._sender_id(user)):
            return
        language = self._preferred_language(user)
        await update.message.reply_text(text(language, "start_greeting", name=user.first_name))

    async def _on_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /help for permitted senders."""
        if not update.message or not update.effective_user:
            return
        if not self.is_allowed(self._sender_id(update.effective_user)):
            return
        language = self._preferred_language(update.effective_user)
        await update.message.reply_text(
            "\n".join(help_lines(language, capabilities=self._command_capabilities))
        )

    @staticmethod
    def _sender_id(user) -> str:
        """Build sender_id with username for allowlist matching."""
        sid = str(user.id)
        return f"{sid}|{user.username}" if user.username else sid

    @staticmethod
    def _derive_topic_session_key(message) -> str | None:
        """Derive topic-scoped session key for Telegram chats with threads."""
        message_thread_id = getattr(message, "message_thread_id", None)
        if message_thread_id is None:
            return None
        return f"telegram:{message.chat_id}:topic:{message_thread_id}"

    @staticmethod
    def _build_message_metadata(message, user) -> dict:
        """Build common Telegram inbound metadata payload."""
        reply_to = getattr(message, "reply_to_message", None)
        return {
            "message_id": message.message_id,
            "user_id": user.id,
            "username": user.username,
            "first_name": user.first_name,
            "is_group": message.chat.type != "private",
            "message_thread_id": getattr(message, "message_thread_id", None),
            "is_forum": bool(getattr(message.chat, "is_forum", False)),
            "reply_to_message_id": getattr(reply_to, "message_id", None) if reply_to else None,
        }

    async def _extract_reply_context(self, message) -> str | None:
        """Extract text from the message being replied to, if any."""
        reply = getattr(message, "reply_to_message", None)
        if not reply:
            return None
        text = getattr(reply, "text", None) or getattr(reply, "caption", None) or ""
        if len(text) > TELEGRAM_REPLY_CONTEXT_MAX_LEN:
            text = text[:TELEGRAM_REPLY_CONTEXT_MAX_LEN] + "..."

        if not text:
            return None

        bot_id, _ = await self._ensure_bot_identity()
        reply_user = getattr(reply, "from_user", None)

        if bot_id and reply_user and getattr(reply_user, "id", None) == bot_id:
            return f"[Reply to bot: {text}]"
        if reply_user and getattr(reply_user, "username", None):
            return f"[Reply to @{reply_user.username}: {text}]"
        if reply_user and getattr(reply_user, "first_name", None):
            return f"[Reply to {reply_user.first_name}: {text}]"
        return f"[Reply to: {text}]"

    async def _download_message_media(
        self, msg, *, add_failure_content: bool = False
    ) -> tuple[list[str], list[str]]:
        """Download media from a message (current or reply). Returns (media_paths, content_parts)."""
        media_file = None
        media_type = None
        if getattr(msg, "photo", None):
            media_file = msg.photo[-1]
            media_type = "image"
        elif getattr(msg, "voice", None):
            media_file = msg.voice
            media_type = "voice"
        elif getattr(msg, "audio", None):
            media_file = msg.audio
            media_type = "audio"
        elif getattr(msg, "document", None):
            media_file = msg.document
            media_type = "file"
        elif getattr(msg, "video", None):
            media_file = msg.video
            media_type = "video"
        elif getattr(msg, "video_note", None):
            media_file = msg.video_note
            media_type = "video"
        elif getattr(msg, "animation", None):
            media_file = msg.animation
            media_type = "animation"
        if not media_file or not self._app:
            return [], []
        try:
            file = await self._app.bot.get_file(media_file.file_id)
            ext = self._get_extension(
                media_type,
                getattr(media_file, "mime_type", None),
                getattr(media_file, "file_name", None),
            )
            media_dir = get_media_dir("telegram")
            file_path = media_dir / f"{media_file.file_id[:16]}{ext}"
            await file.download_to_drive(str(file_path))
            path_str = str(file_path)
            if media_type in ("voice", "audio"):
                transcription = await self.transcribe_audio(file_path)
                if transcription:
                    logger.info("Transcribed {}: {}...", media_type, transcription[:50])
                    return [path_str], [f"[transcription: {transcription}]"]
                return [path_str], [f"[{media_type}: {path_str}]"]
            return [path_str], [f"[{media_type}: {path_str}]"]
        except Exception as e:
            logger.warning(
                "Failed to download message media: {}",
                self._safe_startup_error(e),
            )
            if add_failure_content:
                return [], [f"[{media_type}: download failed]"]
            return [], []

    async def _ensure_bot_identity(self) -> tuple[int | None, str | None]:
        """Load bot identity once and reuse it for mention/reply checks."""
        if self._bot_user_id is not None or self._bot_username is not None:
            return self._bot_user_id, self._bot_username
        if not self._app:
            return None, None
        bot_info = await self._app.bot.get_me()
        self._bot_user_id = getattr(bot_info, "id", None)
        self._bot_username = getattr(bot_info, "username", None)
        return self._bot_user_id, self._bot_username

    @staticmethod
    def _has_mention_entity(
        text: str,
        entities,
        bot_username: str,
        bot_id: int | None,
    ) -> bool:
        """Check Telegram mention entities against the bot username."""
        handle = f"@{bot_username}".lower()
        for entity in entities or []:
            entity_type = getattr(entity, "type", None)
            if entity_type == "text_mention":
                user = getattr(entity, "user", None)
                if user is not None and bot_id is not None and getattr(user, "id", None) == bot_id:
                    return True
                continue
            if entity_type != "mention":
                continue
            offset = getattr(entity, "offset", None)
            length = getattr(entity, "length", None)
            if offset is None or length is None:
                continue
            if text[offset : offset + length].lower() == handle:
                return True
        return handle in text.lower()

    async def _is_group_message_for_bot(self, message) -> bool:
        """Allow group messages when policy is open, @mentioned, or replying to the bot."""
        if message.chat.type == "private" or self.config.group_policy == "open":
            return True

        bot_id, bot_username = await self._ensure_bot_identity()
        if bot_username:
            text = message.text or ""
            caption = message.caption or ""
            if self._has_mention_entity(
                text,
                getattr(message, "entities", None),
                bot_username,
                bot_id,
            ):
                return True
            if self._has_mention_entity(
                caption,
                getattr(message, "caption_entities", None),
                bot_username,
                bot_id,
            ):
                return True

        reply_user = getattr(getattr(message, "reply_to_message", None), "from_user", None)
        return bool(bot_id and reply_user and reply_user.id == bot_id)

    def _remember_thread_context(self, message) -> None:
        """Cache Telegram thread context by chat/message id for follow-up replies."""
        message_thread_id = getattr(message, "message_thread_id", None)
        if message_thread_id is None:
            return
        key = (str(message.chat_id), message.message_id)
        self._message_threads[key] = message_thread_id
        if len(self._message_threads) > 1000:
            self._message_threads.pop(next(iter(self._message_threads)))

    async def _forward_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Forward slash commands to the bus for unified handling in AgentLoop."""
        if not update.message or not update.effective_user:
            return
        message = update.message
        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            return
        self._remember_thread_context(message)

        # Strip @bot_username suffix if present
        content = message.text or ""
        if content.startswith("/") and "@" in content:
            cmd_part, *rest = content.split(" ", 1)
            cmd_part = cmd_part.split("@")[0]
            content = f"{cmd_part} {rest[0]}" if rest else cmd_part
        content = self._normalize_telegram_command(content)

        await self._handle_message(
            sender_id=sender_id,
            chat_id=str(message.chat_id),
            content=content,
            metadata=self._build_message_metadata(message, user),
            session_key=self._derive_topic_session_key(message),
        )

    async def _on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle incoming messages (text, photos, voice, documents)."""
        if not update.message or not update.effective_user:
            return

        message = update.message
        user = update.effective_user
        chat_id = message.chat_id
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            return
        self._remember_thread_context(message)

        # Store chat_id for replies
        self._chat_ids[sender_id] = chat_id

        if not await self._is_group_message_for_bot(message):
            return

        # Build content from text and/or media
        content_parts = []
        media_paths = []

        # Text content
        if message.text:
            content_parts.append(message.text)
        if message.caption:
            content_parts.append(message.caption)

        # Location content
        if message.location:
            lat = message.location.latitude
            lon = message.location.longitude
            content_parts.append(f"[location: {lat}, {lon}]")

        # Download current message media
        current_media_paths, current_media_parts = await self._download_message_media(
            message, add_failure_content=True
        )
        media_paths.extend(current_media_paths)
        content_parts.extend(current_media_parts)
        if current_media_paths:
            logger.debug("Downloaded message media to {}", current_media_paths[0])

        # Reply context: text and/or media from the replied-to message
        reply = getattr(message, "reply_to_message", None)
        if reply is not None:
            reply_ctx = await self._extract_reply_context(message)
            reply_media, reply_media_parts = await self._download_message_media(reply)
            if reply_media:
                media_paths = reply_media + media_paths
                logger.debug("Attached replied-to media: {}", reply_media[0])
            tag = reply_ctx or (
                f"[Reply to: {reply_media_parts[0]}]" if reply_media_parts else None
            )
            if tag:
                content_parts.insert(0, tag)
        content = "\n".join(content_parts) if content_parts else "[empty message]"

        logger.debug("Telegram message from {}: {}...", sender_id, content[:50])

        str_chat_id = str(chat_id)
        metadata = self._build_message_metadata(message, user)
        session_key = self._derive_topic_session_key(message)

        # Telegram media groups: buffer briefly, forward as one aggregated turn.
        if media_group_id := getattr(message, "media_group_id", None):
            key = f"{str_chat_id}:{sender_id}:{media_group_id}"
            buf = self._media_group_buffers.get(key)
            if buf is None:
                buf = {
                    "sender_id": sender_id,
                    "chat_id": str_chat_id,
                    "contents": [],
                    "media": [],
                    "metadata": metadata,
                    "session_key": session_key,
                }
                self._media_group_buffers[key] = buf
                self._media_group_tasks[key] = asyncio.create_task(self._flush_media_group(key))
            if content and content != "[empty message]":
                buf["contents"].append(content)
            buf["media"].extend(media_paths)
            return

        await self._add_reaction(str_chat_id, message.message_id, self.config.react_emoji)
        accepted = await self._handle_message(
            sender_id=sender_id,
            chat_id=str_chat_id,
            content=content,
            media=media_paths,
            metadata=metadata,
            session_key=session_key,
        )
        if accepted:
            self._start_typing(str_chat_id)

    async def _flush_media_group(self, key: str) -> None:
        """Wait briefly, then forward buffered media-group as one turn."""
        try:
            await asyncio.sleep(0.6)
            if not (buf := self._media_group_buffers.pop(key, None)):
                return
            if not self.is_allowed(buf["sender_id"]):
                return
            await self._add_reaction(
                buf["chat_id"], buf["metadata"]["message_id"], self.config.react_emoji
            )
            content = "\n".join(buf["contents"]) or "[empty message]"
            accepted = await self._handle_message(
                sender_id=buf["sender_id"],
                chat_id=buf["chat_id"],
                content=content,
                media=list(dict.fromkeys(buf["media"])),
                metadata=buf["metadata"],
                session_key=buf.get("session_key"),
            )
            if accepted:
                self._start_typing(buf["chat_id"])
        finally:
            if self._media_group_tasks.get(key) is asyncio.current_task():
                self._media_group_tasks.pop(key)

    def _start_typing(self, chat_id: str) -> None:
        """Start sending 'typing...' indicator for a chat."""
        # Cancel any existing typing task for this chat
        self._stop_typing(chat_id)
        self._typing_tasks[chat_id] = asyncio.create_task(self._typing_loop(chat_id))

    def _stop_typing(self, chat_id: str) -> None:
        """Stop the typing indicator for a chat."""
        task = self._typing_tasks.pop(chat_id, None)
        if task and not task.done():
            task.cancel()

    async def _add_reaction(self, chat_id: str, message_id: int, emoji: str) -> None:
        """Add an emoji reaction best-effort without interrupting message handling."""
        if not self._app or not emoji:
            return
        try:
            await self._app.bot.set_message_reaction(
                chat_id=int(chat_id),
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
        except Exception as e:
            logger.debug("Telegram reaction failed: {}", self._safe_startup_error(e))

    async def _remove_reaction(self, chat_id: str, message_id: int) -> None:
        """Remove emoji reaction from a message (best-effort, non-blocking)."""
        if not self._app:
            return
        try:
            await self._app.bot.set_message_reaction(
                chat_id=int(chat_id),
                message_id=message_id,
                reaction=[],
            )
        except Exception as e:
            logger.debug(
                "Telegram reaction removal failed: {}",
                self._safe_startup_error(e),
            )

    async def _typing_loop(self, chat_id: str) -> None:
        """Refresh typing until a reply arrives or the indicator expires."""
        try:
            async with asyncio.timeout(TYPING_MAX_SECONDS):
                while self._app:
                    await self._app.bot.send_chat_action(chat_id=int(chat_id), action="typing")
                    await asyncio.sleep(4)
        except (asyncio.CancelledError, TimeoutError):
            pass
        except Exception as e:
            logger.debug(
                "Typing indicator stopped for {}: {}",
                chat_id,
                self._safe_startup_error(e),
            )
        finally:
            if self._typing_tasks.get(chat_id) is asyncio.current_task():
                self._typing_tasks.pop(chat_id)

    @staticmethod
    def _format_telegram_error(exc: Exception) -> str:
        """Return a short, readable error summary for logs."""
        text = str(exc).strip()
        if text:
            return text
        if exc.__cause__ is not None:
            cause = exc.__cause__
            cause_text = str(cause).strip()
            if cause_text:
                return f"{exc.__class__.__name__} ({cause_text})"
            return f"{exc.__class__.__name__} ({cause.__class__.__name__})"
        return exc.__class__.__name__

    def _on_polling_error(self, exc: Exception) -> None:
        """Keep long-polling network failures to a single readable line."""
        summary = self._safe_startup_error(exc)
        if isinstance(exc, (NetworkError, TimedOut)):
            logger.warning("Telegram polling network issue: {}", summary)
        else:
            logger.error("Telegram polling error: {}", summary)

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Log polling / handler errors instead of silently swallowing them."""
        summary = self._safe_startup_error(context.error)

        if isinstance(context.error, (NetworkError, TimedOut)):
            logger.warning("Telegram network issue: {}", summary)
        else:
            logger.error("Telegram error: {}", summary)

    def _get_extension(
        self,
        media_type: str,
        mime_type: str | None,
        filename: str | None = None,
    ) -> str:
        """Get file extension based on media type or original filename."""
        if mime_type:
            ext_map = {
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/gif": ".gif",
                "audio/ogg": ".ogg",
                "audio/mpeg": ".mp3",
                "audio/mp4": ".m4a",
            }
            if mime_type in ext_map:
                return ext_map[mime_type]

        type_map = {"image": ".jpg", "voice": ".ogg", "audio": ".mp3", "file": ""}
        if ext := type_map.get(media_type, ""):
            return ext

        if filename:
            from pathlib import Path

            return "".join(Path(filename).suffixes)

        return ""

    def _build_keyboard(self, buttons: list[list[str]]) -> InlineKeyboardMarkup | None:
        """Build Telegram inline keyboard markup when enabled."""
        if not buttons or not self.config.inline_keyboards:
            return None
        keyboard = [
            [
                InlineKeyboardButton(str(label), callback_data=self._safe_callback_data(str(label)))
                for label in row
                if str(label)
            ]
            for row in buttons
            if row
        ]
        return InlineKeyboardMarkup(keyboard) if keyboard else None

    @staticmethod
    def _safe_callback_data(label: str) -> str:
        encoded = label.encode("utf-8")
        if len(encoded) <= 64:
            return label
        return encoded[:64].decode("utf-8", errors="ignore")

    @staticmethod
    def _buttons_as_text(buttons: list[list[str]]) -> str:
        return "\n".join(" ".join(f"[{label}]" for label in row) for row in buttons if row)

    async def _on_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle inline keyboard taps as normal inbound user turns."""
        if not update.callback_query or not update.effective_user:
            return
        query = update.callback_query
        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            return
        chat_id = query.message.chat_id if query.message else None
        if not chat_id:
            logger.warning("Callback query without chat_id")
            return
        button_label = query.data or ""
        await query.answer()
        if query.message:
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        accepted = await self._handle_message(
            sender_id=sender_id,
            chat_id=str(chat_id),
            content=button_label,
            metadata={
                "callback_query_id": query.id,
                "button_label": button_label,
                "user_id": user.id,
                "username": user.username,
                "first_name": user.first_name,
                "is_callback": True,
            },
        )
        if accepted:
            self._start_typing(str(chat_id))
