"""Persona and scene editor pages for the admin UI."""

from __future__ import annotations

import base64
import json
import re
import shutil
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.resources import files as pkg_files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

from aiohttp import web

from hahobot.agent.commands.scene import (
    available_scene_names,
    build_scene_generation_spec,
    extract_generated_path,
    render_scene_caption,
)
from hahobot.agent.memory_metadata import summarize_memory_metadata
from hahobot.agent.personas import (
    DEFAULT_PERSONA,
    PERSONA_METADATA_DIRNAME,
    PERSONA_ST_MANIFEST_FILENAME,
    PERSONA_VOICE_FILENAME,
    list_personas,
    normalize_persona_name,
    normalize_response_filter_tags,
    persona_workspace,
    personas_root,
    resolve_persona_name,
)
from hahobot.agent.tools.image_gen import ImageGenTool
from hahobot.companion_capabilities import configured_capabilities, describe_capability
from hahobot.gateway.admin.base import (
    _admin_language,
    _load_current_config,
    _page,
    _pretty_json,
    _read_json_text,
    _read_text,
    _redirect,
    _require_admin_auth,
    _runtime_workspace,
    _t,
)
from hahobot.gateway.admin.constants import (
    _LEGACY_USER_INSIGHTS_SECTION_TITLES,
    _LEGACY_USER_PROFILE_SECTION_TITLES,
    _LEGACY_USER_PROFILE_TITLE_RE,
    _LEGACY_USER_RELATIONSHIP_SECTION_TITLES,
    _SCENE_NAME_RE,
)
from hahobot.utils.helpers import _write_text_atomic, detect_image_mime
from hahobot.utils.memory_lock import persona_write_lock


@dataclass(frozen=True)
class PersonaScenePreview:
    """Admin-side scene preview result."""

    scene_name: str
    brief: str
    caption: str
    image_path: Path
    image_data_url: str | None


