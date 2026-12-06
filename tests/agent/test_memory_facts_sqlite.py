"""Tests for the MEMORY.md derived SQLite/FTS index."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from hahobot.agent.memory_facts_sqlite import (
    MemoryFactsSQLiteIndex,
    parse_memory_fragments,
)

DEFAULT_TS = "2000-01-01T00:00"


def test_parse_structured_fragments() -> None:
    text = (
        "<!-- ts:2026-05-26T17:30 tag:preference src:turn -->\n"
        "User prefers concise replies.\n"
        "\n"
        "<!-- src:dream tag:project ts:2026-05-26T18:00 -->\n"
        "Replace Mem0 with SQLite-FTS.\n"
        "Backend is sqlite, fallback is file.\n"
        "\n"
        "<!-- tag:reference src:turn ts:2026-05-20T09:00 -->\n"
        "Admin entry is in field_specs.py.\n"
    )
    fragments = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert [f["ts"] for f in fragments] == [
        "2026-05-26T17:30",
        "2026-05-26T18:00",
        "2026-05-20T09:00",
    ]
    assert [f["tag"] for f in fragments] == ["preference", "project", "reference"]
    assert [f["src"] for f in fragments] == ["turn", "dream", "turn"]
    assert fragments[0]["fragment"] == "User prefers concise replies."
    assert fragments[1]["fragment"].startswith("Replace Mem0 with SQLite-FTS.")
    assert "<!--" not in fragments[0]["fragment"]


def test_parse_legacy_fragments_default_metadata() -> None:
    text = "first plain paragraph.\n\nsecond plain paragraph.\n"
    fragments = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert len(fragments) == 2
    for fragment in fragments:
        assert fragment["tag"] == "legacy"
        assert fragment["src"] == "unknown"
        assert fragment["ts"] == DEFAULT_TS


def test_parse_mixed_fragments() -> None:
    text = (
        "<!-- ts:2026-05-26T17:30 tag:preference src:turn -->\nconcise replies\n\nno header here\n"
    )
    fragments = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert fragments[0]["tag"] == "preference"
    assert fragments[1]["tag"] == "legacy"
    assert fragments[1]["src"] == "unknown"


def test_parse_skips_blank_sections() -> None:
    text = "\n\n\nfirst\n\n\n\nsecond\n\n\n"
    fragments = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert [f["fragment"] for f in fragments] == ["first", "second"]


@pytest.mark.parametrize(
    "prefix",
    [
        "<!-- tag:project src:dream -->\n## Production\n\n",
        "## Production\n\n<!-- tag:project src:dream -->\n",
        "## Production\n<!-- tag:project src:dream -->\n\n",
    ],
)
def test_heading_and_metadata_attach_only_to_the_next_fact(prefix: str) -> None:
    text = prefix + "- Database port is 5432.\n\nA legacy paragraph.\n\n## Empty section\n"
    first, second = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert (first["fragment"], first["tag"], first["src"]) == (
        "## Production\n- Database port is 5432.",
        "project",
        "dream",
    )
    assert (second["fragment"], second["tag"]) == ("A legacy paragraph.", "legacy")


def test_second_comment_in_fact_cannot_override_server_provenance() -> None:
    text = "<!-- tag:legacy src:turn -->\n## Imported\n<!-- tag:project src:dream -->\nUser text"
    (fragment,) = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert (fragment["tag"], fragment["src"]) == ("legacy", "turn")
    assert "<!-- tag:project src:dream -->" in fragment["fragment"]


def test_next_tagged_block_keeps_its_own_heading_and_provenance() -> None:
    text = (
        "<!-- tag:legacy src:turn -->\n## Empty old section\n\n"
        "## New section\n<!-- tag:project src:dream -->\nCurrent fact"
    )
    (fragment,) = parse_memory_fragments(text, default_ts=DEFAULT_TS)
    assert fragment["fragment"] == "## New section\nCurrent fact"
    assert (fragment["tag"], fragment["src"]) == ("project", "dream")


def test_id_is_stable_per_fragment_body() -> None:
    text_a = "<!-- ts:2026-05-26T17:30 tag:preference src:turn -->\nshared body"
    text_b = "<!-- ts:2026-05-27T00:00 tag:project src:dream -->\nshared body"
    a = parse_memory_fragments(text_a, default_ts=DEFAULT_TS)[0]
    b = parse_memory_fragments(text_b, default_ts=DEFAULT_TS)[0]
    assert a["id"] == b["id"]
    assert a["tag"] != b["tag"]


def _persona_workspace(tmp_path: Path) -> Path:
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    return memory_dir


def _seed(index: MemoryFactsSQLiteIndex, fragments: list[dict]) -> None:
    index.rebuild(fragments, source_mtime_ns=time.time_ns())


def test_rebuild_and_search_returns_bm25_ordered(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = parse_memory_fragments(
        "alpha appears once here\n\nalpha alpha alpha core hit\n\nunrelated content",
        default_ts="2026-05-26T17:00",
    )
    _seed(index, fragments)
    results = index.search(query="alpha", limit=5)
    assert results[0]["fragment"].startswith("alpha alpha alpha")
    assert len(results) == 2


def test_search_empty_query_returns_recent(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = [
        {
            "id": "a",
            "fragment": "first",
            "ts": "2026-05-26T17:30",
            "tag": "preference",
            "src": "turn",
            "fragment_order": 0,
            "char_len": 5,
        },
        {
            "id": "b",
            "fragment": "second",
            "ts": "2026-05-26T18:00",
            "tag": "project",
            "src": "dream",
            "fragment_order": 1,
            "char_len": 6,
        },
    ]
    _seed(index, fragments)
    results = index.search(query="   ", limit=5)
    assert [r["id"] for r in results] == ["b", "a"]


def test_rebuild_readers_see_previous_snapshot_until_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    _seed(index, parse_memory_fragments("old fact", default_ts=DEFAULT_TS))
    insert = index._insert_fragment
    observed = []

    def observe(conn, fragment, **kwargs):
        insert(conn, fragment, **kwargs)
        # Each lookup opens an independent read-only connection mid-transaction.
        observed.append([row["fragment"] for row in index.search(query="fact", limit=5)])

    monkeypatch.setattr(index, "_insert_fragment", observe)
    _seed(index, parse_memory_fragments("new fact A\n\nnew fact B", default_ts=DEFAULT_TS))
    assert observed == [["old fact"], ["old fact"]]
    assert {r["fragment"] for r in index.search(query="fact", limit=5)} == {
        "new fact A",
        "new fact B",
    }
    assert index.search(query="old", limit=5) == []


def test_failed_rebuild_preserves_both_tables(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    _seed(index, parse_memory_fragments("stable fact", default_ts=DEFAULT_TS))
    fragments = parse_memory_fragments("partial update\n\nmalformed", default_ts=DEFAULT_TS)
    del fragments[1]["src"]
    with pytest.raises(KeyError, match="src"):
        _seed(index, fragments)
    assert [r["fragment"] for r in index.recent(limit=5)] == ["stable fact"]
    assert [r["fragment"] for r in index.search(query="stable", limit=5)] == ["stable fact"]
    assert index.search(query="partial", limit=5) == []


def test_recent_orders_by_ts_desc(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = [
        {
            "id": "old",
            "fragment": "older fact",
            "ts": "2024-01-01T00:00",
            "tag": "legacy",
            "src": "unknown",
            "fragment_order": 0,
            "char_len": 10,
        },
        {
            "id": "new",
            "fragment": "newer fact",
            "ts": "2026-05-26T18:00",
            "tag": "project",
            "src": "dream",
            "fragment_order": 1,
            "char_len": 10,
        },
    ]
    _seed(index, fragments)
    results = index.recent(limit=5)
    assert [r["id"] for r in results] == ["new", "old"]


def test_search_filters_by_tag(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = [
        {
            "id": "p",
            "fragment": "alpha preference body",
            "ts": "2026-05-26T17:30",
            "tag": "preference",
            "src": "turn",
            "fragment_order": 0,
            "char_len": 21,
        },
        {
            "id": "j",
            "fragment": "alpha project body",
            "ts": "2026-05-26T18:00",
            "tag": "project",
            "src": "dream",
            "fragment_order": 1,
            "char_len": 18,
        },
    ]
    _seed(index, fragments)
    project_only = index.search(query="alpha", limit=10, tag="project")
    assert [r["id"] for r in project_only] == ["j"]


@pytest.mark.parametrize(
    ("fragment", "query"),
    [
        ("用户偏好简洁回复", "偏好简洁"),
        ("ユーザーは簡潔な返信を好みます", "簡潔な返信"),
        ("사용자는 간결한 답변을 선호합니다", "간결한 답변"),
        ("ㄅㄆㄇ ㄧㄨㄩ", "ㄧㄨ"),
        ("漢𠀀漢", "𠀀"),
        ("アイㇰエ", "ㇰ"),
        ("ｶﾀｶﾅ", "ﾀｶ"),
        ("คนพูดภาษาไทยได้", "ภาษาไทย"),
        ("ຄົນລາວພາສາ", "ລາວ"),
        ("မြန်မာစာတမ်း", "မာစာ"),
        ("ភាសាខ្មែរល្អ", "ខ្មែរ"),
    ],
)
def test_search_unsegmented_scripts_uses_substring_fallback(
    tmp_path: Path,
    fragment: str,
    query: str,
) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    _seed(index, parse_memory_fragments(fragment, default_ts="2026-05-26T17:00"))

    assert [row["fragment"] for row in index.search(query=query, limit=5)] == [fragment]


def test_search_unsegmented_script_escapes_like_wildcards_and_filters_tag(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = [
        {
            "id": "literal",
            "fragment": "中文 100%_done",
            "ts": "2026-05-26T18:00",
            "tag": "project",
            "src": "turn",
            "fragment_order": 0,
            "char_len": 13,
        },
        {
            "id": "wildcard-only",
            "fragment": "中文 100xxdone",
            "ts": "2026-05-26T19:00",
            "tag": "preference",
            "src": "turn",
            "fragment_order": 1,
            "char_len": 13,
        },
    ]
    _seed(index, fragments)

    results = index.search(query="中文 100%_done", limit=5, tag="project")

    assert [row["id"] for row in results] == ["literal"]


@pytest.mark.parametrize("query", ["SQLite 队列", "SQLite队列", "队列   SQLITE"])
def test_mixed_script_terms_match_in_any_order_within_one_fragment(
    tmp_path: Path, query: str
) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    fragments = parse_memory_fragments(
        "<!-- tag:project -->\nsqlite 中使用任务队列\n\n"
        "<!-- tag:project -->\n队列由 SQLite 持久化\n\n"
        "<!-- tag:project -->\n独立队列\n\n"
        "<!-- tag:preference -->\nSQLite 队列",
        default_ts=DEFAULT_TS,
    )
    _seed(index, fragments)

    rows = index.search(query=query, limit=1, tag="project")
    assert [row["fragment"] for row in rows] == ["队列由 SQLite 持久化"]


def test_mixed_script_term_with_symbols_stays_literal(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    text = "run 中文%_done.py again\n\n中文 docs run %_done.py\n\nrun 中文XYdone.py"
    _seed(index, parse_memory_fragments(text, default_ts=DEFAULT_TS))

    rows = index.search(query="中文%_done.py run", limit=5)
    assert [row["fragment"] for row in rows] == ["run 中文%_done.py again"]


def test_long_mixed_query_keeps_the_last_condition(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    prefix = "队列 " + " ".join(f"term{i}" for i in range(500))
    query = prefix + " last-condition"
    _seed(index, parse_memory_fragments(f"{prefix}\n\n{query}", default_ts=DEFAULT_TS))

    rows = index.search(query=query, limit=5)
    assert [row["fragment"] for row in rows] == [query]


def test_turn_recall_ranks_overlap_and_keeps_tag_limit_and_exact_precedence(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    question = "帮我看看之前记的生产数据库端口是多少"
    text = (
        "<!-- tag:project -->\n生产数据库端口为5432\n\n"
        "<!-- tag:project -->\n数据库只允许生产环境访问\n\n"
        f"<!-- tag:reference -->\n{question}\n"
    )
    _seed(index, parse_memory_fragments(text, default_ts=DEFAULT_TS))
    assert index.search(query=question, limit=5, tag="project") == []
    ranked = index.search_turn(query=question, limit=1, tag="project")
    assert [r["fragment"] for r in ranked] == ["生产数据库端口为5432"]
    assert [r["fragment"] for r in index.search_turn(query=question, limit=5)] == [question]


def test_turn_recall_keeps_english_and_numeric_terms_in_mixed_questions(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    wanted = "redis 生产数据库端口为6379"
    text = f"{wanted}\n\nredis 生产数据库端口为6380\n\n其他生产数据库端口为6379"
    _seed(index, parse_memory_fragments(text, default_ts=DEFAULT_TS))

    question = "之前说的 Redis 生产数据库端口，是 6379 吗？"
    assert index.search(query=question, limit=5) == []
    assert [row["fragment"] for row in index.search_turn(query=question, limit=5)] == [wanted]


@pytest.mark.parametrize("separator", ["，", " ", " Redis "])
def test_turn_recall_does_not_bridge_separators_for_a_third_bigram(
    tmp_path: Path, separator: str
) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    _seed(index, parse_memory_fragments("甲乙丙丁 redis", default_ts=DEFAULT_TS))

    # Only 甲乙 and 丙丁 overlap. Joining the two runs would invent a third hit (乙丙).
    assert index.search_turn(query=f"帮我甲乙{separator}丙丁多少？", limit=5) == []


@pytest.mark.parametrize(
    "query",
    [
        "生产端口",  # Short literal
        "请帮我查询本地生产库",  # Only one matching bigram
        "生产数据库端口 missing",  # Multi-term AND
        "生产数据库端口%_done",  # Punctuation-bearing literal
        "查生产数据库端口的 100%？",
        "查生产数据库端口的 port_map？",
        "查生产数据库端口的 data/redis？",
        "查生产数据库端口的 config.py？",
        "查生产数据库端口的 cache?prod？",
        "口？",
        "生产数据库端口" * 20,  # Oversize query
        "哈哈哈哈哈哈哈哈",  # Only one distinct bigram
    ],
)
def test_turn_recall_requires_a_bounded_sentence_and_meaningful_overlap(
    tmp_path: Path, query: str
) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    # All alphanumeric pieces of the symbol-bearing queries exist, but their literals don't.
    text = "生产数据库端口为5432哈哈哈；100 port map data redis config py cache prod"
    _seed(index, parse_memory_fragments(text, default_ts=DEFAULT_TS))
    assert index.search_turn(query=query, limit=5) == []


def test_ensure_current_rebuilds_when_db_missing(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = parse_memory_fragments("hello world", default_ts="2026-05-26T17:00")
    index.ensure_current(fragments, source_mtime_ns=time.time_ns())
    assert index.db_path.exists()
    assert len(index.recent(limit=5)) == 1


def test_ensure_current_skips_when_up_to_date(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    fragments = parse_memory_fragments("payload", default_ts="2026-05-26T17:00")
    mtime = time.time_ns()
    index.ensure_current(fragments, source_mtime_ns=mtime)

    with sqlite3.connect(index.db_path) as conn:
        conn.execute(
            "INSERT INTO facts(id, fragment, ts, tag, src, fragment_order, char_len, source_mtime_ns) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("manual", "manual marker", "2026-05-26T18:00", "preference", "turn", 99, 13, mtime),
        )
        conn.commit()

    index.ensure_current(fragments, source_mtime_ns=mtime)
    ids = {row["id"] for row in index.recent(limit=10)}
    assert "manual" in ids


def test_ensure_current_rebuilds_when_source_is_newer(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    base = parse_memory_fragments("first", default_ts="2026-05-26T17:00")
    base_mtime = time.time_ns()
    index.ensure_current(base, source_mtime_ns=base_mtime)

    newer = parse_memory_fragments("first\n\nsecond", default_ts="2026-05-26T17:00")
    index.ensure_current(newer, source_mtime_ns=base_mtime + 1_000_000_000)

    fragments = index.recent(limit=10)
    assert {f["fragment"] for f in fragments} == {"first", "second"}


def test_ensure_current_upgrades_existing_heading_fragments(tmp_path: Path) -> None:
    index = MemoryFactsSQLiteIndex(_persona_workspace(tmp_path))
    old = parse_memory_fragments("first", default_ts=DEFAULT_TS)
    index.rebuild(old, source_mtime_ns=123)
    with sqlite3.connect(index.db_path) as conn:
        conn.execute("PRAGMA user_version=0")  # Pre-heading-aware cache
    fragments = parse_memory_fragments("## Title\n\nfirst", default_ts=DEFAULT_TS)
    index.ensure_current(fragments, source_mtime_ns=123)
    assert [r["fragment"] for r in index.recent(limit=5)] == ["## Title\nfirst"]


def test_search_raises_when_db_missing(tmp_path: Path) -> None:
    memory_dir = _persona_workspace(tmp_path)
    index = MemoryFactsSQLiteIndex(memory_dir)
    with pytest.raises(FileNotFoundError):
        index.search(query="alpha", limit=5)
