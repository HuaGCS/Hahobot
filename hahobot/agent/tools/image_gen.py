"""Image generation tool with persona reference-image support."""

from __future__ import annotations

import base64
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from math import gcd
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from loguru import logger

from hahobot.agent.personas import resolve_persona_reference_image
from hahobot.agent.tools.base import Tool
from hahobot.agent.tools.context import bind_tool_context
from hahobot.security.network import (
    PinnedDNSAsyncTransport,
    UnsafeURLRequestError,
    resolve_url_target,
)
from hahobot.utils.helpers import detect_image_mime, ensure_dir

_DEFAULT_BASE_URL = "https://api.openai.com/v1"
_OPENAI_SIZE_DEFAULT = "1024x1024"
_GEMINI_DEFAULT_ASPECT_RATIO = "1:1"
_GEMINI_DEFAULT_IMAGE_SIZE = "2K"
_IMAGE_DOWNLOAD_MAX_BYTES = 32 * 1024 * 1024
_IMAGE_DOWNLOAD_MAX_REDIRECTS = 5
# Aspect ratios documented for every Gemini image model using generateContent.
_GEMINI_COMMON_ASPECT_RATIOS = frozenset(
    {"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"}
)
# Gemini 3.1 Flash and Flash Lite additionally accept extreme aspect ratios.
_GEMINI_31_FLASH_ASPECT_RATIOS = frozenset(
    {*_GEMINI_COMMON_ASPECT_RATIOS, "1:4", "4:1", "1:8", "8:1"}
)
# Gemini 3 Pro image models accept these sizes. Gemini 3.1 Flash adds 512,
# while Gemini 3.1 Flash Lite supports only 1K.
_GEMINI_3_IMAGE_SIZES = frozenset({"1K", "2K", "4K"})
_GEMINI_31_FLASH_IMAGE_SIZES = frozenset({"512", *_GEMINI_3_IMAGE_SIZES})
_GEMINI_31_FLASH_LITE_IMAGE_SIZES = frozenset({"1K"})
_MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_SUFFIX_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _gemini_supported_aspect_ratios(model: str) -> frozenset[str]:
    """Return the documented aspect ratios for a generateContent image model."""
    normalized = model.lower()
    if "gemini-3.1-flash-lite-image" in normalized or "gemini-3.1-flash-image" in normalized:
        return _GEMINI_31_FLASH_ASPECT_RATIOS
    if "gemini-" in normalized and "image" in normalized:
        return _GEMINI_COMMON_ASPECT_RATIOS
    return frozenset()


def _gemini_supported_image_sizes(model: str) -> frozenset[str]:
    """Return the documented image-size tokens for a generateContent image model."""
    normalized = model.lower()
    if "gemini-3.1-flash-lite-image" in normalized:
        return _GEMINI_31_FLASH_LITE_IMAGE_SIZES
    if "gemini-3.1-flash-image" in normalized:
        return _GEMINI_31_FLASH_IMAGE_SIZES
    if "gemini-3-pro-image" in normalized:
        return _GEMINI_3_IMAGE_SIZES
    return frozenset()


def _gemini_image_config(
    model: str,
    aspect_ratio: str | None,
    image_size: str | None,
) -> dict[str, str]:
    """Build the model-scoped ``responseFormat.image`` request payload."""
    config: dict[str, str] = {}
    if aspect_ratio and aspect_ratio in _gemini_supported_aspect_ratios(model):
        config["aspectRatio"] = aspect_ratio
    if image_size:
        normalized_size = image_size.strip().upper()
        if normalized_size in _gemini_supported_image_sizes(model):
            config["imageSize"] = normalized_size
    return config


