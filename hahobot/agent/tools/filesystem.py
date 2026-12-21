"""File system tools: read, write, edit, list."""

import difflib
import os
import stat
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from hahobot.agent.tools.base import Tool, tool_parameters
from hahobot.agent.tools.context import group_memory_session
from hahobot.agent.tools.schema import (
    BooleanSchema,
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from hahobot.config.paths import get_media_dir
from hahobot.utils.gitstore import PERSONA_MEMORY_FILES
from hahobot.utils.helpers import _write_text_atomic, build_image_content_blocks, local_file_mime
from hahobot.utils.memory_lock import persona_write_lock


def _resolve_path(
    path: str,
    workspace: Path | None = None,
    allowed_dir: Path | None = None,
    extra_allowed_dirs: list[Path] | None = None,
    *,
    for_write: bool = False,
) -> Path:
    """Resolve path against workspace (if relative) and enforce directory restriction."""
    p = Path(path).expanduser()
    if not p.is_absolute() and workspace:
        p = workspace / p
    resolved = p.resolve()
    private_root = _group_private_root(workspace)
    if _is_private_workspace_path(p.absolute(), private_root) or _is_private_workspace_path(
        resolved, private_root
    ):
        raise PermissionError("Private conversation data is unavailable in group chats")
    if allowed_dir:
        media_path = get_media_dir().resolve()
        all_dirs = [allowed_dir]
        if for_write:
            if resolved.is_relative_to(media_path):
                raise PermissionError(f"Media directory is read-only: {path}")
        else:
            all_dirs.extend([media_path, *(extra_allowed_dirs or [])])
        if not any(_is_under(resolved, d) for d in all_dirs):
            raise PermissionError(f"Path {path} is outside allowed directory {allowed_dir}")
    return resolved


def _group_private_root(workspace: Path | None) -> Path | None:
    return (
        workspace.resolve()
        if group_memory_session.get() is not None and workspace is not None
        else None
    )


def _is_private_workspace_path(path: Path, root: Path | None) -> bool:
    """Keep built-in file tools out of the store that backs the audience boundary."""
    if root is None or not path.is_relative_to(root):
        return False
    parts = tuple(part.lower() for part in path.relative_to(root).parts)
    if parts[:1] == ("personas",):
        parts = parts[2:]
    return bool(parts) and parts[0] in {
        ".git",
        "memory",
        "sessions",
        "user.md",
        "profile.md",
        "insights.md",
    }


def _is_under(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory.resolve())
        return True
    except ValueError:
        return False


class _FsTool(Tool):
    """Shared base for filesystem tools — common init and path resolution."""

    def __init__(
        self,
        workspace: Path | None = None,
        allowed_dir: Path | None = None,
        extra_allowed_dirs: list[Path] | None = None,
    ):
        self._workspace = workspace
        self._allowed_dir = allowed_dir
        self._extra_allowed_dirs = extra_allowed_dirs

    def _resolve(self, path: str) -> Path:
        return _resolve_path(path, self._workspace, self._allowed_dir, self._extra_allowed_dirs)

    def _memory_write_lock(self, target: Path) -> AbstractContextManager:
        if self._workspace is not None:
            root = self._workspace.resolve()
            if target.is_relative_to(root):
                parts = target.relative_to(root).parts
                owner = (
                    root / parts[0] / parts[1]
                    if len(parts) >= 3 and parts[0] == "personas"
                    else root
                )
                name = target.relative_to(owner).as_posix()
                if name in PERSONA_MEMORY_FILES or name in {
                    "memory/history.jsonl",
                    "memory/.cursor",
                    "memory/.dream_cursor",
                }:
                    return persona_write_lock(owner)
        return nullcontext()

    def _resolve_write_target(self, path: str) -> Path:
        target = _resolve_path(path, self._workspace, self._allowed_dir, for_write=True)
        try:
            mode = target.stat().st_mode
        except FileNotFoundError:
            return target
        if not stat.S_ISREG(mode):
            raise ValueError(f"Not a regular file: {path}")
        if not os.access(target, os.W_OK):
            raise PermissionError(f"File is not writable: {path}")
        return target


# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("The file path to read"),
        offset=IntegerSchema(
            1,
            description="Line number to start reading from (1-indexed, default 1)",
            minimum=1,
        ),
        limit=IntegerSchema(
            2000,
            description="Maximum number of lines to read (default 2000)",
            minimum=1,
        ),
        required=["path"],
    )
)
class ReadFileTool(_FsTool):
    """Read file contents with optional line-based pagination."""

    _MAX_CHARS = 128_000
    _MAX_FILE_SIZE_BYTES = 100 * 1024 * 1024
    _DEFAULT_LIMIT = 2000

    @property
    def name(self) -> str:
        return "read_file"

    @property
    def description(self) -> str:
        return (
            "Read a file (text, image, or document). "
            "Text output format: LINE_NUM|CONTENT. "
            "Supports DOCX, XLSX, and PPTX document text extraction. "
            "Use offset and limit for large text files. "
            "Reads exceeding ~128K chars are truncated."
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self, path: str | None = None, offset: int = 1, limit: int | None = None, **kwargs: Any
    ) -> Any:
        try:
            if not path:
                return "Error reading file: Unknown path"
            fp = self._resolve(path)
            if not fp.exists():
                return f"Error: File not found: {path}"
            if not fp.is_file():
                return f"Error: Not a file: {path}"

            file_size = fp.stat().st_size
            if file_size > self._MAX_FILE_SIZE_BYTES:
                size_mib = file_size / (1024 * 1024)
                max_mib = self._MAX_FILE_SIZE_BYTES // (1024 * 1024)
                return (
                    f"Error: File too large to read ({size_mib:.1f} MiB). Maximum is {max_mib} MiB."
                )

            raw = fp.read_bytes()
            if not raw:
                return f"(Empty file: {path})"

            mime = local_file_mime(fp, raw)
            if mime and mime.startswith("image/") and mime != "image/svg+xml":
                return build_image_content_blocks(raw, mime, str(fp), f"(Image file: {path})")

            if fp.suffix.lower() in {".docx", ".xlsx", ".pptx"}:
                return self._read_document(fp)

            try:
                text_content = raw.decode("utf-8")
            except UnicodeDecodeError:
                return f"Error: Cannot read binary file {path} (MIME: {mime or 'unknown'}). Only UTF-8 text and images are supported."

            all_lines = text_content.splitlines()
            total = len(all_lines)

            if offset < 1:
                offset = 1
            if offset > total:
                return f"Error: offset {offset} is beyond end of file ({total} lines)"

            start = offset - 1
            end = min(start + (limit or self._DEFAULT_LIMIT), total)
            numbered: list[str] = []
            remaining = self._MAX_CHARS
            truncated = False
            for index in range(start, end):
                prefix = f"{index + 1}| "
                line = all_lines[index]
                cost = len(prefix) + len(line) + (1 if numbered else 0)
                if cost > remaining:
                    if not numbered:
                        numbered.append((prefix + line[:remaining])[:remaining])
                        truncated = True
                    break
                numbered.append(prefix + line)
                remaining -= cost
            end = start + len(numbered)
            result = "\n".join(numbered)
            if truncated:
                result += f"\n\n(Line {offset} truncated. Remaining characters omitted.)"

            if end < total:
                result += f"\n\n(Showing lines {offset}-{end} of {total}. Use offset={end + 1} to continue.)"
            else:
                result += f"\n\n(End of file — {total} lines total)"
            return result
        except PermissionError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error reading file: {e}"

    def _read_document(self, fp: Path) -> str:
        from hahobot.utils.document import extract_text

        result = extract_text(fp)
        if result is None:
            return f"Error: Unsupported file format: {fp.suffix}"
        if result.startswith("[error:"):
            return f"Error reading {fp.suffix.upper()} file: {result}"
        if not result:
            return f"({fp.suffix.upper().lstrip('.')} has no extractable text: {fp})"
        if len(result) > self._MAX_CHARS:
            return result[: self._MAX_CHARS] + "\n\n(Document text truncated at ~128K chars)"
        return result


