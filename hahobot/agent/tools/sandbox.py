"""Sandbox backends for shell command execution."""

import asyncio
import os
import shlex
from pathlib import Path
from tempfile import TemporaryFile

from hahobot.config.paths import get_media_dir

SANDBOX_SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"


def _sandbox_argv(
    sandbox: str, command: str, workspace: str, cwd: str, env_fd: int | None = None
) -> list[str]:
    """Wrap command in a bubblewrap sandbox (requires bwrap in container).

    Only the workspace is bind-mounted read-write; its parent dir (which holds
    config.json) is hidden behind a fresh tmpfs.  The media directory is
    bind-mounted read-only so exec commands can read uploaded attachments.
    """
    if sandbox != "bwrap":
        raise ValueError(f"Unknown sandbox backend {sandbox!r}. Available: ['bwrap']")
    ws = Path(workspace).resolve()
    if ws == ws.parent:
        raise ValueError("bwrap requires a workspace below the filesystem root")
    media = get_media_dir().resolve()

    try:
        sandbox_cwd = str(ws / Path(cwd).resolve().relative_to(ws))
    except ValueError:
        sandbox_cwd = str(ws)

    required = ["/usr"]
    optional = [
        "/bin",
        "/lib",
        "/lib64",
        "/etc/alternatives",
        "/etc/ssl/certs",
        "/etc/resolv.conf",
        "/etc/ld.so.cache",
    ]

    args = [
        "bwrap",
        "--new-session",
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-ipc",
        "--clearenv",
    ]
    if env_fd is not None:
        args += ["--args", str(env_fd)]
    for path in required:
        args += ["--ro-bind", path, path]
    for path in optional:
        args += ["--ro-bind-try", path, path]
    args += [
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    if ws.parent != Path("/") and ws.parent != Path("/tmp"):
        args += ["--tmpfs", str(ws.parent)]  # mask config dir
    args += [
        "--dir",
        str(ws),  # recreate workspace mount point
        "--bind",
        str(ws),
        str(ws),
        "--ro-bind",
        str(media),
        str(media),  # read-only access to media
        "--chdir",
        sandbox_cwd,
        "--",
        "sh",
        "-c",
        command,
    ]
    return args


def wrap_command(sandbox: str, command: str, workspace: str, cwd: str) -> str:
    """Return the quoted sandbox command for display."""
    return shlex.join(_sandbox_argv(sandbox, command, workspace, cwd))


async def spawn_sandbox(
    sandbox: str, command: str, workspace: str, cwd: str, env: dict[str, str]
) -> asyncio.subprocess.Process:
    """Launch bwrap directly and apply the tool environment only inside its namespaces."""
    # --args keeps explicitly forwarded values out of the launcher's environment
    # and process listing. bwrap closes the anonymous file before starting sh.
    with TemporaryFile() as options:
        for key, value in env.items():
            if "\x00" in value:
                raise ValueError(f"Invalid environment value for {key}")
            options.write(
                b"--setenv\x00" + os.fsencode(key) + b"\x00" + os.fsencode(value) + b"\x00"
            )
        options.seek(0)
        return await asyncio.create_subprocess_exec(
            *_sandbox_argv(sandbox, command, workspace, cwd, options.fileno()),
            pass_fds=(options.fileno(),),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(Path(workspace).resolve()),
            env={"PATH": SANDBOX_SYSTEM_PATH},
            start_new_session=True,
        )
