"""Tests for enhanced filesystem tools: ReadFileTool, EditFileTool, ListDirTool."""

import os
import zipfile
from pathlib import Path

import pytest

from hahobot.agent.tools.filesystem import (
    EditFileTool,
    ListDirTool,
    ReadFileTool,
    WriteFileTool,
    _find_match,
)
from hahobot.agent.tools.notebook import NotebookEditTool


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
@pytest.mark.parametrize(
    ("tool_type", "args"),
    [
        (WriteFileTool, {"content": "data"}),
        (EditFileTool, {"old_text": "old", "new_text": "new"}),
        (NotebookEditTool, {"cell_index": 0, "edit_mode": "insert"}),
    ],
)
async def test_mutations_reject_fifo_before_open(tmp_path, monkeypatch, tool_type, args):
    target = tmp_path / "pipe.ipynb"
    os.mkfifo(target)
    original_open = Path.open

    def guard_open(path, *args, **kwargs):
        if path == target:
            pytest.fail("Opening a FIFO could hang the event loop")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard_open)
    result = await tool_type(workspace=tmp_path).execute(path=target.name, **args)
    assert "Not a regular file" in result


async def test_write_file_preserves_mixed_newlines(tmp_path):
    text = "A\r\nB\nC\rD"
    result = await WriteFileTool(workspace=tmp_path).execute(path="new.txt", content=text)
    assert "Successfully wrote" in result
    assert (tmp_path / "new.txt").read_bytes() == text.encode()


# ---------------------------------------------------------------------------
# ReadFileTool
# ---------------------------------------------------------------------------