# ---------------------------------------------------------------------------
# write_file
# ---------------------------------------------------------------------------


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("The file path to write to"),
        content=StringSchema("The content to write"),
        required=["path", "content"],
    )
)
class WriteFileTool(_FsTool):
    """Write content to a file."""

    @property
    def name(self) -> str:
        return "write_file"

    @property
    def description(self) -> str:
        return (
            "Write content to a file. Overwrites if the file already exists; "
            "creates parent directories as needed. "
            "For partial edits, prefer edit_file instead."
        )

    async def execute(
        self, path: str | None = None, content: str | None = None, **kwargs: Any
    ) -> str:
        try:
            if not path:
                raise ValueError("Unknown path")
            if content is None:
                raise ValueError("Unknown content")
            fp = self._resolve_write_target(path)
            fp.parent.mkdir(parents=True, exist_ok=True)
            with self._memory_write_lock(fp):
                _write_text_atomic(fp, content, newline="")
            return f"Successfully wrote {len(content)} characters to {fp}"
        except PermissionError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error writing file: {e}"


# ---------------------------------------------------------------------------
# edit_file
# ---------------------------------------------------------------------------


def _find_match(content: str, old_text: str) -> tuple[str | None, int]:
    """Locate old_text in content: exact first, then line-trimmed sliding window.

    Both inputs should use LF line endings (caller normalises CRLF).
    Returns (matched_fragment, count) or (None, 0).
    """
    if old_text in content:
        return old_text, content.count(old_text)

    old_lines = old_text.splitlines()
    if not old_lines:
        return None, 0
    stripped_old = [line.strip() for line in old_lines]
    content_lines = content.splitlines()

    candidates = []
    for i in range(len(content_lines) - len(stripped_old) + 1):
        window = content_lines[i : i + len(stripped_old)]
        if [line.strip() for line in window] == stripped_old:
            candidates.append("\n".join(window))

    if candidates:
        return candidates[0], len(candidates)
    return None, 0


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("The file path to edit"),
        old_text=StringSchema("The text to find and replace"),
        new_text=StringSchema("The text to replace with"),
        replace_all=BooleanSchema(description="Replace all occurrences (default false)"),
        required=["path", "old_text", "new_text"],
    )
)
class EditFileTool(_FsTool):
    """Edit a file by replacing text with fallback matching."""

    @property
    def name(self) -> str:
        return "edit_file"

    @property
    def description(self) -> str:
        return (
            "Edit a file by replacing old_text with new_text; the two values must differ. "
            "Tolerates minor whitespace/indentation differences. "
            "If old_text matches multiple times, you must provide more context "
            "or set replace_all=true. Shows a diff of the closest match on failure."
        )

    async def execute(
        self,
        path: str | None = None,
        old_text: str | None = None,
        new_text: str | None = None,
        replace_all: bool = False,
        **kwargs: Any,
    ) -> str:
        try:
            if not path:
                raise ValueError("Unknown path")
            if old_text is None:
                raise ValueError("Unknown old_text")
            if new_text is None:
                raise ValueError("Unknown new_text")

            fp = self._resolve_write_target(path)
            if not fp.exists():
                return f"Error: File not found: {path}"
            if old_text == new_text:
                return "Error: new_text must be different from old_text."

            with self._memory_write_lock(fp):
                raw = fp.read_bytes()
                uses_crlf = b"\r\n" in raw
                content = raw.decode("utf-8").replace("\r\n", "\n")
                match, count = _find_match(content, old_text.replace("\r\n", "\n"))

                if match is None:
                    return self._not_found_msg(old_text, content, path)
                # Use the actual literal occurrence count for the uniqueness guard
                # since fuzzy matching may report a different window count.
                literal_count = content.count(match)
                if literal_count > 1 and not replace_all:
                    return (
                        f"Warning: old_text appears {literal_count} times. "
                        "Provide more context to make it unique, or set replace_all=true."
                    )

                norm_new = new_text.replace("\r\n", "\n")
                if replace_all:
                    # When using fuzzy match, content.replace(match, ...) may hit
                    # more literal occurrences than the fuzzy window count.  Use the
                    # actual literal count for the duplicate guard above, and replace
                    # all literal occurrences consistently.
                    new_content = content.replace(match, norm_new)
                else:
                    new_content = content.replace(match, norm_new, 1)
                if uses_crlf:
                    new_content = new_content.replace("\n", "\r\n")

                _write_text_atomic(fp, new_content, newline="")
            return f"Successfully edited {fp}"
        except PermissionError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error editing file: {e}"

    @staticmethod
    def _not_found_msg(old_text: str, content: str, path: str) -> str:
        lines = content.splitlines(keepends=True)
        old_lines = old_text.splitlines(keepends=True)
        window = len(old_lines)

        best_ratio, best_start = 0.0, 0
        for i in range(max(1, len(lines) - window + 1)):
            ratio = difflib.SequenceMatcher(None, old_lines, lines[i : i + window]).ratio()
            if ratio > best_ratio:
                best_ratio, best_start = ratio, i

        if best_ratio > 0.5:
            diff = "\n".join(
                difflib.unified_diff(
                    old_lines,
                    lines[best_start : best_start + window],
                    fromfile="old_text (provided)",
                    tofile=f"{path} (actual, line {best_start + 1})",
                    lineterm="",
                )
            )
            return f"Error: old_text not found in {path}.\nBest match ({best_ratio:.0%} similar) at line {best_start + 1}:\n{diff}"
        return (
            f"Error: old_text not found in {path}. No similar text found. Verify the file content."
        )


