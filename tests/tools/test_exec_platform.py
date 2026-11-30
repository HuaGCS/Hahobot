"""Tests for cross-platform shell execution.

Verifies that ExecTool selects the correct shell, environment, path-append
strategy, and sandbox behaviour per platform — without actually running
platform-specific binaries (all subprocess calls are mocked).
"""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hahobot.agent.tools.shell import ExecTool

# ---------------------------------------------------------------------------
# _build_env
# ---------------------------------------------------------------------------


class TestBuildEnvUnix:
    def test_expected_keys(self):
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", False):
            env = ExecTool()._build_env()
        assert set(env) == {"HOME", "LANG", "TERM", "PATH"}

    def test_home_from_environ(self, monkeypatch):
        monkeypatch.setenv("HOME", "/Users/dev")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", False):
            env = ExecTool()._build_env()
        assert env["HOME"] == "/Users/dev"

    def test_secrets_excluded(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
        monkeypatch.setenv("NANOBOT_TOKEN", "tok-secret")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", False):
            env = ExecTool()._build_env()
        assert "OPENAI_API_KEY" not in env
        assert "NANOBOT_TOKEN" not in env
        for v in env.values():
            assert "secret" not in v.lower()


class TestBuildEnvWindows:
    _EXPECTED_KEYS = {
        "SYSTEMROOT",
        "COMSPEC",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "TEMP",
        "TMP",
        "PATHEXT",
        "PATH",
        "APPDATA",
        "LOCALAPPDATA",
        "ProgramData",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
    }

    def test_expected_keys(self):
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", True):
            env = ExecTool()._build_env()
        assert set(env) == self._EXPECTED_KEYS

    def test_secrets_excluded(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
        monkeypatch.setenv("NANOBOT_TOKEN", "tok-secret")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", True):
            env = ExecTool()._build_env()
        assert "OPENAI_API_KEY" not in env
        assert "NANOBOT_TOKEN" not in env
        for v in env.values():
            assert "secret" not in v.lower()

    def test_path_has_sensible_default(self):
        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch.dict("os.environ", {}, clear=True),
        ):
            env = ExecTool()._build_env()
        assert "system32" in env["PATH"].lower()

    def test_systemroot_forwarded(self, monkeypatch):
        monkeypatch.setenv("SYSTEMROOT", r"D:\Windows")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", True):
            env = ExecTool()._build_env()
        assert env["SYSTEMROOT"] == r"D:\Windows"

    def test_allowed_env_keys_are_forwarded(self, monkeypatch):
        monkeypatch.setenv("JAVA_HOME", r"C:\Java")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", True):
            env = ExecTool(allowed_env_keys=["JAVA_HOME"])._build_env()
        assert env["JAVA_HOME"] == r"C:\Java"


class TestBuildEnvUnixAllowedKeys:
    def test_allowed_env_keys_are_forwarded(self, monkeypatch):
        monkeypatch.setenv("GOPATH", "/opt/go")
        with patch("hahobot.agent.tools.shell._IS_WINDOWS", False):
            env = ExecTool(allowed_env_keys=["GOPATH"])._build_env()
        assert env["GOPATH"] == "/opt/go"


# ---------------------------------------------------------------------------
# _spawn
# ---------------------------------------------------------------------------


class TestSpawnUnix:
    @pytest.mark.asyncio
    async def test_uses_bash(self):
        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", False),
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec,
        ):
            mock_exec.return_value = AsyncMock()
            await ExecTool._spawn("echo hi", "/tmp", {"HOME": "/tmp"})

        args = mock_exec.call_args[0]
        assert "bash" in args[0]
        assert "-l" in args
        assert "-c" in args
        assert "echo hi" in args
        assert mock_exec.call_args[1]["stdin"] == asyncio.subprocess.DEVNULL
        assert mock_exec.call_args[1]["start_new_session"] is True