def _scene_preview_image_data_url(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    mime = detect_image_mime(raw) or "image/png"
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _scene_preview_form_defaults(request: web.Request, persona: str) -> dict[str, str]:
    scenes = available_scene_names(_runtime_workspace(request), persona)
    return {
        "scene_name": scenes[0] if scenes else "daily",
        "scene_brief": "",
    }


def _scene_template_form_defaults(
    request: web.Request,
    persona: str,
    *,
    preview: PersonaScenePreview | None = None,
    preview_form: dict[str, str] | None = None,
) -> dict[str, str]:
    if preview is None:
        defaults = _scene_preview_form_defaults(request, persona)
        return {
            "scene_name": defaults["scene_name"],
            "scene_prompt": "",
            "scene_caption": "",
        }
    persona_label = persona if persona != DEFAULT_PERSONA else _t(request, "scene_persona_fallback")
    caption = (
        preview.caption.replace(persona_label, "{persona}") if persona_label else preview.caption
    )
    return {
        "scene_name": preview.scene_name,
        "scene_prompt": (preview_form or {}).get("scene_brief", ""),
        "scene_caption": caption,
    }


def _validate_scene_name(request: web.Request, name: str) -> str:
    normalized = name.strip()
    if not _SCENE_NAME_RE.fullmatch(normalized):
        raise ValueError(_t(request, "admin_persona_scene_template_invalid_name"))
    return normalized


def _save_persona_scene_template(
    request: web.Request,
    *,
    persona: str,
    scene_name: str,
    scene_prompt: str,
    scene_caption: str,
) -> None:
    normalized_scene = _validate_scene_name(request, scene_name)
    path = _persona_file_map(_runtime_workspace(request), persona)["st_manifest.json"]
    raw_manifest = _read_text(path)
    manifest = _parse_json_object_text(
        raw_manifest,
        object_required_message=_t(request, "admin_json_object_required"),
    )
    prompts = manifest.get("scene_prompts")
    if not isinstance(prompts, dict):
        prompts = {}
    captions = manifest.get("scene_captions")
    if not isinstance(captions, dict):
        captions = {}

    prompt_value = scene_prompt.strip()
    caption_value = scene_caption.strip()
    if prompt_value:
        prompts[normalized_scene] = prompt_value
    else:
        prompts.pop(normalized_scene, None)
    if caption_value:
        captions[normalized_scene] = caption_value
    else:
        captions.pop(normalized_scene, None)

    if prompts:
        manifest["scene_prompts"] = prompts
    else:
        manifest.pop("scene_prompts", None)
    if captions:
        manifest["scene_captions"] = captions
    else:
        manifest.pop("scene_captions", None)

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_text_atomic(path, _pretty_json(manifest) + "\n" if manifest else "")


async def _generate_persona_scene_preview(
    request: web.Request,
    *,
    persona: str,
    scene_name: str,
    scene_brief: str,
) -> PersonaScenePreview:
    config = _load_current_config(request)
    image_cfg = config.tools.image_gen
    if not image_cfg.enabled:
        raise ValueError(_t(request, "scene_tool_disabled"))

    workspace = _runtime_workspace(request)
    spec = build_scene_generation_spec(
        workspace,
        persona=persona,
        subcommand=scene_name,
        brief=scene_brief or None,
        image_gen_default_reference=image_cfg.reference_image,
    )
    if spec is None:
        items = "\n".join(f"- {name}" for name in available_scene_names(workspace, persona))
        raise ValueError(_t(request, "scene_unknown", name=scene_name, items=items))

    tool = ImageGenTool(
        workspace=workspace,
        api_key=image_cfg.api_key,
        base_url=image_cfg.base_url,
        model=image_cfg.model,
        proxy=image_cfg.proxy,
        timeout=image_cfg.timeout,
        reference_image=image_cfg.reference_image,
        restrict_to_workspace=config.tools.restrict_to_workspace,
    )
    tool.set_persona(persona)
    params: dict[str, str] = {"prompt": spec.prompt}
    if spec.reference_selector:
        params["reference_image"] = spec.reference_selector
    result = await tool.execute(**params)
    output_path = Path(extract_generated_path(result) or "")
    if not output_path.exists():
        raise ValueError(result if isinstance(result, str) else _t(request, "generic_error"))
    return PersonaScenePreview(
        scene_name=scene_name,
        brief=scene_brief,
        caption=render_scene_caption(
            _admin_language(request),
            persona_label=persona
            if persona != DEFAULT_PERSONA
            else _t(request, "scene_persona_fallback"),
            spec=spec,
        ),
        image_path=output_path,
        image_data_url=_scene_preview_image_data_url(output_path),
    )


def _normalize_markdown_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip().strip("#")).strip().lower()


def _default_user_template_text() -> str:
    try:
        return (pkg_files("hahobot") / "templates" / "USER.md").read_text(encoding="utf-8")
    except Exception:
        return "# Relationship\n"


def _split_markdown_level2_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    normalized = text.replace("\r\n", "\n").strip()
    if not normalized:
        return "", []

    lines = normalized.split("\n")
    preamble: list[str] = []
    sections: list[tuple[str, str]] = []
    current_heading: str | None = None
    current_lines: list[str] = []

    for line in lines:
        if line.startswith("## "):
            if current_heading is None:
                current_heading = line
            else:
                sections.append((current_heading, "\n".join(current_lines).strip()))
                current_heading = line
            current_lines = []
            continue

        if current_heading is None:
            preamble.append(line)
        else:
            current_lines.append(line)

    if current_heading is not None:
        sections.append((current_heading, "\n".join(current_lines).strip()))

    return "\n".join(preamble).strip(), sections


def _join_markdown_block(heading: str, body: str) -> str:
    body = body.strip()
    return f"{heading}\n\n{body}".strip() if body else heading.strip()


def _append_markdown_blocks(existing: str, blocks: list[str]) -> str:
    merged = existing.strip()
    for block in blocks:
        candidate = block.strip()
        if not candidate:
            continue
        if candidate in merged:
            continue
        merged = f"{merged}\n\n{candidate}".strip() if merged else candidate
    return merged


def _section_body(block: str) -> str:
    lines = block.strip().splitlines()
    if len(lines) >= 3 and lines[0].startswith("## "):
        return "\n".join(lines[2:]).strip()
    return block.strip()