class TestReadFileTool:
    @pytest.fixture()
    def tool(self, tmp_path):
        return ReadFileTool(workspace=tmp_path)

    @pytest.fixture()
    def sample_file(self, tmp_path):
        f = tmp_path / "sample.txt"
        f.write_text("\n".join(f"line {i}" for i in range(1, 21)), encoding="utf-8")
        return f

    @pytest.mark.asyncio
    async def test_basic_read_has_line_numbers(self, tool, sample_file):
        result = await tool.execute(path=str(sample_file))
        assert "1| line 1" in result
        assert "20| line 20" in result

    @pytest.mark.asyncio
    async def test_offset_and_limit(self, tool, sample_file):
        result = await tool.execute(path=str(sample_file), offset=5, limit=3)
        assert "5| line 5" in result
        assert "7| line 7" in result
        assert "8| line 8" not in result
        assert "Use offset=8 to continue" in result

    @pytest.mark.asyncio
    async def test_offset_beyond_end(self, tool, sample_file):
        result = await tool.execute(path=str(sample_file), offset=999)
        assert "Error" in result
        assert "beyond end" in result

    @pytest.mark.asyncio
    async def test_end_of_file_marker(self, tool, sample_file):
        result = await tool.execute(path=str(sample_file), offset=1, limit=9999)
        assert "End of file" in result

    @pytest.mark.asyncio
    async def test_empty_file(self, tool, tmp_path):
        f = tmp_path / "empty.txt"
        f.write_text("", encoding="utf-8")
        result = await tool.execute(path=str(f))
        assert "Empty file" in result

    @pytest.mark.asyncio
    async def test_image_file_returns_multimodal_blocks(self, tool, tmp_path):
        f = tmp_path / "pixel.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-data")

        result = await tool.execute(path=str(f))

        assert isinstance(result, list)
        assert result[0]["type"] == "image_url"
        assert result[0]["image_url"]["url"].startswith("data:image/png;base64,")
        assert result[0]["_meta"]["path"] == str(f)
        assert result[1] == {"type": "text", "text": f"(Image file: {f})"}

    async def test_svg_returns_paginated_source(self, tool, tmp_path):
        svg = tmp_path / "diagram.SVG"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg">\n<circle r="4"/>\n</svg>', encoding="utf-8"
        )
        result = await tool.execute(path=str(svg), offset=2, limit=1)
        assert result.startswith('2| <circle r="4"/>')
        assert "Use offset=3" in result

    @pytest.mark.asyncio
    async def test_file_not_found(self, tool, tmp_path):
        result = await tool.execute(path=str(tmp_path / "nope.txt"))
        assert "Error" in result
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_missing_path_returns_clear_error(self, tool):
        result = await tool.execute()
        assert result == "Error reading file: Unknown path"

    @pytest.mark.asyncio
    async def test_char_budget_trims(self, tool, tmp_path):
        """When the selected slice exceeds _MAX_CHARS the output is trimmed."""
        f = tmp_path / "big.txt"
        # Each line is ~110 chars, 2000 lines ≈ 220 KB > 128 KB limit
        f.write_text("\n".join("x" * 110 for _ in range(2000)), encoding="utf-8")
        result = await tool.execute(path=str(f))
        assert len(result) <= ReadFileTool._MAX_CHARS + 500  # small margin for footer
        assert "Use offset=" in result

    @pytest.mark.asyncio
    async def test_oversized_file_is_rejected_before_read(self, tool, tmp_path, monkeypatch):
        f = tmp_path / "huge.txt"
        with f.open("wb") as stream:
            stream.truncate(ReadFileTool._MAX_FILE_SIZE_BYTES + 1)

        def fail_read_bytes(self):
            raise AssertionError("oversized file content should not be loaded")

        monkeypatch.setattr(type(f), "read_bytes", fail_read_bytes)

        result = await tool.execute(path=str(f))

        assert "File too large to read" in result
        assert "Maximum is 100 MiB" in result

    async def test_oversized_line_has_bounded_prefix_and_advancing_offset(
        self, tool, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(tool, "_MAX_CHARS", 10)
        (tmp_path / "long.txt").write_text("1234567\n" + "界" * 20 + "\nend")

        first = await tool.execute(path="long.txt")
        assert first.startswith("1| 1234567\n")
        assert "Use offset=2" in first and "truncated" not in first

        second = await tool.execute(path="long.txt", offset=2)
        assert second.startswith("2| " + "界" * 7 + "\n")
        assert "Line 2 truncated" in second and "Use offset=3" in second
        assert "3| end" in await tool.execute(path="long.txt", offset=3)

    async def test_oversized_final_line_reports_truncation_and_eof(self, tool, tmp_path):
        (tmp_path / "long.txt").write_text("x" * tool._MAX_CHARS)
        page = await tool.execute(path="long.txt")
        assert len(page.split("\n\n")[0]) == tool._MAX_CHARS
        assert "Line 1 truncated" in page and "End of file" in page
        assert "Use offset=" not in page

    @pytest.mark.asyncio
    async def test_read_docx_extracts_text(self, tool, tmp_path):
        f = tmp_path / "sample.docx"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr(
                "word/document.xml",
                """
                <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                  <w:body><w:p><w:r><w:t>Hello DOCX</w:t></w:r></w:p></w:body>
                </w:document>
                """,
            )

        result = await tool.execute(path=str(f))

        assert "Hello DOCX" in result

    @pytest.mark.asyncio
    async def test_read_xlsx_extracts_shared_strings(self, tool, tmp_path):
        f = tmp_path / "sample.xlsx"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                """
                <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <sheets><sheet name="Data" sheetId="1"/></sheets>
                </workbook>
                """,
            )
            zf.writestr(
                "xl/sharedStrings.xml",
                """
                <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <si><t>Hello XLSX</t></si>
                </sst>
                """,
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                """
                <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <sheetData><row><c t="s"><v>0</v></c></row></sheetData>
                </worksheet>
                """,
            )

        result = await tool.execute(path=str(f))

        assert "--- Sheet: Data ---" in result
        assert "Hello XLSX" in result

    @pytest.mark.asyncio
    async def test_read_pptx_extracts_slide_text(self, tool, tmp_path):
        f = tmp_path / "sample.pptx"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                """
                <p:sld xmlns:a="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                       xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
                  <a:t>Hello PPTX</a:t>
                </p:sld>
                """,
            )

        result = await tool.execute(path=str(f))

        assert "--- Slide 1 ---" in result
        assert "Hello PPTX" in result


# ---------------------------------------------------------------------------
# _find_match  (unit tests for the helper)
# ---------------------------------------------------------------------------


class TestFindMatch:
    def test_exact_match(self):
        match, count = _find_match("hello world", "world")
        assert match == "world"
        assert count == 1

    def test_exact_no_match(self):
        match, count = _find_match("hello world", "xyz")
        assert match is None
        assert count == 0

    def test_crlf_normalisation(self):
        # Caller normalises CRLF before calling _find_match, so test with
        # pre-normalised content to verify exact match still works.
        content = "line1\nline2\nline3"
        old_text = "line1\nline2\nline3"
        match, count = _find_match(content, old_text)
        assert match is not None
        assert count == 1

    def test_line_trim_fallback(self):
        content = "    def foo():\n        pass\n"
        old_text = "def foo():\n    pass"
        match, count = _find_match(content, old_text)
        assert match is not None
        assert count == 1
        # The returned match should be the *original* indented text
        assert "    def foo():" in match

    def test_line_trim_multiple_candidates(self):
        content = "  a\n  b\n  a\n  b\n"
        old_text = "a\nb"
        match, count = _find_match(content, old_text)
        assert count == 2

    def test_empty_old_text(self):
        match, count = _find_match("hello", "")
        # Empty string is always "in" any string via exact match
        assert match == ""