# ---------------------------------------------------------------------------
# list_dir
# ---------------------------------------------------------------------------


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("The directory path to list"),
        recursive=BooleanSchema(description="Recursively list all files (default false)"),
        max_entries=IntegerSchema(
            200,
            description="Maximum entries to return (default 200)",
            minimum=1,
        ),
        required=["path"],
    )
)
class ListDirTool(_FsTool):
    """List directory contents with optional recursion."""

    _DEFAULT_MAX = 200
    _IGNORE_DIRS = {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".coverage",
        "htmlcov",
    }

    @property
    def name(self) -> str:
        return "list_dir"

    @property
    def description(self) -> str:
        return (
            "List the contents of a directory. "
            "Set recursive=true to explore nested structure. "
            "Common noise directories (.git, node_modules, __pycache__, etc.) are auto-ignored."
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        path: str | None = None,
        recursive: bool = False,
        max_entries: int | None = None,
        **kwargs: Any,
    ) -> str:
        try:
            if path is None:
                raise ValueError("Unknown path")
            dp = self._resolve(path)
            if not dp.exists():
                return f"Error: Directory not found: {path}"
            if not dp.is_dir():
                return f"Error: Not a directory: {path}"

            cap = max_entries or self._DEFAULT_MAX
            items: list[str] = []
            total = 0
            private_root = _group_private_root(self._workspace)

            if recursive:
                for item in sorted(dp.rglob("*")):
                    rel = item.relative_to(dp)
                    if any(p in self._IGNORE_DIRS for p in rel.parts) or _is_private_workspace_path(
                        item, private_root
                    ):
                        continue
                    total += 1
                    if len(items) < cap:
                        items.append(f"{rel}/" if item.is_dir() else str(rel))
            else:
                for item in sorted(dp.iterdir()):
                    if item.name in self._IGNORE_DIRS or _is_private_workspace_path(
                        item, private_root
                    ):
                        continue
                    total += 1
                    if len(items) < cap:
                        pfx = "📁 " if item.is_dir() else "📄 "
                        items.append(f"{pfx}{item.name}")

            if not items and total == 0:
                return f"Directory {path} is empty"

            result = "\n".join(items)
            if total > cap:
                result += f"\n\n(truncated, showing first {cap} of {total} entries)"
            return result
        except PermissionError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error listing directory: {e}"
