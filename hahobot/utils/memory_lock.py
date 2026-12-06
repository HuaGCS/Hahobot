"""Short synchronous write sections shared by a persona's memory owners."""

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_local = threading.local()


@contextmanager
def persona_write_lock(workspace: Path) -> Iterator[None]:
    """Serialize writers across processes. Only nest on the same thread, without awaiting."""
    root = workspace.resolve(strict=True)
    key = (os.getpid(), root)
    if not hasattr(_local, "held"):
        _local.held = set()
    if key in _local.held:
        yield
        return

    if os.name == "nt":
        import msvcrt

        # All owners allow deletion; Windows removes the lock after the last handle closes.
        fd = os.open(root / ".memory-write.lock", os.O_RDWR | os.O_CREAT | os.O_TEMPORARY, 0o600)
    else:
        import fcntl

        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        _local.held.add(key)
        try:
            yield
        finally:
            _local.held.remove(key)
    finally:
        os.close(fd)