class TestSpawnWindows:
    @pytest.mark.asyncio
    async def test_uses_comspec_from_env(self):
        env = {"COMSPEC": r"C:\Windows\system32\cmd.exe", "PATH": ""}
        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec,
        ):
            mock_exec.return_value = AsyncMock()
            await ExecTool._spawn("dir", r"C:\Users", env)

        args = mock_exec.call_args[0]
        assert "cmd.exe" in args[0]
        assert "/c" in args
        assert "dir" in args
        assert mock_exec.call_args[1]["stdin"] == asyncio.subprocess.DEVNULL
        assert mock_exec.call_args[1]["creationflags"] == 0

    @pytest.mark.asyncio
    async def test_real_windows_path_assigns_suspended_process_to_job(self):
        env = {"COMSPEC": r"C:\Windows\system32\cmd.exe", "PATH": ""}
        process = SimpleNamespace(pid=4321)
        job = SimpleNamespace(
            creation_flags=4,
            assign_and_resume=MagicMock(),
            release=MagicMock(),
            terminate=MagicMock(),
        )
        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch("hahobot.agent.tools.shell.sys.platform", "win32"),
            patch.object(ExecTool, "_create_windows_job", return_value=job),
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec,
        ):
            mock_exec.return_value = process
            spawned = await ExecTool._spawn("dir", r"C:\Users", env)

        assert spawned is process
        assert mock_exec.call_args.kwargs["creationflags"] == 4
        job.assign_and_resume.assert_called_once_with(4321)
        assert process._hahobot_process_tree_owner is job

    @pytest.mark.asyncio
    async def test_falls_back_to_default_comspec(self):
        env = {"PATH": ""}
        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch.dict("os.environ", {}, clear=True),
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec,
        ):
            mock_exec.return_value = AsyncMock()
            await ExecTool._spawn("dir", r"C:\Users", env)

        args = mock_exec.call_args[0]
        assert args[0] == "cmd.exe"


# ---------------------------------------------------------------------------
# path_append
# ---------------------------------------------------------------------------


class TestPathAppendPlatform:
    @pytest.mark.asyncio
    async def test_unix_uses_env_backed_path_append(self):
        """On Unix, path_append is passed through env instead of interpolated directly."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"ok", b"")
        mock_proc.returncode = 0

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", False),
            patch.object(ExecTool, "_spawn", return_value=mock_proc) as mock_spawn,
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool(path_append="/opt/bin")
            await tool.execute(command="ls")

        spawned_cmd, _, spawned_env = mock_spawn.call_args[0]
        assert 'export PATH="$PATH:' in spawned_cmd
        assert "$HAHOBOT_PATH_APPEND" in spawned_cmd
        assert "/opt/bin" not in spawned_cmd
        assert spawned_cmd.endswith("ls")
        assert spawned_env["HAHOBOT_PATH_APPEND"] == "/opt/bin"

    @pytest.mark.asyncio
    async def test_unix_path_append_does_not_inject_shell_syntax(self):
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"ok", b"")
        mock_proc.returncode = 0

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", False),
            patch.object(ExecTool, "_spawn", return_value=mock_proc) as mock_spawn,
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool(path_append='/safe/bin"; echo pwned; #')
            await tool.execute(command="ls")

        spawned_cmd, _, spawned_env = mock_spawn.call_args[0]
        assert "pwned" not in spawned_cmd
        assert spawned_env["HAHOBOT_PATH_APPEND"] == '/safe/bin"; echo pwned; #'

    @pytest.mark.asyncio
    async def test_windows_modifies_env(self):
        """On Windows, path_append is appended to PATH in the env dict."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"ok", b"")
        mock_proc.returncode = 0

        captured_env = {}

        async def capture_spawn(cmd, cwd, env):
            captured_env.update(env)
            return mock_proc

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch.object(ExecTool, "_spawn", side_effect=capture_spawn),
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool(path_append=r"C:\tools\bin")
            await tool.execute(command="dir")

        assert captured_env["PATH"].endswith(r";C:\tools\bin")


# ---------------------------------------------------------------------------
# sandbox
# ---------------------------------------------------------------------------


