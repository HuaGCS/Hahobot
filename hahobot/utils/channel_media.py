"""Storage and HTTP boundaries for untrusted inbound channel attachments."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import mkdtemp

import httpx

from hahobot.security.network import PinnedDNSAsyncTransport
from hahobot.utils.helpers import safe_filename


async def fetch_external_media(url: str) -> httpx.Response:
    """Fetch without channel credentials, validating and pinning each redirect hop."""
    async with httpx.AsyncClient(
        transport=PinnedDNSAsyncTransport(),
        follow_redirects=True,
        max_redirects=5,
        timeout=30,
        trust_env=False,
    ) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response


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
