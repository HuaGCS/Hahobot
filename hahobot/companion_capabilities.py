"""Companion media capabilities of the configured channel routes (no live probes)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hahobot.agent.i18n import text
from hahobot.agent.personas import PersonaVoiceSettings, load_persona_voice_settings
from hahobot.config.schema import Config, VoiceReplyConfig

# Routes that actually call BaseChannel.transcribe_audio or the WebUI transcription endpoint.
_TRANSCRIBE = {"telegram", "feishu", "matrix", "whatsapp", "weixin", "webui"}
_PLATFORM_TRANSCRIPT = {"wecom", "dingtalk"}
_IMAGE_ATTACHMENTS = {
    "telegram",
    "qq",
    "discord",
    "slack",
    "feishu",
    "matrix",
    "whatsapp",
    "weixin",
    "dingtalk",
    "email",
}
_AUDIO_REPLY_MODES = {"voice_note", "audio", "document"}


def effective_voice_format(provider_name: str, configured_format: str) -> str:
    if provider_name == "edge":
        return "mp3"
    if provider_name == "sovits" and configured_format == "opus":
        return "wav"
    return configured_format


@dataclass(frozen=True)
class CompanionRoute:
    name: str
    enabled: bool
    selected: bool
    voice_input: str
    reply: str
    image: str
    missing_channel_credentials: bool = False

    @property
    def synthesizes(self) -> bool:
        return (
            self.enabled
            and not self.missing_channel_credentials
            and self.reply in _AUDIO_REPLY_MODES
        )


def channel_capabilities(
    route: str,
    voice: VoiceReplyConfig | None,
    provider: str,
    *,
    enabled: bool = True,
    transcription_configured: bool = False,
    provider_configured: bool = True,
    missing_channel_credentials: bool = False,
) -> CompanionRoute:
    base = route.lower().partition("/")[0]
    targets = {name.strip().lower() for name in voice.channels} if voice else set()
    selected = base in targets or route.lower() in targets
    if base in _TRANSCRIBE:
        voice_input = "transcribe" if transcription_configured else "needs_key"
    elif base in _PLATFORM_TRANSCRIPT:
        voice_input = "platform"
    else:
        voice_input = "unavailable"

    if base == "webui":
        image = "inline"
    elif base in _IMAGE_ATTACHMENTS:
        image = "attachment"
    elif base in {"mochat", "websocket"}:
        image = "reference"
    else:
        image = "unavailable"

    if base not in {"qq", "telegram"}:
        reply = "unsupported"
    elif not voice or not voice.enabled:
        reply = "off"
    elif not selected:
        reply = "unselected"
    else:
        fmt = effective_voice_format(provider, voice.response_format)
        if base == "qq":
            reply = "voice_note" if fmt == "silk" else "needs_silk"
        elif fmt == "opus":
            reply = "voice_note"
        elif fmt in {"mp3", "wav", "aac"}:
            reply = "audio"
        else:
            reply = "document"
    if reply in _AUDIO_REPLY_MODES and not provider_configured:
        reply = "incomplete"
    return CompanionRoute(
        route, enabled, selected, voice_input, reply, image, missing_channel_credentials
    )


def _enabled_route_credentials(config: Config) -> dict[str, bool]:
    """Map enabled routes to their statically known outbound voice transport prerequisites."""

    def field(section: Any, name: str, default=None):
        return (
            section.get(name, default)
            if isinstance(section, dict)
            else getattr(section, name, default)
        )

    def has_credentials(name: str, instance: Any) -> bool:
        required = {"telegram": ("token",), "qq": ("app_id", "secret")}.get(name, ())
        return all((field(instance, key) or "").strip() for key in required)

    routes = {}
    for name, section in config.channels:
        if name == "voice_reply" or not field(section, "enabled", False):
            continue
        instances = field(section, "instances")
        if instances is None:
            routes[name] = has_credentials(name, section)
        else:
            for instance in instances:
                alias = field(instance, "name")
                if alias:
                    routes[f"{name}/{alias}"] = has_credentials(name, instance)
    if (
        config.gateway.webui.enabled
        and config.gateway.admin.enabled
        and config.gateway.admin.auth_key
    ):
        routes["webui"] = True
    return routes


def enabled_routes(config: Config) -> list[str]:
    """Return configured route names even if their login credentials are still missing."""
    return list(_enabled_route_credentials(config))


def voice_provider_settings(
    voice: VoiceReplyConfig, persona: PersonaVoiceSettings, chat_key: str | None
) -> tuple[str, list[str]]:
    provider = persona.provider or voice.provider
    missing = []
    if provider == "openai" and not (voice.api_key or chat_key or "").strip():
        missing.append("channels.voiceReply.apiKey")
    if provider == "sovits":
        if not (persona.refer_wav_path or voice.sovits_refer_wav_path).strip():
            missing.append("channels.voiceReply.sovitsReferWavPath")
        if not (persona.prompt_text or voice.sovits_prompt_text).strip():
            missing.append("channels.voiceReply.sovitsPromptText")
    return provider, missing


@dataclass(frozen=True)
class CompanionCapabilities:
    provider: str
    missing_settings: tuple[str, ...]
    routes: tuple[CompanionRoute, ...]


def configured_capabilities(
    config: Config, workspace: Path, persona: str | None
) -> CompanionCapabilities:
    """Include disabled/unknown targets explicitly named by the operator."""
    pool = config.agents.defaults.provider_pool
    # ProviderPoolProvider exposes its first target's key to VoiceReplyHandler.
    chat_key = (
        getattr(config.providers, pool.targets[0].provider).api_key
        if pool and pool.targets
        else config.get_api_key()
    )
    provider, missing = voice_provider_settings(
        config.channels.voice_reply,
        load_persona_voice_settings(workspace, persona),
        chat_key,
    )
    active = _enabled_route_credentials(config)
    names = list(active)
    voice = config.channels.voice_reply
    for target in voice.channels:
        target = target.strip().lower()
        if target and not any(
            route.lower() == target or route.lower().partition("/")[0] == target for route in names
        ):
            names.append(target)
    transcription = getattr(config.providers, config.channels.transcription_provider)
    routes = tuple(
        channel_capabilities(
            name,
            voice,
            provider,
            enabled=name in active,
            missing_channel_credentials=name in active and not active[name],
            transcription_configured=bool(transcription.api_key),
            provider_configured=not missing,
        )
        for name in names
    )
    return CompanionCapabilities(provider, tuple(missing), routes)


def describe_capability(route: CompanionRoute, language: str) -> str:
    availability = ""
    if not route.enabled:
        availability = text(language, "companion_route_inactive")
    elif route.missing_channel_credentials:
        availability = text(language, "companion_route_credentials_missing")
    return text(
        language,
        "companion_route_description",
        route=route.name,
        input=text(language, f"companion_input_{route.voice_input}"),
        reply=text(language, f"companion_reply_{route.reply}"),
        image=text(language, f"companion_image_{route.image}"),
        inactive=availability,
    )