class TestSandboxPlatform:
    @pytest.mark.asyncio
    async def test_bwrap_skipped_on_windows(self):
        """bwrap must be silently skipped on Windows, not crash."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"ok", b"")
        mock_proc.returncode = 0

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch.object(ExecTool, "_spawn", return_value=mock_proc) as mock_spawn,
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool(sandbox="bwrap")
            result = await tool.execute(command="dir")

        assert "ok" in result
        spawned_cmd = mock_spawn.call_args[0][0]
        assert "bwrap" not in spawned_cmd

    @pytest.mark.asyncio
    async def test_bwrap_applied_on_unix(self, tmp_path, monkeypatch):
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"sandboxed", b"")
        mock_proc.returncode = 0
        media = tmp_path / "media"
        media.mkdir()
        monkeypatch.setattr("hahobot.agent.tools.sandbox.get_media_dir", lambda: media)
        monkeypatch.setenv("HOME", "/fixture/home")
        monkeypatch.setenv("PATH", "/fixture/bin")
        monkeypatch.setenv("EXAMPLE_ALLOWED", "sample value")
        monkeypatch.setenv("EXAMPLE_UNLISTED", "other value")
        guest = {}

        async def capture(*args, **kwargs):
            assert args[0] == "bwrap"
            assert kwargs["env"] == {"PATH": "/usr/local/bin:/usr/bin:/bin"}
            assert kwargs["cwd"] == str(tmp_path)
            assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
            assert kwargs["start_new_session"] is True
            assert args.index("--clearenv") < args.index("--args")
            assert "sample value" not in args
            assert "/fixture/bin" not in args
            assert args[args.index("--") + 1 :] == (
                "sh",
                "-c",
                'export PATH="$PATH:$HAHOBOT_PATH_APPEND"; ls',
            )
            fd = int(args[args.index("--args") + 1])
            assert kwargs["pass_fds"] == (fd,)
            with os.fdopen(os.dup(fd), "rb") as options:
                fields = options.read().decode().split("\x00")[:-1]
            for start in range(0, len(fields), 3):
                flag, key, value = fields[start : start + 3]
                assert flag == "--setenv"
                guest[key] = value
            return mock_proc

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", False),
            patch("asyncio.create_subprocess_exec", side_effect=capture),
        ):
            tool = ExecTool(
                sandbox="bwrap",
                working_dir=str(tmp_path),
                allowed_env_keys=["EXAMPLE_ALLOWED"],
                path_append="/workspace/bin with spaces",
            )
            assert "sandboxed" in await tool.execute(command="ls")

        assert set(guest) == {
            "PATH",
            "HOME",
            "LANG",
            "TERM",
            "EXAMPLE_ALLOWED",
            "HAHOBOT_PATH_APPEND",
        }
        assert guest["HOME"] == "/tmp"
        assert guest["PATH"] == "/usr/local/bin:/usr/bin:/bin"
        assert guest["EXAMPLE_ALLOWED"] == "sample value"
        assert guest["HAHOBOT_PATH_APPEND"] == "/workspace/bin with spaces"


# ---------------------------------------------------------------------------
# end-to-end (mocked subprocess, full execute path)
# ---------------------------------------------------------------------------


class TestExecuteEndToEnd:
    @pytest.mark.asyncio
    async def test_windows_full_path(self):
        """Full execute() flow on Windows: env, spawn, output formatting."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"hello world\r\n", b"")
        mock_proc.returncode = 0

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", True),
            patch.object(ExecTool, "_spawn", return_value=mock_proc),
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool()
            result = await tool.execute(command="echo hello world")

        assert "hello world" in result
        assert "Exit code: 0" in result

    @pytest.mark.asyncio
    async def test_unix_full_path(self):
        """Full execute() flow on Unix: env, spawn, output formatting."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"hello world\n", b"")
        mock_proc.returncode = 0

        with (
            patch("hahobot.agent.tools.shell._IS_WINDOWS", False),
            patch.object(ExecTool, "_spawn", return_value=mock_proc),
            patch.object(ExecTool, "_guard_command", return_value=None),
        ):
            tool = ExecTool()
            result = await tool.execute(command="echo hello world")

        assert "hello world" in result
        assert "Exit code: 0" in result