def _classify_legacy_user_sections(
    user_text: str,
) -> tuple[str, list[str], list[str], list[str], bool]:
    preamble, sections = _split_markdown_level2_sections(user_text)
    if not sections:
        return user_text, [], [], [], False

    moved_profile: list[str] = []
    moved_insights: list[str] = []
    kept_sections: list[str] = []

    for heading, body in sections:
        title = _normalize_markdown_title(heading[3:])
        block = _join_markdown_block(heading, body)
        if title in _LEGACY_USER_PROFILE_SECTION_TITLES:
            moved_profile.append(block)
        elif title in _LEGACY_USER_INSIGHTS_SECTION_TITLES:
            moved_insights.append(block)
        else:
            kept_sections.append(block)

    preamble = preamble.strip()
    is_legacy_profile_shell = bool(
        preamble and _LEGACY_USER_PROFILE_TITLE_RE.match(preamble.splitlines()[0].strip())
    )
    return preamble, moved_profile, moved_insights, kept_sections, is_legacy_profile_shell


def _legacy_user_migration_preview(
    user_text: str,
    profile_text: str,
    insights_text: str,
) -> dict[str, Any] | None:
    migrated_user, migrated_profile, migrated_insights, moved_profile, moved_insights = (
        _migrate_legacy_user_sections(user_text, profile_text, insights_text)
    )
    if moved_profile == 0 and moved_insights == 0:
        return None

    result_files: list[dict[str, str]] = []
    if migrated_user.strip() != user_text.strip():
        result_files.append({"name": "USER.md", "content": migrated_user})
    if migrated_profile.strip() != profile_text.strip():
        result_files.append({"name": "PROFILE.md", "content": migrated_profile})
    if migrated_insights.strip() != insights_text.strip():
        result_files.append({"name": "INSIGHTS.md", "content": migrated_insights})

    return {
        "profile_count": moved_profile,
        "insights_count": moved_insights,
        "result_files": result_files,
    }


def _migrate_legacy_user_sections(
    user_text: str,
    profile_text: str,
    insights_text: str,
) -> tuple[str, str, str, int, int]:
    preamble, moved_profile, moved_insights, kept_sections, is_legacy_profile_shell = (
        _classify_legacy_user_sections(user_text)
    )
    if not moved_profile and not moved_insights:
        return user_text, profile_text, insights_text, 0, 0

    migrated_profile = _append_markdown_blocks(profile_text, moved_profile)
    migrated_insights = _append_markdown_blocks(insights_text, moved_insights)

    if is_legacy_profile_shell:
        user_parts = ["# Relationship"]
        if kept_sections:
            for block in kept_sections:
                title = _normalize_markdown_title(block.splitlines()[0][3:])
                user_parts.append(
                    _section_body(block)
                    if title in _LEGACY_USER_RELATIONSHIP_SECTION_TITLES
                    else block
                )
            migrated_user = "\n\n".join(part for part in user_parts if part.strip())
        else:
            migrated_user = _default_user_template_text().strip()
    else:
        parts = [preamble] if preamble else []
        parts.extend(kept_sections)
        migrated_user = "\n\n".join(part for part in parts if part.strip()).strip()
        if not migrated_user:
            migrated_user = _default_user_template_text().strip()

    return (
        migrated_user,
        migrated_profile,
        migrated_insights,
        len(moved_profile),
        len(moved_insights),
    )


_PERSONA_MANIFEST_KNOWN_KEYS = (
    "reference_image",
    "referenceImage",
    "reference_images",
    "referenceImages",
    "scene_prompts",
    "scenePrompts",
    "scene_captions",
    "sceneCaptions",
    "response_filter_tags",
    "responseFilterTags",
)


def _parse_json_object_text(raw: str, *, object_required_message: str) -> dict[str, Any]:
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(object_required_message)
    return data


def _manifest_tags_to_text(value: Any) -> str:
    return ", ".join(normalize_response_filter_tags(value))