def _gemini_hints_from_size(size: str | None) -> tuple[str, str]:
    """Translate the tool's WxH size into Gemini aspect-ratio and size tokens."""
    if not size:
        return _GEMINI_DEFAULT_ASPECT_RATIO, _GEMINI_DEFAULT_IMAGE_SIZE

    parts = size.lower().split("x", 1)
    if len(parts) != 2:
        return _GEMINI_DEFAULT_ASPECT_RATIO, _GEMINI_DEFAULT_IMAGE_SIZE
    try:
        width, height = (int(part.strip()) for part in parts)
    except ValueError:
        return _GEMINI_DEFAULT_ASPECT_RATIO, _GEMINI_DEFAULT_IMAGE_SIZE
    if width <= 0 or height <= 0:
        return _GEMINI_DEFAULT_ASPECT_RATIO, _GEMINI_DEFAULT_IMAGE_SIZE

    divisor = gcd(width, height)
    exact_ratio = f"{width // divisor}:{height // divisor}"
    if exact_ratio in _GEMINI_31_FLASH_ASPECT_RATIOS:
        aspect_ratio = exact_ratio
    elif width == height:
        aspect_ratio = "1:1"
    elif width > height:
        aspect_ratio = "16:9" if width / height >= 1.7 else "4:3"
    else:
        aspect_ratio = "9:16" if height / width >= 1.7 else "3:4"

    longest_side = max(width, height)
    if longest_side <= 512:
        image_size = "512"
    elif longest_side <= 1024:
        image_size = "1K"
    elif longest_side <= 2048:
        image_size = "2K"
    else:
        image_size = "4K"
    return aspect_ratio, image_size


@dataclass(frozen=True)
class _ReferenceImage:
    path: Path
    data: bytes
    mime_type: str


