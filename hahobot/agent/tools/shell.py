"""Shell execution tool."""

import asyncio
import codecs
import os
import re
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from loguru import logger

from hahobot.agent.tools.base import Tool, tool_parameters
from hahobot.agent.tools.exec_approval import (
    ExecApprovalContext,
    ExecApprovalStore,
    PendingExecRequest,
)
from hahobot.agent.tools.sandbox import SANDBOX_SYSTEM_PATH, spawn_sandbox
from hahobot.agent.tools.schema import (
    BooleanSchema,
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from hahobot.config.paths import get_media_dir

_IS_WINDOWS = sys.platform == "win32"
_STREAM_READ_SIZE = 8192
_PROCESS_TREE_OWNER_ATTR = "_hahobot_process_tree_owner"


@runtime_checkable
class _ProcessTreeOwner(Protocol):
    creation_flags: int

    def assign_and_resume(self, pid: int) -> None: ...

    def release(self) -> None: ...

    def terminate(self) -> None: ...


class _BoundedTextCapture:
    """Retain a fixed-size head/tail preview while counting all decoded characters."""

    def __init__(self, max_chars: int) -> None:
        self.max_chars = max(1, max_chars)
        self._head_limit = self.max_chars // 2
        self._tail_limit = self.max_chars - self._head_limit
        self._whole: str | None = ""
        self._head = ""
        self._tail = ""
        self.total_chars = 0
        self.has_non_whitespace = False

    def feed(self, text: str) -> None:
        if not text:
            return
        self.total_chars += len(text)
        if not self.has_non_whitespace and any(not char.isspace() for char in text):
            self.has_non_whitespace = True

        if self._whole is not None:
            combined = self._whole + text
            if len(combined) <= self.max_chars:
                self._whole = combined
                return
            self._head = combined[: self._head_limit]
            self._tail = combined[-self._tail_limit :]
            self._whole = None
            return

        self._tail = (self._tail + text)[-self._tail_limit :]

    @property
    def preview(self) -> str:
        if self._whole is not None:
            return self._whole
        return self._head + self._tail


async def _read_stream_bounded(
    stream: asyncio.StreamReader,
    *,
    max_chars: int,
) -> _BoundedTextCapture:
    """Drain one subprocess pipe without retaining its complete output in memory."""
    capture = _BoundedTextCapture(max_chars)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := await stream.read(_STREAM_READ_SIZE):
        capture.feed(decoder.decode(chunk))
    capture.feed(decoder.decode(b"", final=True))
    return capture


def _reap_pid(pid: int) -> None:
    """Best-effort reap of an owned subprocess on Unix."""
    if _IS_WINDOWS:
        return
    waitpid = getattr(os, "waitpid", None)
    wnohang = getattr(os, "WNOHANG", None)
    if waitpid is None or wnohang is None:
        return
    try:
        waitpid(pid, wnohang)
    except (ProcessLookupError, ChildProcessError) as e:
        logger.debug("Process already reaped or not found: {}", e)


@tool_parameters(
    tool_parameters_schema(
        command=StringSchema("The shell command to execute"),
        working_dir=StringSchema("Optional working directory for the command"),
        timeout=IntegerSchema(
            60,
            description=(
                "Timeout in seconds. Increase for long-running commands "
                "like compilation or installation (default 60, max 600)."
            ),
            minimum=1,
            maximum=600,
        ),
        requires_confirmation=BooleanSchema(
            description=(
                "Whether this command needs explicit user approval. In the default model "
                "confirmation mode, set true for commands that mutate important state, "
                "affect external systems, install software, or otherwise merit review; set "
                "false only for clearly safe commands. Omitting this field fails closed and "
                "requires approval."
            )
        ),
        required=["command"],
    )
)
class ExecTool(Tool):
    """Tool to execute shell commands."""

    def __init__(
        self,
        timeout: int = 60,
        working_dir: str | None = None,
        deny_patterns: list[str] | None = None,
        allow_patterns: list[str] | None = None,
        restrict_to_workspace: bool = False,
        sandbox: str = "",
        path_append: str = "",
        allowed_env_keys: list[str] | None = None,
        # Runtime factories always pass ExecToolConfig.confirmation_mode (default:
        # model). Keep raw construction backward-compatible for SDK/tests that do
        # not have a chat context in which an approval could be consumed.
        confirmation_mode: str = "allow",
        approval_store: ExecApprovalStore | None = None,
    ):
        self.timeout = timeout
        self.working_dir = working_dir
        self.sandbox = sandbox
        self.deny_patterns = deny_patterns or [
            r"\brm\s+-[rf]{1,2}\b",  # rm -r, rm -rf, rm -fr
            r"\bdel\s+/[fq]\b",  # del /f, del /q
            r"\brmdir\s+/s\b",  # rmdir /s
            r"(?:^|[;&|]\s*)format\b",  # format (as standalone command only)
            r"\b(mkfs|diskpart)\b",  # disk operations
            r"\bdd\s+if=",  # dd
            r">\s*/dev/sd",  # write to disk
            r"\b(shutdown|reboot|poweroff)\b",  # system power
            r":\(\)\s*\{.*\};\s*:",  # fork bomb
        ]
        self.allow_patterns = allow_patterns or []
        self.restrict_to_workspace = restrict_to_workspace
        self.path_append = path_append
        self.allowed_env_keys = allowed_env_keys or []
        self.confirmation_mode = confirmation_mode
        self.approval_store = approval_store or ExecApprovalStore()

    def set_context(
        self,
        channel: str,
        chat_id: str,
        session_key: str | None = None,
        sender_id: str | None = None,
        *,
        refresh: bool = False,
    ) -> None:
        """Bind approval routing to the current async task via ContextVar."""
        normalized_session = session_key or f"{channel}:{chat_id}"
        existing = self.approval_store.current_context()
        if (
            not refresh
            and existing is not None
            and existing.session_key == normalized_session
            and existing.sender_id == (sender_id or "")
            and existing.channel == channel
            and existing.chat_id == chat_id
        ):
            return
        self.approval_store.set_context(
            session_key=normalized_session,
            sender_id=sender_id or "",
            channel=channel,
            chat_id=chat_id,
        )

    def bind_approval_context(self, context: ExecApprovalContext) -> None:
        """Bind a turn generation captured before a background task was spawned."""
        self.approval_store.bind_context(context)

    @property
    def name(self) -> str:
        return "exec"

    _MAX_TIMEOUT = 600
    _MAX_OUTPUT = 10_000

    @property
    def description(self) -> str:
        return (
            "Execute a shell command and return its output. "
            "Prefer read_file/write_file/edit_file over cat/echo/sed, "
            "and grep/glob over shell find/grep. "
            "Use -y or --yes flags to avoid interactive prompts. "
            "Output is truncated at 10 000 chars; timeout defaults to 60s."
        )

    @property
    def exclusive(self) -> bool:
        return True

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Keep malformed model approval judgments fail-closed through validation.

        The generic tool caster intentionally accepts common string spellings for
        booleans. That convenience is unsafe for this one field: a model-provided
        ``"false"`` must not become the exact boolean ``False`` that authorizes
        execution in model mode. Normalize every present non-boolean judgment to
        ``True`` before the usual casts and schema validation.
        """
        guarded = dict(params)
        if "requires_confirmation" in guarded and not isinstance(
            guarded["requires_confirmation"], bool
        ):
            guarded["requires_confirmation"] = True
        return super().cast_params(guarded)

    async def execute(
        self,
        command: str,
        working_dir: str | None = None,
        timeout: int | None = None,
        requires_confirmation: bool | None = None,
        **kwargs: Any,
    ) -> str:
        workspace_root = Path(self.working_dir or os.getcwd()).expanduser()
        if working_dir:
            requested_dir = Path(working_dir).expanduser()
            cwd_path = (
                requested_dir if requested_dir.is_absolute() else workspace_root / requested_dir
            )
        else:
            cwd_path = workspace_root
        cwd = str(cwd_path.resolve())
        safety_error = await self._safety_error(command, cwd)
        if safety_error:
            return safety_error

        if self._needs_confirmation(requires_confirmation):
            context = self.approval_store.current_context()
            if context is None:
                return (
                    "Error: Command requires confirmation, but no session/sender context is "
                    "available; no process was started"
                )
            if not self.approval_store.context_is_current(context):
                return (
                    "Error: This command belongs to a session state that was reset; "
                    "no process was started"
                )
            if not self.approval_store.command_is_presentable(command):
                return (
                    "Error: Command requires confirmation but is too long to present safely "
                    f"({len(command)} raw characters); no process was started"
                )
            request = self.approval_store.enqueue(
                command=command,
                working_dir=cwd,
                timeout=timeout,
                context=context,
            )
            if request is None:
                if not self.approval_store.context_is_current(context):
                    return (
                        "Error: This command belongs to a session state that was reset; "
                        "no process was started"
                    )
                return (
                    "Error: The pending exec approval queue is full; "
                    "no process was started. Ask the user to run /approve, /approve all, or /new "
                    "before retrying."
                )
            confirmation = self._confirmation_required(request)
            if len(confirmation) > self.approval_store.max_result_chars:
                self.approval_store.discard(request.request_id)
                return (
                    "Error: Command requires confirmation but its exact approval preview exceeds "
                    "the configured tool-result budget; no process was started"
                )
            return confirmation

        return await self._execute_after_safety(command, cwd=cwd, timeout=timeout)

    async def execute_approved(self, request: PendingExecRequest) -> str:
        """Execute one consumed approval after re-running every current guard."""
        if not self.approval_store.context_is_current(request.context):
            return "Error: Approved command was invalidated by a session reset"
        safety_error = await self._safety_error(request.command, request.working_dir)
        if safety_error:
            return safety_error
        if not self.approval_store.context_is_current(request.context):
            return "Error: Approved command was invalidated by a session reset"
        return await self._execute_after_safety(
            request.command,
            cwd=request.working_dir,
            timeout=request.timeout,
        )

    def _needs_confirmation(self, requires_confirmation: bool | None) -> bool:
        mode = str(self.confirmation_mode or "model").strip().lower()
        if mode == "allow":
            return False
        if mode == "always":
            return True
        # Unknown modes and omitted/non-boolean model judgments fail closed.
        return requires_confirmation is not False

    @staticmethod
    def _confirmation_required(request: PendingExecRequest) -> str:
        return (
            "Confirmation required; no process was started.\n"
            "Ask the user to run /approve to execute the oldest pending command for this "
            "session, or /approve all to execute all commands currently pending for them. "
            "Approval is one-shot and does not change tools.exec.confirmationMode.\n"
            f"Pending exec request: {request.request_id}\n"
            f"Command (exact JSON string): {request.command_preview}\n"
            f"Working directory (exact JSON string): {request.working_dir_preview}"
        )

    async def _safety_error(self, command: str, cwd: str) -> str | None:
        guard_error = self._guard_command(command, cwd)
        if guard_error:
            return guard_error

        cwd_error = self._guard_working_dir(cwd)
        if cwd_error:
            return cwd_error

        from hahobot.security.network import contains_internal_url

        if await contains_internal_url(command.strip()):
            return "Error: Command blocked by safety guard (internal/private URL detected)"
        return None

    def _guard_working_dir(self, cwd: str) -> str | None:
        if not self.restrict_to_workspace:
            return None
        try:
            workspace_root = Path(self.working_dir or cwd).expanduser().resolve()
            target = Path(cwd).expanduser().resolve()
        except Exception:
            return "Error: Command blocked by safety guard (invalid working directory)"
        if target != workspace_root and workspace_root not in target.parents:
            return "Error: Command blocked by safety guard (working directory outside workspace)"
        return None

    async def _execute_after_safety(
        self,
        command: str,
        *,
        cwd: str,
        timeout: int | None,
    ) -> str:
        effective_timeout = min(timeout or self.timeout, self._MAX_TIMEOUT)
        env = self._build_env()

        if self.path_append:
            if _IS_WINDOWS:
                env["PATH"] = env.get("PATH", "") + ";" + self.path_append
            else:
                env["HAHOBOT_PATH_APPEND"] = self.path_append
                command = f'export PATH="$PATH{os.pathsep}$HAHOBOT_PATH_APPEND"; {command}'

        process: asyncio.subprocess.Process | None = None
        try:
            if self.sandbox and not _IS_WINDOWS:
                process = await spawn_sandbox(
                    self.sandbox, command, self.working_dir or cwd, cwd, env
                )
            else:
                if self.sandbox:
                    logger.warning(
                        "Sandbox '{}' is not supported on Windows; running unsandboxed",
                        self.sandbox,
                    )
                process = await self._spawn(command, cwd, env)

            try:
                stdout, stderr = await asyncio.wait_for(
                    self._communicate_bounded(process),
                    timeout=effective_timeout,
                )
            except TimeoutError:
                await self._kill_process_tree(process)
                return f"Error: Command timed out after {effective_timeout} seconds"
            except asyncio.CancelledError:
                await self._kill_process_tree(process)
                raise

            result = self._format_captured_output(stdout, stderr, process.returncode)
            self._release_process_tree(process)
            return result

        except Exception as e:
            if process is not None:
                await self._kill_process_tree(process)
            return f"Error executing command: {str(e)}"

    async def _communicate_bounded(
        self,
        process: asyncio.subprocess.Process,
    ) -> tuple[_BoundedTextCapture, _BoundedTextCapture]:
        """Drain stdout/stderr concurrently while retaining only bounded previews.

        Real asyncio subprocess pipes are ``StreamReader`` instances. The
        ``communicate`` fallback exists only for lightweight SDK/test doubles
        that do not expose real pipe readers; production subprocesses always use
        the bounded path.
        """
        stdout_stream = process.stdout
        stderr_stream = process.stderr
        if not isinstance(stdout_stream, asyncio.StreamReader) or not isinstance(
            stderr_stream, asyncio.StreamReader
        ):
            stdout_bytes, stderr_bytes = await process.communicate()
            stdout = _BoundedTextCapture(self._MAX_OUTPUT)
            stderr = _BoundedTextCapture(self._MAX_OUTPUT)
            stdout.feed(stdout_bytes.decode("utf-8", errors="replace"))
            stderr.feed(stderr_bytes.decode("utf-8", errors="replace"))
            return stdout, stderr

        async with asyncio.TaskGroup() as tasks:
            stdout_task = tasks.create_task(
                _read_stream_bounded(stdout_stream, max_chars=self._MAX_OUTPUT)
            )
            stderr_task = tasks.create_task(
                _read_stream_bounded(stderr_stream, max_chars=self._MAX_OUTPUT)
            )
            tasks.create_task(process.wait())
        return stdout_task.result(), stderr_task.result()

    def _format_captured_output(
        self,
        stdout: _BoundedTextCapture,
        stderr: _BoundedTextCapture,
        returncode: int | None,
    ) -> str:
        """Format bounded previews while reporting omissions from the logical full output."""
        output_parts: list[str] = []
        logical_lengths: list[int] = []

        if stdout.total_chars:
            output_parts.append(stdout.preview)
            logical_lengths.append(stdout.total_chars)

        if stderr.total_chars and stderr.has_non_whitespace:
            prefix = "STDERR:\n"
            output_parts.append(prefix + stderr.preview)
            logical_lengths.append(len(prefix) + stderr.total_chars)

        exit_text = f"\nExit code: {returncode}"
        output_parts.append(exit_text)
        logical_lengths.append(len(exit_text))

        result = "\n".join(output_parts)
        logical_length = sum(logical_lengths) + max(0, len(output_parts) - 1)
        if logical_length > self._MAX_OUTPUT:
            half = self._MAX_OUTPUT // 2
            result = (
                result[:half]
                + f"\n\n... ({logical_length - self._MAX_OUTPUT:,} chars truncated) ...\n\n"
                + result[-half:]
            )
        return result

    @staticmethod
    async def _spawn(
        command: str,
        cwd: str,
        env: dict[str, str],
    ) -> asyncio.subprocess.Process:
        """Launch *command* in a platform-appropriate shell."""
        if _IS_WINDOWS:
            windows_job: _ProcessTreeOwner | None = None
            process: asyncio.subprocess.Process | None = None
            creation_flags = 0
            if sys.platform == "win32":
                windows_job = ExecTool._create_windows_job()
                creation_flags = windows_job.creation_flags
            comspec = env.get("COMSPEC", os.environ.get("COMSPEC", "cmd.exe"))
            try:
                process = await asyncio.create_subprocess_exec(
                    comspec,
                    "/c",
                    command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=cwd,
                    env=env,
                    creationflags=creation_flags,
                )
                if windows_job is not None:
                    windows_job.assign_and_resume(process.pid)
                    setattr(process, _PROCESS_TREE_OWNER_ATTR, windows_job)
                return process
            except BaseException:
                if windows_job is not None:
                    windows_job.terminate()
                if process is not None:
                    await ExecTool._kill_process(process)
                raise
        bash = shutil.which("bash") or "/bin/bash"
        return await asyncio.create_subprocess_exec(
            bash,
            "-l",
            "-c",
            command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )

    @staticmethod
    async def _kill_process(process: asyncio.subprocess.Process) -> None:
        """Kill a subprocess and reap it to prevent zombies."""
        if process.returncode is not None:
            _reap_pid(process.pid)
            return
        try:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except TimeoutError:
                pass
        finally:
            _reap_pid(process.pid)

    @staticmethod
    async def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
        """Terminate the owned subprocess tree and reap its root process."""
        owner = ExecTool._process_tree_owner(process)
        try:
            if owner is not None:
                owner.terminate()
            elif _IS_WINDOWS:
                if process.returncode is None:
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(
                            asyncio.to_thread(
                                subprocess.run,
                                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                check=False,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            ),
                            timeout=5.0,
                        )
            else:
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)

            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                with suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), timeout=5.0)
        finally:
            if owner is not None:
                ExecTool._drop_process_tree_owner(process)
            _reap_pid(process.pid)

    @staticmethod
    def _process_tree_owner(
        process: asyncio.subprocess.Process,
    ) -> _ProcessTreeOwner | None:
        attributes = getattr(process, "__dict__", None)
        if not isinstance(attributes, dict):
            return None
        owner = cast(dict[str, object], attributes).get(_PROCESS_TREE_OWNER_ATTR)
        return owner if isinstance(owner, _ProcessTreeOwner) else None

    @staticmethod
    def _create_windows_job() -> _ProcessTreeOwner:
        from hahobot.agent.tools._windows_job import WindowsJob

        return WindowsJob.create()

    @staticmethod
    def _drop_process_tree_owner(process: asyncio.subprocess.Process) -> None:
        with suppress(AttributeError):
            delattr(process, _PROCESS_TREE_OWNER_ATTR)

    @staticmethod
    def _release_process_tree(process: asyncio.subprocess.Process) -> None:
        owner = ExecTool._process_tree_owner(process)
        if owner is None:
            return
        owner.release()
        ExecTool._drop_process_tree_owner(process)

    def _build_env(self) -> dict[str, str]:
        """Build a minimal environment for subprocess execution.

        Ordinary Unix exec starts a login shell with HOME/LANG/TERM/PATH.
        Sandboxed exec uses a private temporary HOME and system PATH by
        default. Only explicitly configured extra variables are forwarded.

        On Windows, ``cmd.exe`` has no login-profile mechanism, so a curated
        set of system variables (including PATH) is forwarded.  API keys and
        other secrets are still excluded.
        """
        if _IS_WINDOWS:
            sr = os.environ.get("SYSTEMROOT", r"C:\Windows")
            env = {
                "SYSTEMROOT": sr,
                "COMSPEC": os.environ.get("COMSPEC", f"{sr}\\system32\\cmd.exe"),
                "USERPROFILE": os.environ.get("USERPROFILE", ""),
                "HOMEDRIVE": os.environ.get("HOMEDRIVE", "C:"),
                "HOMEPATH": os.environ.get("HOMEPATH", "\\"),
                "TEMP": os.environ.get("TEMP", f"{sr}\\Temp"),
                "TMP": os.environ.get("TMP", f"{sr}\\Temp"),
                "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
                "PATH": os.environ.get("PATH", f"{sr}\\system32;{sr}"),
                "APPDATA": os.environ.get("APPDATA", ""),
                "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
                "ProgramData": os.environ.get("ProgramData", ""),
                "ProgramFiles": os.environ.get("ProgramFiles", ""),
                "ProgramFiles(x86)": os.environ.get("ProgramFiles(x86)", ""),
                "ProgramW6432": os.environ.get("ProgramW6432", ""),
            }
            for key in self.allowed_env_keys:
                value = os.environ.get(key)
                if value is not None:
                    env[key] = value
            return env
        env = {
            "HOME": "/tmp" if self.sandbox else os.environ.get("HOME", "/tmp"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "TERM": os.environ.get("TERM", "dumb"),
            # Provide a fallback PATH for minimal/container environments where
            # bash -l may not source a profile that sets PATH.
            "PATH": SANDBOX_SYSTEM_PATH
            if self.sandbox
            else os.environ.get("PATH", SANDBOX_SYSTEM_PATH),
        }
        for key in self.allowed_env_keys:
            value = os.environ.get(key)
            if value is not None:
                env[key] = value
        return env

    def _guard_command(self, command: str, cwd: str) -> str | None:
        """Best-effort safety guard for potentially destructive commands."""
        cmd = command.strip()
        lower = cmd.lower()

        for pattern in self.deny_patterns:
            if re.search(pattern, lower):
                return "Error: Command blocked by safety guard (dangerous pattern detected)"

        if self.allow_patterns:
            # Match every top-level shell segment independently. This permits an
            # intentionally allowlisted sequence such as ``git status && git log``
            # without letting a broad whole-command regex hide an unapproved suffix.
            # Keep Hahobot's stricter deny-pattern precedence: an allowlist entry does
            # not exempt a dangerous command. Adapted from nanobot bbca32fe..d5658dbc.
            segments = self._split_shell_segments(lower)
            if not segments or not all(
                any(re.fullmatch(pattern, segment) for pattern in self.allow_patterns)
                for segment in segments
            ):
                return "Error: Command blocked by safety guard (not in allowlist)"

        if self.restrict_to_workspace:
            if "..\\" in cmd or "../" in cmd:
                return "Error: Command blocked by safety guard (path traversal detected)"

            # Use the workspace root (self.working_dir) for containment checks,
            # not the per-call cwd which may be a subdirectory.
            workspace_root = Path(self.working_dir or cwd).resolve()

            for raw in self._extract_absolute_paths(cmd):
                try:
                    expanded = os.path.expandvars(raw.strip())
                    if expanded == "~+" or expanded.startswith("~+/"):
                        expanded = str(Path(cwd) / expanded.removeprefix("~+/").removeprefix("~+"))
                    elif expanded == "~-" or expanded.startswith("~-/"):
                        oldpwd = os.environ.get("OLDPWD")
                        if not oldpwd:
                            return "Error: Command blocked by safety guard (unresolved home path)"
                        expanded = str(
                            Path(oldpwd) / expanded.removeprefix("~-/").removeprefix("~-")
                        )
                    p = Path(expanded).expanduser().resolve()
                except Exception:
                    if raw.startswith("~"):
                        return "Error: Command blocked by safety guard (unresolved home path)"
                    continue

                media_path = get_media_dir().resolve()
                if (
                    p.is_absolute()
                    and workspace_root not in p.parents
                    and p != workspace_root
                    and media_path not in p.parents
                    and p != media_path
                ):
                    return "Error: Command blocked by safety guard (path outside working dir)"

        return None

    @staticmethod
    def _split_shell_segments(command: str) -> list[str]:
        """Split a command on top-level shell chaining operators."""
        segments: list[str] = []
        current: list[str] = []
        quote: str | None = None
        escaped = False
        paren_depth = 0
        i = 0

        while i < len(command):
            ch = command[i]

            if escaped:
                current.append(ch)
                escaped = False
                i += 1
                continue

            if ch == "\\" and quote != "'":
                current.append(ch)
                escaped = True
                i += 1
                continue

            if quote is not None:
                current.append(ch)
                if ch == quote:
                    quote = None
                i += 1
                continue

            if ch in {"'", '"', "`"}:
                current.append(ch)
                quote = ch
                i += 1
                continue

            if ch == "(":
                paren_depth += 1
                current.append(ch)
                i += 1
                continue

            if ch == ")" and paren_depth > 0:
                paren_depth -= 1
                current.append(ch)
                i += 1
                continue

            operator_len = 0
            if paren_depth == 0:
                if command.startswith(("&&", "||"), i):
                    operator_len = 2
                elif ch == "&" and not (
                    (i > 0 and command[i - 1] in "<>") or command.startswith("&>", i)
                ):
                    # Preserve the background operator on its preceding segment so
                    # allowlist patterns can distinguish foreground/background use.
                    current.append(ch)
                    operator_len = 1
                elif ch in {";", "|"}:
                    operator_len = 1

            if operator_len:
                segment = "".join(current).strip()
                if segment:
                    segments.append(segment)
                current = []
                i += operator_len
                continue

            current.append(ch)
            i += 1

        segment = "".join(current).strip()
        if segment:
            segments.append(segment)
        return segments

    @staticmethod
    def _extract_absolute_paths(command: str) -> list[str]:
        # Windows: match drive-root paths like `C:\` as well as `C:\path\to\file`
        # NOTE: `*` is required so `C:\` (nothing after the slash) is still extracted.
        win_paths = re.findall(r"[A-Za-z]:\\[^\s\"'|><;]*", command)
        posix_paths = re.findall(
            r"(?:^|[\s|>='\"])(/[^\s\"'>;|<]+)", command
        )  # POSIX: /absolute only
        # At ordinary shell boundaries, keep the complete tilde-expansion family
        # (bare ``~``, ``~user``, ``~+``, and ``~-``). After ``=``, require a
        # plausible expansion character so query operators such as ``=~\"...\"``
        # are not mistaken for filesystem paths.
        home_paths = re.findall(r"(?:^|[\s|>'\"])(~[^\s\"'>;|<]*)", command)
        assigned_home_paths = re.findall(
            r"=(~(?=[/+\-\w.])[^\s\"'>;|<]*)",
            command,
        )
        return win_paths + posix_paths + home_paths + assigned_home_paths