def _manifest_map_rows(value: Any) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if isinstance(value, dict):
        for key in sorted(value):
            raw_value = value.get(key)
            if not isinstance(key, str) or not isinstance(raw_value, str):
                continue
            rows.append({"key": key.strip(), "value": raw_value.strip()})
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            rows.append(
                {
                    "key": str(item.get("key", "") or "").strip(),
                    "value": str(item.get("value", "") or "").strip(),
                }
            )
    elif isinstance(value, str):
        rows = [
            {"key": key, "value": mapped}
            for key, mapped in _parse_manifest_mapping_lines(
                value,
                invalid_message="invalid row: {line}",
            ).items()
        ]
    return rows or [{"key": "", "value": ""}]


def _persona_manifest_form_values(raw_manifest: str) -> dict[str, Any]:
    try:
        data = _parse_json_object_text(
            raw_manifest,
            object_required_message="manifest must be object",
        )
    except Exception:
        data = {}

    return {
        "response_filter_tags": _manifest_tags_to_text(
            data.get("response_filter_tags", data.get("responseFilterTags"))
        ),
        "reference_image": str(
            data.get("reference_image", data.get("referenceImage")) or ""
        ).strip(),
        "reference_images_rows": _manifest_map_rows(
            data.get("reference_images", data.get("referenceImages"))
        ),
        "scene_prompts_rows": _manifest_map_rows(
            data.get("scene_prompts", data.get("scenePrompts"))
        ),
        "scene_captions_rows": _manifest_map_rows(
            data.get("scene_captions", data.get("sceneCaptions"))
        ),
    }