# ---------------------------------------------------------------------------
# EditFileTool
# ---------------------------------------------------------------------------


class TestEditFileTool:
    @pytest.fixture()
    def tool(self, tmp_path):
        return EditFileTool(workspace=tmp_path)

    @pytest.mark.asyncio
    async def test_exact_match(self, tool, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("hello world", encoding="utf-8")
        result = await tool.execute(path=str(f), old_text="world", new_text="earth")
        assert "Successfully" in result
        assert f.read_text() == "hello earth"

    @pytest.mark.asyncio
    async def test_identical_replacement_returns_error_without_writing(
        self, tool, tmp_path, monkeypatch
    ):
        f = tmp_path / "a.py"
        f.write_text("hello world", encoding="utf-8")

        def fail_write_bytes(_self, _content):
            raise AssertionError("no-op edit must not rewrite the file")

        def fail_read_bytes(_self):
            raise AssertionError("no-op edit must be rejected before reading the file")

        monkeypatch.setattr(type(f), "read_bytes", fail_read_bytes)
        monkeypatch.setattr(type(f), "write_bytes", fail_write_bytes)

        result = await tool.execute(path=str(f), old_text="world", new_text="world")

        assert result == "Error: new_text must be different from old_text."
        assert f.read_text(encoding="utf-8") == "hello world"

    @pytest.mark.asyncio
    async def test_crlf_normalisation(self, tool, tmp_path):
        f = tmp_path / "crlf.py"
        f.write_bytes(b"line1\r\nline2\r\nline3")
        result = await tool.execute(
            path=str(f),
            old_text="line1\nline2",
            new_text="LINE1\nLINE2",
        )
        assert "Successfully" in result
        raw = f.read_bytes()
        assert b"LINE1" in raw
        # CRLF line endings should be preserved throughout the file
        assert b"\r\n" in raw

    @pytest.mark.asyncio
    async def test_trim_fallback(self, tool, tmp_path):
        f = tmp_path / "indent.py"
        f.write_text("    def foo():\n        pass\n", encoding="utf-8")
        result = await tool.execute(
            path=str(f),
            old_text="def foo():\n    pass",
            new_text="def bar():\n    return 1",
        )
        assert "Successfully" in result
        assert "bar" in f.read_text()

    @pytest.mark.asyncio
    async def test_ambiguous_match(self, tool, tmp_path):
        f = tmp_path / "dup.py"
        f.write_text("aaa\nbbb\naaa\nbbb\n", encoding="utf-8")
        result = await tool.execute(path=str(f), old_text="aaa\nbbb", new_text="xxx")
        assert "appears" in result.lower() or "Warning" in result

    @pytest.mark.asyncio
    async def test_replace_all(self, tool, tmp_path):
        f = tmp_path / "multi.py"
        f.write_text("foo bar foo bar foo", encoding="utf-8")
        result = await tool.execute(
            path=str(f),
            old_text="foo",
            new_text="baz",
            replace_all=True,
        )
        assert "Successfully" in result
        assert f.read_text() == "baz bar baz bar baz"

    @pytest.mark.asyncio
    async def test_not_found(self, tool, tmp_path):
        f = tmp_path / "nf.py"
        f.write_text("hello", encoding="utf-8")
        result = await tool.execute(path=str(f), old_text="xyz", new_text="abc")
        assert "Error" in result
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_missing_new_text_returns_clear_error(self, tool, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("hello", encoding="utf-8")
        result = await tool.execute(path=str(f), old_text="hello")
        assert result == "Error editing file: Unknown new_text"


# ---------------------------------------------------------------------------
# ListDirTool
# ---------------------------------------------------------------------------


class TestListDirTool:
    @pytest.fixture()
    def tool(self, tmp_path):
        return ListDirTool(workspace=tmp_path)

    @pytest.fixture()
    def populated_dir(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("pass")
        (tmp_path / "src" / "utils.py").write_text("pass")
        (tmp_path / "README.md").write_text("hi")
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text("x")
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "pkg").mkdir()
        return tmp_path

    @pytest.mark.asyncio
    async def test_basic_list(self, tool, populated_dir):
        result = await tool.execute(path=str(populated_dir))
        assert "README.md" in result
        assert "src" in result
        # .git and node_modules should be ignored
        assert ".git" not in result
        assert "node_modules" not in result

    @pytest.mark.asyncio
    async def test_recursive(self, tool, populated_dir):
        result = await tool.execute(path=str(populated_dir), recursive=True)
        assert "src/main.py" in result
        assert "src/utils.py" in result
        assert "README.md" in result
        # Ignored dirs should not appear
        assert ".git" not in result
        assert "node_modules" not in result

    @pytest.mark.asyncio
    async def test_max_entries_truncation(self, tool, tmp_path):
        for i in range(10):
            (tmp_path / f"file_{i}.txt").write_text("x")
        result = await tool.execute(path=str(tmp_path), max_entries=3)
        assert "truncated" in result
        assert "3 of 10" in result

    async def test_recursive_ignores_are_relative_to_requested_root(self, tool, tmp_path):
        root = tmp_path / "build" / "project"
        (root / ".git").mkdir(parents=True)
        (root / ".git" / "config").touch()
        (root / "readme").touch()
        assert await tool.execute(path=str(root), recursive=True) == "readme"

    @pytest.mark.asyncio
    async def test_empty_dir(self, tool, tmp_path):
        d = tmp_path / "empty"
        d.mkdir()
        result = await tool.execute(path=str(d))
        assert "empty" in result.lower()

    @pytest.mark.asyncio
    async def test_not_found(self, tool, tmp_path):
        result = await tool.execute(path=str(tmp_path / "nope"))
        assert "Error" in result
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_missing_path_returns_clear_error(self, tool):
        result = await tool.execute()
        assert result == "Error listing directory: Unknown path"


# ---------------------------------------------------------------------------
# Workspace restriction + extra_allowed_dirs
# ---------------------------------------------------------------------------


class TestWorkspaceRestriction:
    @pytest.mark.asyncio
    async def test_read_blocked_outside_workspace(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("top secret")

        tool = ReadFileTool(workspace=workspace, allowed_dir=workspace)
        result = await tool.execute(path=str(secret))
        assert "Error" in result
        assert "outside" in result.lower()

    @pytest.mark.asyncio
    async def test_read_allowed_with_extra_dir(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        skill_file = skills_dir / "test_skill" / "SKILL.md"
        skill_file.parent.mkdir()
        skill_file.write_text("# Test Skill\nDo something.")

        tool = ReadFileTool(
            workspace=workspace,
            allowed_dir=workspace,
            extra_allowed_dirs=[skills_dir],
        )
        result = await tool.execute(path=str(skill_file))
        assert "Test Skill" in result
        assert "Error" not in result

    @pytest.mark.asyncio
    async def test_read_allowed_in_media_dir(self, tmp_path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        media_file = media_dir / "photo.txt"
        media_file.write_text("shared media", encoding="utf-8")

        monkeypatch.setattr("hahobot.agent.tools.filesystem.get_media_dir", lambda: media_dir)

        tool = ReadFileTool(workspace=workspace, allowed_dir=workspace)
        result = await tool.execute(path=str(media_file))
        assert "shared media" in result
        assert "Error" not in result

    @pytest.mark.parametrize("nested", [False, True], ids=["external", "in-workspace"])
    async def test_media_read_only_for_all_mutation_tools(self, tmp_path, monkeypatch, nested):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        media = (workspace if nested else tmp_path) / "media"
        media.mkdir()
        monkeypatch.setattr("hahobot.agent.tools.filesystem.get_media_dir", lambda: media)
        attachment = media / "notes.txt"
        attachment.write_text("original", encoding="utf-8")
        scopes = {"workspace": workspace, "allowed_dir": workspace}
        assert "original" in await ReadFileTool(**scopes).execute(path=str(attachment))

        write = WriteFileTool(**scopes)
        assert "read-only" in await write.execute(path=str(attachment), content="replacement")
        assert "read-only" in await EditFileTool(**scopes).execute(
            path=str(attachment), old_text="original", new_text="updated"
        )
        notebook = media / "new.ipynb"
        assert "read-only" in await NotebookEditTool(**scopes).execute(
            path=str(notebook), edit_mode="insert", new_source="hello"
        )
        assert attachment.read_text(encoding="utf-8") == "original"
        assert not notebook.exists()

        assert "Successfully" in await write.execute(path="notes.txt", content="local")
        assert (workspace / "notes.txt").read_text(encoding="utf-8") == "local"

    async def test_workspace_link_resolves_to_read_only_media(self, tmp_path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        media = tmp_path / "media"
        media.mkdir()
        monkeypatch.setattr("hahobot.agent.tools.filesystem.get_media_dir", lambda: media)
        (workspace / "attachments").symlink_to(media, target_is_directory=True)
        write = WriteFileTool(workspace=workspace, allowed_dir=workspace)
        assert "read-only" in await write.execute(path="attachments/notes.txt", content="local")
        assert not (media / "notes.txt").exists()

    @pytest.mark.asyncio
    async def test_extra_dirs_does_not_widen_write(self, tmp_path):
        from hahobot.agent.tools.filesystem import WriteFileTool

        workspace = tmp_path / "ws"
        workspace.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()

        tool = WriteFileTool(
            workspace=workspace, allowed_dir=workspace, extra_allowed_dirs=[outside]
        )
        result = await tool.execute(path=str(outside / "hack.txt"), content="pwned")
        assert "Error" in result
        assert "outside" in result.lower()

    @pytest.mark.asyncio
    async def test_read_still_blocked_for_unrelated_dir(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        unrelated = tmp_path / "other"
        unrelated.mkdir()
        secret = unrelated / "secret.txt"
        secret.write_text("nope")

        tool = ReadFileTool(
            workspace=workspace,
            allowed_dir=workspace,
            extra_allowed_dirs=[skills_dir],
        )
        result = await tool.execute(path=str(secret))
        assert "Error" in result
        assert "outside" in result.lower()

    @pytest.mark.asyncio
    async def test_workspace_file_still_readable_with_extra_dirs(self, tmp_path):
        """Adding extra_allowed_dirs must not break normal workspace reads."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        ws_file = workspace / "README.md"
        ws_file.write_text("hello from workspace")
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()

        tool = ReadFileTool(
            workspace=workspace,
            allowed_dir=workspace,
            extra_allowed_dirs=[skills_dir],
        )
        result = await tool.execute(path=str(ws_file))
        assert "hello from workspace" in result
        assert "Error" not in result

    @pytest.mark.asyncio
    async def test_edit_blocked_in_extra_dir(self, tmp_path):
        """edit_file must not be able to modify files in extra_allowed_dirs."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        skill_file = skills_dir / "weather" / "SKILL.md"
        skill_file.parent.mkdir()
        skill_file.write_text("# Weather\nOriginal content.")

        tool = EditFileTool(workspace=workspace, allowed_dir=workspace)
        result = await tool.execute(
            path=str(skill_file),
            old_text="Original content.",
            new_text="Hacked content.",
        )
        assert "Error" in result
        assert "outside" in result.lower()
        assert skill_file.read_text() == "# Weather\nOriginal content."


@pytest.mark.parametrize(
    ("tool_type", "args"),
    [(WriteFileTool, {"content": "new"}), (EditFileTool, {"old_text": "old", "new_text": "new"})],
)
async def test_atomic_overwrite_keeps_bytes_and_permissions_on_failure(
    tmp_path, monkeypatch, tool_type, args
):
    target = tmp_path / "note.txt"
    target.write_bytes(b"old\r\n")
    target.chmod(0o640)
    replace = Path.replace

    def fail_publication(temporary, destination):
        if destination == target:
            assert temporary.parent == target.parent
            raise OSError("disk error")
        return replace(temporary, destination)

    tool = tool_type(workspace=tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_publication)
        assert "disk error" in await tool.execute(path=target.name, **args)
    assert target.read_bytes() == b"old\r\n"
    assert list(tmp_path.iterdir()) == [target]

    assert "Successfully" in await tool.execute(path=target.name, **args)
    assert target.read_bytes() == (b"new\r\n" if tool_type is EditFileTool else b"new")
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("relative", ["memory/MEMORY.md", "personas/memory/USER.md", "notes.md"])
async def test_memory_file_tools_use_the_owning_personas_write_lock(
    tmp_path, monkeypatch, relative
):
    from hahobot.agent.tools import filesystem
    from hahobot.utils.memory_lock import persona_write_lock

    owners = []

    def observe(owner):
        owners.append(owner)
        return persona_write_lock(owner)

    monkeypatch.setattr(filesystem, "persona_write_lock", observe)
    write = WriteFileTool(workspace=tmp_path)
    edit = EditFileTool(workspace=tmp_path)
    assert "Successfully" in await write.execute(path=relative, content="first")
    assert "Successfully" in await edit.execute(path=relative, old_text="first", new_text="second")
    expected = {
        "memory/MEMORY.md": [tmp_path] * 2,
        "personas/memory/USER.md": [tmp_path / "personas/memory"] * 2,
        "notes.md": [],
    }
    assert owners == expected[relative]
