"""Chat commands for inspecting/correcting local memory and guarded Mem0 backfill."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from typing import TYPE_CHECKING, Any

from loguru import logger

from hahobot.agent.i18n import text
from hahobot.agent.memory_models import format_memory_preview, is_group_memory_turn
from hahobot.agent.memory_shared_backfill import (
    build_shared_memory_backfill_plan,
    execute_shared_memory_backfill,
    shared_memory_backfill_plan_fingerprint,
    validate_backfill_config,
)
from hahobot.agent.memory_store import _FRAGMENT_KNOWN_TAGS
from hahobot.agent.personas import resolve_persona_name
from hahobot.bus.events import InboundMessage, OutboundMessage
from hahobot.session.temporary import is_temporary_session_key

if TYPE_CHECKING:
    from hahobot.agent.loop import AgentLoop
    from hahobot.agent.memory_shared_backfill import SharedMemoryBackfillPlan
    from hahobot.agent.memory_store import MemoryStore
    from hahobot.session.manager import Session


_CONFIRMATION_KEY = "_shared_memory_backfill_confirmation"
_CONFIRMATION_VERSION = 1
_CONFIRMATION_TTL_SECONDS = 10 * 60
_MAX_LIST_FRAGMENTS = 20


def shared_memory_backfill_available(config: Any) -> bool:
    """Return whether a shared-memory config can safely accept a backfill."""
    try:
        validate_backfill_config(config)
    except (AttributeError, TypeError, ValueError):
        return False
    return True


class MemoryCommandHandler:
    """Handle local ``/memory`` inspection/correction and guarded ``/memory backfill``."""

    def __init__(self, loop: AgentLoop) -> None:
        self.loop = loop

    @staticmethod
    def _response(msg: InboundMessage, content: str) -> OutboundMessage:
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=content,
            metadata={**(msg.metadata or {}), "render_as": "text"},
        )

    def available(self) -> bool:
        """Return whether the optional shared-memory backfill capability is active."""
        return shared_memory_backfill_available(self.loop.memory_config.shared)

    def _persona_store(self, session: Session) -> tuple[str, MemoryStore]:
        persona = self.loop._get_session_persona(session)
        return persona, self.loop.context.memory_store(persona)

    async def handle(self, msg: InboundMessage, session: Session) -> OutboundMessage:
        language = self.loop._get_session_language(session)
        if is_group_memory_turn(msg, session):
            return self._response(msg, text(language, "memory_group_restricted"))

        raw = msg.content.strip()
        parts = raw.split()
        if len(parts) == 1:
            return await self._inspect(msg, session, language)

        sub = parts[1].casefold()
        if sub == "inspect" and len(parts) == 2:
            return await self._inspect(msg, session, language)
        if sub == "list" and len(parts) <= 3:
            tag = parts[2].strip().lower() if len(parts) == 3 else None
            return await self._list_fragments(msg, session, language, tag=tag)
        if sub == "forget" and len(parts) == 3:
            return await self._forget(msg, session, language, parts[2])
        if sub == "replace" and len(parts) >= 4:
            _, _, fragment_id, new_fact = raw.split(maxsplit=3)
            return await self._replace(msg, session, language, fragment_id, new_fact)
        if sub == "backfill":
            return await self._handle_backfill(msg, session, language, parts)

        return self._response(msg, self._usage_text(language))

    def _usage_text(self, language: str) -> str:
        base = text(language, "memory_local_usage")
        if self.available():
            return f"{base}\n{text(language, 'memory_backfill_usage')}"
        return base

    async def _inspect(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
    ) -> OutboundMessage:
        persona, store = self._persona_store(session)
        fragments = await asyncio.to_thread(store.list_memory_fragments)
        backend = getattr(getattr(self.loop.memory_config, "user", None), "backend", "file")
        header = text(
            language,
            "memory_inspect_header",
            persona=persona,
            backend=backend,
            total=len(fragments),
        )
        recall = session.metadata.get("last_memory_recall")
        if not isinstance(recall, dict) or recall.get("persona") != persona:
            return self._response(
                msg,
                f"{header}\n\n{text(language, 'memory_inspect_no_turn')}",
            )

        items = recall.get("items")
        source = str(recall.get("source") or backend)
        updated_at = str(recall.get("updated_at") or "-")
        if not isinstance(items, list) or not items:
            body = text(
                language,
                "memory_inspect_turn_empty",
                source=source,
                updated_at=updated_at,
            )
            return self._response(msg, f"{header}\n\n{body}")

        lines = [
            header,
            "",
            text(
                language,
                "memory_inspect_provided_header",
                count=len(items),
                source=source,
                updated_at=updated_at,
            ),
        ]
        for entry in items:
            if not isinstance(entry, dict):
                continue
            short_id = str(entry.get("id") or "") or "--------"
            tag = str(entry.get("tag") or "legacy")
            src = str(entry.get("src") or "unknown")
            ts = str(entry.get("ts") or "-")
            preview = str(entry.get("preview") or "")
            lines.append(f"- [{short_id}] ({tag} | src:{src} | {ts}) {preview}")
        lines.append("")
        lines.append(text(language, "memory_inspect_footer"))
        return self._response(msg, "\n".join(lines))

    async def _list_fragments(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        *,
        tag: str | None,
    ) -> OutboundMessage:
        if tag is not None and tag not in _FRAGMENT_KNOWN_TAGS:
            return self._response(
                msg,
                text(
                    language,
                    "memory_invalid_tag",
                    tag=tag,
                    tags=", ".join(sorted(_FRAGMENT_KNOWN_TAGS)),
                ),
            )
        persona, store = self._persona_store(session)
        fragments = await asyncio.to_thread(store.list_memory_fragments)
        if tag is not None:
            fragments = [f for f in fragments if f.get("tag") == tag]
        if not fragments:
            return self._response(
                msg,
                text(language, "memory_list_empty", persona=persona),
            )

        ordered = sorted(
            fragments,
            key=lambda f: (str(f.get("ts") or ""), int(f.get("fragment_order") or 0)),
            reverse=True,
        )
        shown = ordered[:_MAX_LIST_FRAGMENTS]
        lines = [
            text(
                language,
                "memory_list_header",
                persona=persona,
                shown=len(shown),
                total=len(ordered),
            )
        ]
        for frag in shown:
            short_id = str(frag.get("id") or "")
            frag_tag = str(frag.get("tag") or "legacy")
            src = str(frag.get("src") or "unknown")
            ts = str(frag.get("ts") or "-")
            preview = format_memory_preview(str(frag.get("fragment") or ""))
            lines.append(f"- [{short_id}] ({frag_tag} | src:{src} | {ts}) {preview}")
        return self._response(msg, "\n".join(lines))

    async def _forget(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        prefix: str,
    ) -> OutboundMessage:
        if is_temporary_session_key(session.key):
            return self._response(msg, text(language, "memory_temporary_restricted"))
        persona, store = self._persona_store(session)
        try:
            deleted = await asyncio.to_thread(store.forget_memory_fragment, prefix)
        except LookupError:
            return self._response(msg, text(language, "memory_fragment_not_found", id=prefix))
        except ValueError as exc:
            return self._response(msg, text(language, "memory_edit_invalid", error=str(exc)))
        except Exception:
            logger.exception("/memory forget failed for {}", session.key)
            return self._response(msg, text(language, "generic_error"))

        return self._response(
            msg,
            text(
                language,
                "memory_forget_done",
                persona=persona,
                id=deleted["id"],
                preview=format_memory_preview(deleted["fragment"]),
            ),
        )

    async def _replace(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        prefix: str,
        new_fact: str,
    ) -> OutboundMessage:
        if is_temporary_session_key(session.key):
            return self._response(msg, text(language, "memory_temporary_restricted"))
        persona, store = self._persona_store(session)
        try:
            updated = await asyncio.to_thread(store.replace_memory_fragment, prefix, new_fact)
        except LookupError:
            return self._response(msg, text(language, "memory_fragment_not_found", id=prefix))
        except ValueError as exc:
            return self._response(msg, text(language, "memory_edit_invalid", error=str(exc)))
        except Exception:
            logger.exception("/memory replace failed for {}", session.key)
            return self._response(msg, text(language, "generic_error"))

        old_item = updated["old"]
        new_item = updated["new"]
        return self._response(
            msg,
            text(
                language,
                "memory_replace_done",
                persona=persona,
                old_id=old_item["id"],
                new_id=new_item["id"],
                preview=format_memory_preview(new_item["fragment"]),
            ),
        )

    async def _handle_backfill(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        parts: list[str],
    ) -> OutboundMessage:
        if not self.available():
            return self._response(msg, text(language, "memory_backfill_unavailable"))
        if is_temporary_session_key(session.key):
            return self._response(msg, text(language, "memory_temporary_restricted"))
        if len(parts) < 3:
            return self._response(msg, text(language, "memory_backfill_usage"))

        action = parts[2].casefold()
        if action == "preview" and len(parts) <= 4:
            persona = parts[3] if len(parts) == 4 else None
            return await self._preview(msg, session, language, persona)
        if action == "confirm" and len(parts) == 4:
            return await self._confirm(msg, session, language, parts[3])
        return self._response(msg, text(language, "memory_backfill_usage"))

    async def _preview(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        persona: str | None,
    ) -> OutboundMessage:
        self._clear_confirmation(session)

        selected: list[str] | None = None
        if persona is not None:
            resolved = await asyncio.to_thread(resolve_persona_name, self.loop.workspace, persona)
            if resolved is None:
                available = await asyncio.to_thread(self.loop.context.list_personas)
                return self._response(
                    msg,
                    text(
                        language,
                        "unknown_persona",
                        name=persona,
                        personas=", ".join(available),
                        path=self.loop.workspace / "personas" / persona,
                    ),
                )
            selected = [resolved]

        try:
            plan = await self._build_plan(selected)
        except Exception:
            logger.exception("/memory backfill preview failed for {}", session.key)
            return self._response(msg, text(language, "memory_backfill_preview_failed"))

        totals = plan.to_dict(mode="dry_run")["totals"]
        personas = ", ".join(plan.selected_personas)
        if not plan.items:
            return self._response(
                msg,
                self._append_warning_summary(
                    language,
                    text(
                        language,
                        "memory_backfill_preview_empty",
                        personas=personas,
                        files=totals["filesScanned"],
                        missing=totals["filesMissing"],
                        skipped=totals["skipped"],
                        warnings=len(plan.warnings),
                    ),
                    plan,
                ),
            )

        token = secrets.token_urlsafe(9)
        session.metadata[_CONFIRMATION_KEY] = {
            "version": _CONFIRMATION_VERSION,
            "token_sha256": self._token_digest(token),
            "plan_fingerprint": shared_memory_backfill_plan_fingerprint(
                plan, self.loop.memory_config.shared
            ),
            "expires_at": time.time() + _CONFIRMATION_TTL_SECONDS,
            "personas": list(plan.selected_personas),
            "session_key": session.key,
            "channel": msg.channel,
            "chat_id": msg.chat_id,
            "sender_id": msg.sender_id,
        }
        self.loop.sessions.save(session)
        return self._response(
            msg,
            self._append_warning_summary(
                language,
                text(
                    language,
                    "memory_backfill_preview_ready",
                    personas=personas,
                    writes=totals["candidateWrites"],
                    public=totals["publicWrites"],
                    private=totals["personaPrivateWrites"],
                    skipped=totals["skipped"],
                    warnings=len(plan.warnings),
                    token=token,
                    minutes=_CONFIRMATION_TTL_SECONDS // 60,
                ),
                plan,
            ),
        )

    async def _confirm(
        self,
        msg: InboundMessage,
        session: Session,
        language: str,
        token: str,
    ) -> OutboundMessage:
        record = self._confirmation_record(session)
        if record is None:
            if _CONFIRMATION_KEY in session.metadata:
                self._clear_confirmation(session)
            return self._response(msg, text(language, "memory_backfill_confirmation_invalid"))
        if not self._confirmation_origin_matches(record, msg, session):
            return self._response(msg, text(language, "memory_backfill_confirmation_invalid"))

        if time.time() > record["expires_at"]:
            self._clear_confirmation(session)
            return self._response(msg, text(language, "memory_backfill_confirmation_expired"))

        if not hmac.compare_digest(record["token_sha256"], self._token_digest(token)):
            return self._response(msg, text(language, "memory_backfill_confirmation_invalid"))

        try:
            plan = await self._build_plan(record["personas"])
            fingerprint = shared_memory_backfill_plan_fingerprint(
                plan, self.loop.memory_config.shared
            )
        except Exception:
            logger.exception("/memory backfill confirmation planning failed for {}", session.key)
            self._clear_confirmation(session)
            return self._response(msg, text(language, "memory_backfill_preview_failed"))

        if not hmac.compare_digest(record["plan_fingerprint"], fingerprint):
            self._clear_confirmation(session)
            return self._response(msg, text(language, "memory_backfill_plan_changed"))

        if self._confirmation_record(session) != record:
            return self._response(msg, text(language, "memory_backfill_confirmation_invalid"))
        self._clear_confirmation(session)

        try:
            mode, statuses = await execute_shared_memory_backfill(
                plan,
                self.loop.memory_config.shared,
                state_root=self.loop._shared_memory_state_root(),
                force=False,
            )
        except Exception:
            logger.exception("/memory backfill execution failed for {}", session.key)
            return self._response(msg, text(language, "memory_backfill_execute_failed"))
        return self._response(msg, self._render_result(language, plan, mode, statuses))

    async def _build_plan(self, personas: list[str] | None) -> SharedMemoryBackfillPlan:
        return await asyncio.to_thread(
            build_shared_memory_backfill_plan,
            self.loop.workspace,
            self.loop.memory_config.shared,
            personas=personas,
        )

    def _clear_confirmation(self, session: Session) -> None:
        if session.metadata.pop(_CONFIRMATION_KEY, None) is not None:
            self.loop.sessions.save(session)

    @staticmethod
    def _token_digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _confirmation_record(session: Session) -> dict[str, Any] | None:
        raw = session.metadata.get(_CONFIRMATION_KEY)
        if not isinstance(raw, dict) or raw.get("version") != _CONFIRMATION_VERSION:
            return None
        required_strings = (
            "token_sha256",
            "plan_fingerprint",
            "session_key",
            "channel",
            "chat_id",
            "sender_id",
        )
        if any(not isinstance(raw.get(key), str) or not raw[key] for key in required_strings):
            return None
        expires_at = raw.get("expires_at")
        personas = raw.get("personas")
        if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
            return None
        if not isinstance(personas, list) or any(
            not isinstance(persona, str) or not persona for persona in personas
        ):
            return None
        return raw

    @staticmethod
    def _confirmation_origin_matches(
        record: dict[str, Any],
        msg: InboundMessage,
        session: Session,
    ) -> bool:
        return (
            record["session_key"] == session.key
            and record["channel"] == msg.channel
            and record["chat_id"] == msg.chat_id
            and record["sender_id"] == msg.sender_id
        )

    @staticmethod
    def _append_warning_summary(
        language: str,
        content: str,
        plan: SharedMemoryBackfillPlan,
    ) -> str:
        """Append localized, content-free warning categories to a preview."""
        historical = sum(warning.startswith("Older local persistence") for warning in plan.warnings)
        unclosed = sum(warning.startswith("Unclosed <") for warning in plan.warnings)
        other = len(plan.warnings) - historical - unclosed
        if not plan.warnings:
            return content

        lines = [text(language, "memory_backfill_warning_header")]
        if historical:
            lines.append(text(language, "memory_backfill_warning_historical_privacy"))
        if unclosed:
            lines.append(text(language, "memory_backfill_warning_unclosed", count=unclosed))
        if other:
            lines.append(text(language, "memory_backfill_warning_other", count=other))
        return f"{content}\n\n" + "\n".join(lines)

    @staticmethod
    def _render_result(
        language: str,
        plan: SharedMemoryBackfillPlan,
        mode: str,
        statuses: dict[str, str],
    ) -> str:
        counts: dict[str, int] = {}
        for status in statuses.values():
            counts[status] = counts.get(status, 0) + 1
        kwargs = {
            "writes": len(plan.items),
            "delivered": counts.get("delivered", 0),
            "already_imported": counts.get("already_imported", 0),
            "pending": sum(
                counts.get(status, 0) for status in ("queued", "pending", "already_queued")
            ),
        }
        key = {
            "complete": "memory_backfill_complete",
            "queued": "memory_backfill_queued",
            "partial": "memory_backfill_partial",
            "no_op": "memory_backfill_preview_empty",
        }.get(mode, "memory_backfill_partial")
        if key == "memory_backfill_preview_empty":
            return text(
                language,
                key,
                personas=", ".join(plan.selected_personas),
                files=plan.files_scanned,
                missing=plan.files_missing,
                skipped=len(plan.skipped),
                warnings=len(plan.warnings),
            )
        return text(language, key, **kwargs)