class ImageGenTool(Tool):
    """Generate or edit images and save them under workspace/out."""

    def __init__(
        self,
        *,
        workspace: Path,
        api_key: str = "",
        base_url: str = _DEFAULT_BASE_URL,
        model: str = "gpt-image-1",
        proxy: str | None = None,
        timeout: int = 180,
        reference_image: str = "",
        restrict_to_workspace: bool = False,
    ) -> None:
        self._workspace = workspace
        self._api_key = api_key
        self.base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        self.model = model
        self.proxy = proxy
        self.timeout = timeout
        self._default_reference = reference_image
        self.restrict_to_workspace = restrict_to_workspace
        self._persona: ContextVar[str | None] = ContextVar("image_gen_persona", default=None)

    def update_config(
        self,
        *,
        workspace: Path,
        api_key: str,
        base_url: str,
        model: str,
        proxy: str | None,
        timeout: int,
        reference_image: str,
        restrict_to_workspace: bool,
    ) -> None:
        """Update the tool configuration in place for hot reloads."""
        self._workspace = workspace
        self._api_key = api_key
        self.base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        self.model = model
        self.proxy = proxy
        self.timeout = timeout
        self._default_reference = reference_image
        self.restrict_to_workspace = restrict_to_workspace

    def set_persona(self, persona: str | None) -> None:
        """Bind the current session persona for __default__ reference resolution."""
        bind_tool_context(self._persona, persona)

    @property
    def name(self) -> str:
        return "image_gen"

    @property
    def description(self) -> str:
        return (
            "Generate an image from a prompt, or edit existing image files when "
            "'reference_image' is provided. Separate multiple reference images with '|'. "
            "Use '__default__' to load the active persona's default reference image, or "
            "'__default__:scene' for a scene-specific reference configured in that persona's "
            ".hahobot/st_manifest.json. Generated files are saved under workspace/out, and "
            "you must call the 'message' tool with the returned path in 'media' to send the "
            "image to the user."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": (
                        "Describe the image to generate, or the edit/composition instructions to "
                        "apply to the reference image(s)."
                    ),
                },
                "reference_image": {
                    "type": "string",
                    "description": (
                        "Optional local file path(s) used as reference input. Separate multiple "
                        "paths with '|'. Use '__default__' or '__default__:scene' to resolve the "
                        "active persona's configured reference images."
                    ),
                },
                "size": {
                    "type": "string",
                    "description": "Optional size such as '1024x1024', '1792x1024', or '1024x1792'.",
                },
                "quality": {
                    "type": "string",
                    "enum": ["standard", "hd"],
                    "description": "Optional quality hint for OpenAI-compatible image APIs.",
                },
                "style": {
                    "type": "string",
                    "enum": ["vivid", "natural"],
                    "description": "Optional style hint for OpenAI-compatible image APIs.",
                },
            },
            "required": ["prompt"],
        }

    def _is_gemini_model(self) -> bool:
        lower = self.model.lower()
        return "gemini" in lower and "image" in lower

    def _is_grok_model(self) -> bool:
        lower = self.model.lower()
        return "grok" in lower or "aurora" in lower

    def _default_output_dir(self) -> Path:
        return ensure_dir(self._workspace / "out" / "image_gen")

    def _resolve_default_reference(self, scene: str | None = None) -> Path | None:
        resolved = resolve_persona_reference_image(self._workspace, self._persona.get(), scene)
        if resolved:
            return Path(resolved)

        if self._default_reference:
            return self._resolve_literal_path(self._default_reference)
        return None

    def _resolve_literal_path(self, raw: str) -> Path | None:
        cleaned = raw.strip()
        if not cleaned:
            return None

        path = Path(cleaned).expanduser()
        candidate = (
            path.resolve(strict=False)
            if path.is_absolute()
            else (self._workspace / path).resolve(strict=False)
        )
        if self.restrict_to_workspace:
            workspace_root = self._workspace.resolve(strict=False)
            if not candidate.is_relative_to(workspace_root):
                raise PermissionError(f"Reference image path is outside the workspace: {candidate}")
        return candidate

    def _resolve_reference_token(self, token: str) -> Path | None:
        cleaned = token.strip()
        if not cleaned:
            return None

        if cleaned == "__default__":
            return self._resolve_default_reference()
        if cleaned.startswith("__default__:"):
            scene = cleaned.split(":", 1)[1].strip()
            return self._resolve_default_reference(scene or None)
        return self._resolve_literal_path(cleaned)

    def _reference_tokens(self, value: str | None) -> list[str]:
        if not value:
            return []
        return [token.strip() for token in value.split("|") if token.strip()]

    def _load_reference_images(self, reference_image: str | None) -> list[_ReferenceImage]:
        refs: list[_ReferenceImage] = []
        for token in self._reference_tokens(reference_image):
            path = self._resolve_reference_token(token)
            if path is None:
                raise FileNotFoundError(f"No reference image configured for selector: {token}")
            if not path.exists() or not path.is_file():
                raise FileNotFoundError(f"Reference image not found: {path}")
            data = path.read_bytes()
            mime = detect_image_mime(data) or _SUFFIX_MIME.get(path.suffix.lower()) or "image/jpeg"
            refs.append(_ReferenceImage(path=path, data=data, mime_type=mime))
        return refs

    async def execute(
        self,
        prompt: str,
        reference_image: str | None = None,
        size: str | None = None,
        quality: str = "standard",
        style: str = "vivid",
        **kwargs: Any,
    ) -> str:
        if not self._api_key:
            return "Error: Image generation API key not configured. Set tools.imageGen.apiKey in config."

        try:
            ref_images = self._load_reference_images(reference_image)
        except PermissionError as exc:
            return f"Error: {exc}"
        except OSError as exc:
            return f"Error: {exc}"

        if self._is_gemini_model():
            return await self._execute_gemini(prompt, size, ref_images)
        if ref_images:
            if self._is_grok_model():
                return await self._execute_grok_edit(prompt, ref_images)
            return await self._execute_openai_edit(prompt, size, quality, style, ref_images)
        return await self._execute_openai(prompt, size, quality, style)

    async def _execute_openai(
        self,
        prompt: str,
        size: str | None,
        quality: str,
        style: str,
    ) -> str:
        url = f"{self.base_url}/images/generations"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        body: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "n": 1,
            "size": size or _OPENAI_SIZE_DEFAULT,
        }
        if not self._is_grok_model():
            if quality and quality != "standard":
                body["quality"] = quality
            if style and style != "vivid":
                body["style"] = style

        logger.info("ImageGen: generating image with model {}", self.model)
        try:
            async with httpx.AsyncClient(
                proxy=self.proxy,
                timeout=float(self.timeout),
                trust_env=True,
            ) as client:
                resp = await client.post(url, json=body, headers=headers)
                resp.raise_for_status()
                return await self._handle_openai_image_payload(resp.json())
        except httpx.HTTPStatusError as exc:
            return self._format_http_error(exc)
        except httpx.TimeoutException:
            return f"Error: Request timed out after {self.timeout}s."
        except Exception as exc:
            logger.exception("Image generation failed")
            return f"Error generating image: {exc}"

    async def _execute_openai_edit(
        self,
        prompt: str,
        size: str | None,
        quality: str,
        style: str,
        ref_images: list[_ReferenceImage],
    ) -> str:
        url = f"{self.base_url}/images/edits"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        data: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "size": size or _OPENAI_SIZE_DEFAULT,
        }
        if quality and quality != "standard":
            data["quality"] = quality
        if style and style != "vivid":
            data["style"] = style

        files = [
            (
                "image",
                (
                    ref.path.name
                    or f"reference{index}{_MIME_EXTENSIONS.get(ref.mime_type, '.png')}",
                    ref.data,
                    ref.mime_type,
                ),
            )
            for index, ref in enumerate(ref_images, start=1)
        ]

        logger.info("ImageGen: editing image with {} reference inputs", len(ref_images))
        try:
            async with httpx.AsyncClient(
                proxy=self.proxy,
                timeout=float(self.timeout),
                trust_env=True,
            ) as client:
                resp = await client.post(url, data=data, files=files, headers=headers)
                resp.raise_for_status()
                return await self._handle_openai_image_payload(resp.json())
        except httpx.HTTPStatusError as exc:
            return self._format_http_error(exc)
        except httpx.TimeoutException:
            return f"Error: Request timed out after {self.timeout}s."
        except Exception as exc:
            logger.exception("Image edit failed")
            return f"Error editing image: {exc}"

    async def _execute_gemini(
        self,
        prompt: str,
        size: str | None,
        ref_images: list[_ReferenceImage],
    ) -> str:
        aspect_ratio, image_size = _gemini_hints_from_size(size)

        body_parts: list[dict[str, Any]] = []
        for ref in ref_images:
            body_parts.append(
                {
                    "inlineData": {
                        "mimeType": ref.mime_type,
                        "data": base64.b64encode(ref.data).decode(),
                    }
                }
            )
        body_parts.append({"text": prompt})
        generation_config: dict[str, Any] = {"responseModalities": ["IMAGE"]}
        image_config = _gemini_image_config(self.model, aspect_ratio, image_size)
        if image_config:
            # Gemini Flash image models accept these plain-string hints under
            # imageConfig. The older responseFormat.image form is rejected by
            # current v1beta endpoints for variants such as Flash Lite.
            generation_config["imageConfig"] = image_config

        body = {
            "contents": [{"parts": body_parts}],
            "generationConfig": generation_config,
        }
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }

        try:
            async with httpx.AsyncClient(
                proxy=self.proxy,
                timeout=float(max(self.timeout, 300)),
                trust_env=True,
            ) as client:
                resp = await client.post(url, json=body, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                parts = data["candidates"][0]["content"]["parts"]
                image_part = next(part for part in parts if "inlineData" in part)
                return await self._save_base64(image_part["inlineData"]["data"])
        except httpx.HTTPStatusError as exc:
            return self._format_http_error(exc)
        except httpx.TimeoutException:
            return f"Error: Request timed out after {max(self.timeout, 300)}s."
        except Exception as exc:
            logger.exception("Gemini image generation failed")
            return f"Error generating image: {exc}"

    async def _execute_grok_edit(self, prompt: str, ref_images: list[_ReferenceImage]) -> str:
        url = f"{self.base_url}/images/edits"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        images = [
            {
                "type": "image_url",
                "url": f"data:{ref.mime_type};base64,{base64.b64encode(ref.data).decode()}",
            }
            for ref in ref_images
        ]
        body: dict[str, Any] = {"model": self.model, "prompt": prompt}
        body["image" if len(images) == 1 else "images"] = images[0] if len(images) == 1 else images

        try:
            async with httpx.AsyncClient(
                proxy=self.proxy,
                timeout=float(self.timeout),
                trust_env=True,
            ) as client:
                resp = await client.post(url, json=body, headers=headers)
                resp.raise_for_status()
                return await self._handle_openai_image_payload(resp.json())
        except httpx.HTTPStatusError as exc:
            return self._format_http_error(exc)
        except httpx.TimeoutException:
            return f"Error: Request timed out after {self.timeout}s."
        except Exception as exc:
            logger.exception("Grok image edit failed")
            return f"Error editing image: {exc}"

    async def _handle_openai_image_payload(self, data: dict[str, Any]) -> str:
        images = data.get("data")
        if not isinstance(images, list) or not images:
            return "Error: No image data returned by the API."
        image_payload = images[0]
        if not isinstance(image_payload, dict):
            return "Error: Unexpected image payload shape."
        if isinstance(image_payload.get("b64_json"), str):
            return await self._save_base64(image_payload["b64_json"])
        if isinstance(image_payload.get("url"), str):
            return await self._download_image(image_payload["url"])
        return "Error: No usable image payload returned by the API."

    def _success_message(self, path: Path) -> str:
        return (
            f"Image generated successfully.\nFile path: {path}\n\n"
            f"Next step: call the 'message' tool with media=['{path}'] to send it to the user."
        )

    async def _save_base64(self, b64_data: str) -> str:
        try:
            path = (
                self._default_output_dir()
                / f"gen_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.png"
            )
            path.write_bytes(base64.b64decode(b64_data))
            return self._success_message(path)
        except Exception as exc:
            return f"Error saving image: {exc}"

    async def _download_image(
        self,
        url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> str:
        try:
            client_kwargs: dict[str, Any] = {
                "follow_redirects": False,
                "timeout": float(min(self.timeout, 60)),
                "trust_env": False,
            }
            if self.proxy:
                client_kwargs["proxy"] = self.proxy
            else:
                client_kwargs["transport"] = PinnedDNSAsyncTransport(inner=transport)

            async with httpx.AsyncClient(**client_kwargs) as client:
                current_url = url
                for _ in range(_IMAGE_DOWNLOAD_MAX_REDIRECTS + 1):
                    if self.proxy:
                        ok, error, _ = await resolve_url_target(
                            current_url,
                            trust_remote_dns=True,
                        )
                        if not ok:
                            return f"Error downloading image: blocked unsafe URL: {error}"

                    async with client.stream("GET", current_url) as resp:
                        if resp.is_redirect:
                            location = resp.headers.get("location")
                            if not location:
                                return "Error downloading image: redirect missing Location header."
                            current_url = urljoin(str(resp.url), location)
                            continue

                        resp.raise_for_status()
                        declared_size = resp.headers.get("content-length")
                        if declared_size:
                            try:
                                if int(declared_size) > _IMAGE_DOWNLOAD_MAX_BYTES:
                                    return "Error downloading image: exceeded the 32 MiB limit."
                            except ValueError:
                                pass

                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > _IMAGE_DOWNLOAD_MAX_BYTES:
                                return "Error downloading image: exceeded the 32 MiB limit."
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                        break
                else:
                    return "Error downloading image: exceeded the redirect limit."

            mime = detect_image_mime(raw)
            if mime is None:
                return "Error downloading image: response was not a supported image."
            suffix = _MIME_EXTENSIONS[mime]
            path = (
                self._default_output_dir()
                / f"gen_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{suffix}"
            )
            path.write_bytes(raw)
            return self._success_message(path)
        except UnsafeURLRequestError as exc:
            return f"Error downloading image: blocked unsafe URL: {exc}"
        except httpx.HTTPStatusError as exc:
            return self._format_http_error(exc)
        except httpx.TimeoutException:
            return f"Error: Download timed out after {min(self.timeout, 60)}s."
        except Exception as exc:
            return f"Error downloading image: {exc}"

    def _format_http_error(self, exc: httpx.HTTPStatusError) -> str:
        try:
            payload = exc.response.json()
        except Exception:
            payload = {}
        message = ""
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "")
            elif isinstance(error, str):
                message = error
        if not message:
            try:
                message = exc.response.text[:300]
            except Exception:
                message = str(exc)
        return f"Error: API {exc.response.status_code} - {message}"
