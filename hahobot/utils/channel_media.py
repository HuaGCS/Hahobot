"""Storage and HTTP boundaries for untrusted inbound channel attachments."""

from __future__ import annotations

import asyncio
import hashlib
import zlib
from pathlib import Path
from tempfile import mkdtemp

import httpx

from hahobot.security.network import PinnedDNSAsyncTransport
from hahobot.utils.helpers import safe_filename


async def _attachment_bytes(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None:
        if not declared.isascii() or not declared.isdecimal():
            raise ValueError("Invalid attachment Content-Length")
        if int(declared) > max_bytes:
            raise ValueError("Attachment exceeds download size limit")
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    data = bytearray()
    if encoding in {"identity", ""}:
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > max_bytes:
                raise ValueError("Attachment exceeds download size limit")
            data.extend(chunk)
    elif encoding == "gzip":
        # httpx decompresses a whole network chunk before yielding from aiter_bytes().
        # Bound zlib's output allocation as well as the accumulated attachment.
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        wire_size = 0
        async for raw in response.aiter_raw():
            wire_size += len(raw)
            if wire_size > max_bytes:
                raise ValueError("Attachment exceeds download size limit")
            while raw:
                if decoder.eof:  # Concatenated gzip members.
                    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                remaining = max_bytes - len(data)
                chunk = decoder.decompress(raw, remaining + 1)
                if len(chunk) > remaining:
                    raise ValueError("Attachment exceeds download size limit")
                data.extend(chunk)
                raw = decoder.unused_data
        if not decoder.eof:
            raise ValueError("Incomplete gzip attachment")
    else:
        raise ValueError("Unsupported attachment Content-Encoding")
    return bytes(data)


async def fetch_external_media(
    url: str, *, max_bytes: int = 32 * 1024 * 1024, timeout: float = 30
) -> httpx.Response:
    """Fetch bounded attachment content within one deadline for all validated hops."""
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(
            transport=PinnedDNSAsyncTransport(),
            headers={"Accept-Encoding": "gzip, identity"},
            timeout=timeout,
            trust_env=False,
        ) as client,
    ):
        for _ in range(6):  # Initial request plus at most five redirects.
            async with client.stream("GET", url) as response:
                if response.next_request is not None:
                    # HTTPX automatic redirects eagerly buffer the redirect body.
                    url = str(response.next_request.url)
                    continue
                response.raise_for_status()
                data = await _attachment_bytes(response, max_bytes)
                buffered = httpx.Response(
                    response.status_code, content=data, request=response.request
                )
                # Preserve original headers without asking httpx to decode the payload again.
                buffered.headers = response.headers.copy()
                return buffered
        raise httpx.TooManyRedirects("Exceeded five attachment redirects", request=response.request)


def _clean_component(value: str) -> str:
    printable = "".join(ch if ch.isprintable() else "_" for ch in value)
    return safe_filename(printable).replace("..", "_").strip(" .")


def save_inbound_media(base: Path, filename: str, data: bytes, *owners: str) -> Path:
    """Store a new regular file under the trusted base and distinct owner directories."""
    if base.is_symlink():
        raise ValueError("Attachment directory is a symlink")
    base = base.resolve()
    directory = base
    for owner in owners:
        component = _clean_component(owner)
        if not component or component != owner or component.startswith("%"):
            component = "%" + hashlib.sha256(owner.encode()).hexdigest()
        directory /= component

    name = _clean_component(filename.replace("\\", "/").rsplit("/", 1)[-1]) or "attachment"
    path = directory / name
    path.resolve().relative_to(base)
    if directory.resolve() != directory or path.is_symlink():
        raise ValueError("Attachment destination contains a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    try:
        handle = path.open("xb")
    except FileExistsError:
        # Preserve a previous attachment that has the same display name.
        path = Path(mkdtemp(dir=directory)) / name
        handle = path.open("xb")
    try:
        with handle:
            handle.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path