def _parse_manifest_mapping_lines(raw: str, *, invalid_message: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line_no, raw_line in enumerate(raw.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if "=" not in line:
            raise ValueError(invalid_message.format(line=line_no))
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValueError(invalid_message.format(line=line_no))
        result[key] = value
    return result


def _parse_manifest_mapping_rows(rows: Any, *, invalid_message: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(rows, list):
        return result
    for index, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "") or "").strip()
        value = str(item.get("value", "") or "").strip()
        if not key and not value:
            continue
        if not key or not value:
            raise ValueError(invalid_message.format(line=index))
        result[key] = value
    return result


def _manifest_rows_from_form(form: Any, field_name: str) -> list[dict[str, str]]:
    keys = [str(value) for value in form.getall(f"{field_name}_key", [])]
    values = [str(value) for value in form.getall(f"{field_name}_value", [])]
    if not keys and not values and field_name in form:
        legacy_value = str(form.get(field_name, ""))
        try:
            return _manifest_map_rows(legacy_value)
        except Exception:
            return (
                [{"key": legacy_value.strip(), "value": ""}]
                if legacy_value.strip()
                else [{"key": "", "value": ""}]
            )
    row_count = max(len(keys), len(values), 1)
    return [
        {
            "key": keys[index] if index < len(keys) else "",
            "value": values[index] if index < len(values) else "",
        }
        for index in range(row_count)
    ]


def _merge_persona_manifest_form(
    *,
    raw_manifest: str,
    form_values: dict[str, str],
    object_required_message: str,
    mapping_invalid_message: str,
) -> str:
    data = _parse_json_object_text(
        raw_manifest,
        object_required_message=object_required_message,
    )
    merged = dict(data)
    for key in _PERSONA_MANIFEST_KNOWN_KEYS:
        merged.pop(key, None)

    tags = normalize_response_filter_tags(form_values.get("response_filter_tags"))
    if tags:
        merged["response_filter_tags"] = list(tags)

    reference_image = form_values.get("reference_image", "").strip()
    if reference_image:
        merged["reference_image"] = reference_image

    reference_images = _parse_manifest_mapping_rows(
        form_values.get("reference_images_rows", []),
        invalid_message=mapping_invalid_message,
    )
    if reference_images:
        merged["reference_images"] = reference_images

    scene_prompts = _parse_manifest_mapping_rows(
        form_values.get("scene_prompts_rows", []),
        invalid_message=mapping_invalid_message,
    )
    if scene_prompts:
        merged["scene_prompts"] = scene_prompts

    scene_captions = _parse_manifest_mapping_rows(
        form_values.get("scene_captions_rows", []),
        invalid_message=mapping_invalid_message,
    )
    if scene_captions:
        merged["scene_captions"] = scene_captions

    return _pretty_json(merged) if merged else ""


def _persona_file_map(workspace: Path, persona: str) -> dict[str, Path]:
    root = persona_workspace(workspace, persona)
    return {
        "SOUL.md": root / "SOUL.md",
        "USER.md": root / "USER.md",
        "PROFILE.md": root / "PROFILE.md",
        "INSIGHTS.md": root / "INSIGHTS.md",
        "STYLE.md": root / "STYLE.md",
        "LORE.md": root / "LORE.md",
        "VOICE.json": root / PERSONA_VOICE_FILENAME,
        "st_manifest.json": root / PERSONA_METADATA_DIRNAME / PERSONA_ST_MANIFEST_FILENAME,
    }


def _save_persona_files(root: Path, values: dict[Path, str]) -> None:
    """Commit validated editor values, restoring earlier files if a later change fails."""
    with ExitStack() as creation:
        if not root.exists():
            root.mkdir(parents=True)
            creation.callback(root.rmdir)
        with persona_write_lock(root):
            _apply_persona_files(root, values)
        creation.pop_all()


def _apply_persona_files(root: Path, values: dict[Path, str]) -> None:
    required = (root / "SOUL.md", root / "USER.md")
    scaffold = (*required, root / "memory/MEMORY.md", root / "memory/HISTORY.md")
    contents: dict[Path, str | None] = {path: "" for path in scaffold if not path.exists()}
    for path, value in values.items():
        if path in required or value.strip():
            contents[path] = value.rstrip() + "\n" if value else ""
        else:
            contents[path] = None  # An empty optional field deletes its file.

    with ExitStack() as scratch, ExitStack() as rollback:
        for directory in (root / "memory", root / PERSONA_METADATA_DIRNAME):
            if not directory.exists():
                directory.mkdir(parents=True)
                rollback.callback(directory.rmdir)
        for path, content in contents.items():
            backup = None
            if path.exists() or path.is_symlink():
                # A private sibling directory keeps rollback on the same filesystem and
                # retains the original bytes, permissions and symlink on replacement.
                backup_dir = scratch.enter_context(TemporaryDirectory(dir=path.parent))
                backup = Path(backup_dir) / path.name
                shutil.copy2(path, backup, follow_symlinks=False)
            if content is None:
                if backup is None:
                    continue
                path.unlink()
            else:
                _write_text_atomic(path, content)
            if backup is None:
                rollback.callback(path.unlink, missing_ok=True)
            else:
                rollback.callback(backup.replace, path)
        rollback.pop_all()


def _render_personas_page(
    request: web.Request,
    *,
    flash: str | None = None,
    error: str | None = None,
) -> web.Response:
    workspace = _runtime_workspace(request)
    personas = [
        {
            "name": persona,
            "label": _t(request, "admin_default_persona_label")
            if persona == DEFAULT_PERSONA
            else persona,
            "path": persona_workspace(workspace, persona),
        }
        for persona in list_personas(workspace)
    ]

    return _page(
        template_name="gateway/admin/personas.html",
        title=_t(request, "admin_personas_title"),
        heading=_t(request, "admin_personas_heading"),
        request=request,
        flash=flash,
        error=error,
        personas=personas,
        workspace_path=workspace,
    )


async def _admin_personas_page(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    flash = request.query.get("saved")
    if flash == "created":
        flash = _t(request, "admin_persona_created")
    elif flash == "updated":
        flash = _t(request, "admin_persona_updated")
    else:
        flash = None
    return _render_personas_page(request, flash=flash)


async def _admin_persona_create(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    form = await request.post()
    raw_name = str(form.get("name", "")).strip()
    normalized = normalize_persona_name(raw_name)
    if not normalized or normalized == DEFAULT_PERSONA:
        return _render_personas_page(
            request,
            error=_t(request, "admin_error_invalid_persona_name"),
        )

    root = personas_root(_runtime_workspace(request))
    persona_dir = root / normalized
    if persona_dir.exists():
        raise _redirect(request, f"/admin/personas/{quote(normalized, safe='')}")

    _save_persona_files(persona_dir, {})
    raise _redirect(request, f"/admin/personas/{quote(normalized, safe='')}?saved=created")


def _resolved_persona_or_404(request: web.Request) -> str:
    requested = request.match_info["persona"]
    workspace = _runtime_workspace(request)
    if requested == DEFAULT_PERSONA:
        return DEFAULT_PERSONA
    resolved = resolve_persona_name(workspace, requested)
    if resolved is None:
        raise web.HTTPNotFound()
    return resolved


def _render_persona_detail_page(
    request: web.Request,
    *,
    persona: str,
    values: dict[str, str],
    manifest_form_values: dict[str, Any] | None = None,
    scene_preview_form: dict[str, str] | None = None,
    scene_preview: PersonaScenePreview | None = None,
    scene_preview_error: str | None = None,
    scene_template_form: dict[str, str] | None = None,
    scene_template_error: str | None = None,
    migration_preview: dict[str, Any] | None = None,
    flash: str | None = None,
    error: str | None = None,
) -> web.Response:
    persona_root = persona_workspace(_runtime_workspace(request), persona)
    scene_values = manifest_form_values or _persona_manifest_form_values(values["st_manifest.json"])
    preview_form = scene_preview_form or _scene_preview_form_defaults(request, persona)
    show_template_form = scene_preview is not None or scene_template_error is not None
    template_form = scene_template_form or _scene_template_form_defaults(
        request,
        persona,
        preview=scene_preview,
        preview_form=preview_form,
    )

    scene_options = [*available_scene_names(_runtime_workspace(request), persona), "generate"]
    selected_scene = preview_form.get("scene_name")
    if selected_scene and selected_scene not in scene_options:
        scene_options.append(selected_scene)

    return _page(
        template_name="gateway/admin/persona_detail.html",
        title=_t(request, "admin_persona_title", persona=persona),
        heading=_t(request, "admin_persona_heading", persona=persona),
        request=request,
        flash=flash,
        error=error,
        persona_name=persona,
        persona_root=persona_root,
        capability_heading=_t(request, "companion_route_heading"),
        capability_descriptions=[
            describe_capability(row, _admin_language(request))
            for row in configured_capabilities(
                _load_current_config(request), _runtime_workspace(request), persona
            ).routes
        ],
        values=values,
        manifest=scene_values,
        scene_options=scene_options,
        preview_form=preview_form,
        preview=scene_preview,
        preview_error=scene_preview_error,
        show_template_form=show_template_form,
        template_form=template_form,
        template_error=scene_template_error,
        migration=migration_preview,
        profile=summarize_memory_metadata(values["PROFILE.md"]),
        insights=summarize_memory_metadata(values["INSIGHTS.md"]),
    )


async def _admin_persona_page(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    persona = _resolved_persona_or_404(request)
    files = _persona_file_map(_runtime_workspace(request), persona)
    values = {
        "SOUL.md": _read_text(files["SOUL.md"]),
        "USER.md": _read_text(files["USER.md"]),
        "PROFILE.md": _read_text(files["PROFILE.md"]),
        "INSIGHTS.md": _read_text(files["INSIGHTS.md"]),
        "STYLE.md": _read_text(files["STYLE.md"]),
        "LORE.md": _read_text(files["LORE.md"]),
        "VOICE.json": _read_json_text(files["VOICE.json"]),
        "st_manifest.json": _read_json_text(files["st_manifest.json"]),
    }
    flash = None
    if request.query.get("saved") == "created":
        flash = _t(request, "admin_persona_created")
    elif request.query.get("saved") == "updated":
        flash = _t(request, "admin_persona_updated")
    elif request.query.get("scene_saved") == "1":
        flash = _t(request, "admin_persona_scene_saved", scene=request.query.get("scene", ""))
    elif request.query.get("migrated") == "1":
        flash = _t(
            request,
            "admin_persona_migrated",
            profile=request.query.get("profile", "0"),
            insights=request.query.get("insights", "0"),
        )
    elif request.query.get("migrated") == "none":
        flash = _t(request, "admin_persona_migrate_noop")
    return _render_persona_detail_page(
        request,
        persona=persona,
        values=values,
        migration_preview=_legacy_user_migration_preview(
            values["USER.md"],
            values["PROFILE.md"],
            values["INSIGHTS.md"],
        ),
        flash=flash,
    )


async def _admin_persona_scene_preview(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    persona = _resolved_persona_or_404(request)
    form = await request.post()
    files = _persona_file_map(_runtime_workspace(request), persona)
    values = {
        "SOUL.md": _read_text(files["SOUL.md"]),
        "USER.md": _read_text(files["USER.md"]),
        "PROFILE.md": _read_text(files["PROFILE.md"]),
        "INSIGHTS.md": _read_text(files["INSIGHTS.md"]),
        "STYLE.md": _read_text(files["STYLE.md"]),
        "LORE.md": _read_text(files["LORE.md"]),
        "VOICE.json": _read_json_text(files["VOICE.json"]),
        "st_manifest.json": _read_json_text(files["st_manifest.json"]),
    }
    preview_form = {
        "scene_name": str(form.get("scene_name", "")).strip() or "daily",
        "scene_brief": str(form.get("scene_brief", "")).strip(),
    }
    try:
        preview = await _generate_persona_scene_preview(
            request,
            persona=persona,
            scene_name=preview_form["scene_name"],
            scene_brief=preview_form["scene_brief"],
        )
    except Exception as exc:
        return _render_persona_detail_page(
            request,
            persona=persona,
            values=values,
            scene_preview_form=preview_form,
            scene_preview_error=str(exc),
            migration_preview=_legacy_user_migration_preview(
                values["USER.md"],
                values["PROFILE.md"],
                values["INSIGHTS.md"],
            ),
        )
    return _render_persona_detail_page(
        request,
        persona=persona,
        values=values,
        scene_preview_form=preview_form,
        scene_preview=preview,
        scene_template_form=_scene_template_form_defaults(
            request,
            persona,
            preview=preview,
            preview_form=preview_form,
        ),
        migration_preview=_legacy_user_migration_preview(
            values["USER.md"],
            values["PROFILE.md"],
            values["INSIGHTS.md"],
        ),
    )


async def _admin_persona_scene_template_save(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    persona = _resolved_persona_or_404(request)
    form = await request.post()
    files = _persona_file_map(_runtime_workspace(request), persona)
    values = {
        "SOUL.md": _read_text(files["SOUL.md"]),
        "USER.md": _read_text(files["USER.md"]),
        "PROFILE.md": _read_text(files["PROFILE.md"]),
        "INSIGHTS.md": _read_text(files["INSIGHTS.md"]),
        "STYLE.md": _read_text(files["STYLE.md"]),
        "LORE.md": _read_text(files["LORE.md"]),
        "VOICE.json": _read_json_text(files["VOICE.json"]),
        "st_manifest.json": _read_json_text(files["st_manifest.json"]),
    }
    template_form = {
        "scene_name": str(form.get("scene_name", "")).strip(),
        "scene_prompt": str(form.get("scene_prompt", "")),
        "scene_caption": str(form.get("scene_caption", "")),
    }
    preview_form = {
        "scene_name": str(form.get("preview_scene_name", "")).strip() or "daily",
        "scene_brief": str(form.get("preview_scene_brief", "")).strip()
        or template_form["scene_prompt"].strip(),
    }
    try:
        _save_persona_scene_template(
            request,
            persona=persona,
            scene_name=template_form["scene_name"],
            scene_prompt=template_form["scene_prompt"],
            scene_caption=template_form["scene_caption"],
        )
    except (ValueError, OSError) as exc:
        return _render_persona_detail_page(
            request,
            persona=persona,
            values=values,
            scene_preview_form=preview_form,
            scene_template_form=template_form,
            scene_template_error=_t(request, "admin_persona_scene_template_save_failed", error=exc),
            migration_preview=_legacy_user_migration_preview(
                values["USER.md"],
                values["PROFILE.md"],
                values["INSIGHTS.md"],
            ),
        )
    raise _redirect(
        request,
        f"/admin/personas/{quote(persona, safe='')}?scene_saved=1&scene={quote(template_form['scene_name'], safe='')}",
    )


async def _admin_persona_submit(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    persona = _resolved_persona_or_404(request)
    form = await request.post()
    files = _persona_file_map(_runtime_workspace(request), persona)
    manifest_form_values = {
        "response_filter_tags": str(form.get("manifest_response_filter_tags", "")),
        "reference_image": str(form.get("manifest_reference_image", "")),
        "reference_images_rows": _manifest_rows_from_form(form, "manifest_reference_images"),
        "scene_prompts_rows": _manifest_rows_from_form(form, "manifest_scene_prompts"),
        "scene_captions_rows": _manifest_rows_from_form(form, "manifest_scene_captions"),
    }
    values = {
        "SOUL.md": str(form.get("soul_md", "")),
        "USER.md": str(form.get("user_md", "")),
        "PROFILE.md": str(form.get("profile_md", "")),
        "INSIGHTS.md": str(form.get("insights_md", "")),
        "STYLE.md": str(form.get("style_md", "")),
        "LORE.md": str(form.get("lore_md", "")),
        "VOICE.json": str(form.get("voice_json", "")),
        "st_manifest.json": str(form.get("manifest_json", "")),
    }

    try:
        values["st_manifest.json"] = _merge_persona_manifest_form(
            raw_manifest=values["st_manifest.json"],
            form_values=manifest_form_values,
            object_required_message=_t(request, "admin_json_object_required"),
            mapping_invalid_message=_t(
                request,
                "admin_persona_scene_map_invalid",
                line="{line}",
            ),
        )
        if values["VOICE.json"].strip():
            voice = _parse_json_object_text(
                values["VOICE.json"],
                object_required_message=_t(request, "admin_json_object_required"),
            )
            values["VOICE.json"] = _pretty_json(voice)
        _save_persona_files(
            files["SOUL.md"].parent, {files[key]: value for key, value in values.items()}
        )
    except Exception as exc:
        return _render_persona_detail_page(
            request,
            persona=persona,
            values=values,
            manifest_form_values=manifest_form_values,
            migration_preview=_legacy_user_migration_preview(
                values["USER.md"],
                values["PROFILE.md"],
                values["INSIGHTS.md"],
            ),
            error=str(exc),
        )

    raise _redirect(request, f"/admin/personas/{quote(persona, safe='')}?saved=updated")


async def _admin_persona_migrate_user(request: web.Request) -> web.Response:
    _require_admin_auth(request)
    persona = _resolved_persona_or_404(request)
    files = _persona_file_map(_runtime_workspace(request), persona)
    try:
        with persona_write_lock(files["USER.md"].parent):
            values = {
                "USER.md": _read_text(files["USER.md"]),
                "PROFILE.md": _read_text(files["PROFILE.md"]),
                "INSIGHTS.md": _read_text(files["INSIGHTS.md"]),
            }

            user_md, profile_md, insights_md, moved_profile, moved_insights = (
                _migrate_legacy_user_sections(
                    values["USER.md"],
                    values["PROFILE.md"],
                    values["INSIGHTS.md"],
                )
            )
            if moved_profile == 0 and moved_insights == 0:
                raise _redirect(request, f"/admin/personas/{quote(persona, safe='')}?migrated=none")

            _save_persona_files(
                files["USER.md"].parent,
                {
                    files["USER.md"]: user_md,
                    files["PROFILE.md"]: profile_md,
                    files["INSIGHTS.md"]: insights_md,
                },
            )
    except web.HTTPFound:
        raise
    except Exception as exc:
        page_values = {
            "SOUL.md": _read_text(files["SOUL.md"]),
            "USER.md": _read_text(files["USER.md"]),
            "PROFILE.md": _read_text(files["PROFILE.md"]),
            "INSIGHTS.md": _read_text(files["INSIGHTS.md"]),
            "STYLE.md": _read_text(files["STYLE.md"]),
            "LORE.md": _read_text(files["LORE.md"]),
            "VOICE.json": _read_json_text(files["VOICE.json"]),
            "st_manifest.json": _read_json_text(files["st_manifest.json"]),
        }
        return _render_persona_detail_page(
            request,
            persona=persona,
            values=page_values,
            migration_preview=_legacy_user_migration_preview(
                page_values["USER.md"],
                page_values["PROFILE.md"],
                page_values["INSIGHTS.md"],
            ),
            error=str(exc),
        )

    raise _redirect(
        request,
        f"/admin/personas/{quote(persona, safe='')}?migrated=1&profile={moved_profile}&insights={moved_insights}",
    )
