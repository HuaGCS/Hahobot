"""Derived SQLite/FTS5 index over MEMORY.md fragments.

The persona-local markdown file remains the source of truth. This module builds
a cache that lets a backend do top-K BM25 retrieval over individual fragments
instead of dumping the whole file into the prompt. The cache can always be
rebuilt from the markdown file.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import regex

_HEADER_RE = re.compile(r"^<!--\s*(?P<body>.*?)\s*-->\s*$")
_TOKEN_RE = re.compile(r"(?P<key>ts|tag|src):(?P<value>\S+)")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+|$)")
_LEGACY_TAG = "legacy"
_UNKNOWN_SRC = "unknown"
_UNSEGMENTED_SCRIPTS = (
    r"\p{Han}\p{Hiragana}\p{Katakana}\p{Bopomofo}\p{Hangul}"
    r"\p{Thai}\p{Lao}\p{Myanmar}\p{Khmer}\u3040-\u30ff\uff66-\uff9f"
)
_UNSEGMENTED_SCRIPT_RE = regex.compile(f"[{_UNSEGMENTED_SCRIPTS}]")
# Inside a token, ASCII periods and question marks can belong to filenames or globs.
_CHAT_SEPARATOR_RE = re.compile(r"[\s，。！？、；：,;!]+|[.?:](?=\s|$)")
_SCRIPT_RUN_RE = regex.compile(f"[{_UNSEGMENTED_SCRIPTS}]+|[^{_UNSEGMENTED_SCRIPTS}]+")
_WORD_RE = regex.compile(r"[\p{L}\p{M}\p{N}]+")
_MAX_SUBSTRING_TERMS = 500


def contains_unsegmented_script(query: str) -> bool:
    """Whether SQLite's unicode61 tokenizer needs literal substring matching."""
    return _UNSEGMENTED_SCRIPT_RE.search(query) is not None


def _substring_terms(query: str) -> list[str]:
    terms: dict[str, None] = {}
    for match in re.finditer(r"\S+", query):
        word = match[0]
        # Split SQLite队列, but keep filenames and punctuation-bearing terms literal.
        runs = (
            (part[0] for part in _SCRIPT_RUN_RE.finditer(word))
            if _WORD_RE.fullmatch(word)
            else (word,)
        )
        for term in runs:
            terms[term] = None
            if len(terms) > _MAX_SUBSTRING_TERMS:
                # Keep all input constraints without exceeding SQLite's expression budget.
                return [query.strip()]
    return list(terms)


def _turn_recall_terms(query: str) -> tuple[set[str], set[str]]:
    """Collect within-run pairs and required ASCII terms for a bounded chat query."""
    if not 6 <= len(query) <= 96:
        return set(), set()
    pairs: set[str] = set()
    words: set[str] = set()
    script_chars = 0
    for token in _CHAT_SEPARATOR_RE.split(query):
        if not token:
            continue
        if not _WORD_RE.fullmatch(token):
            return set(), set()  # Keep paths, wildcards and other literals exact.
        for match in _SCRIPT_RUN_RE.finditer(token):
            run = match[0]
            if _UNSEGMENTED_SCRIPT_RE.match(run):
                script_chars += len(run)
                pairs.update(run[i : i + 2] for i in range(len(run) - 1))
            elif run.isascii() and run.isalnum():
                words.add(run.lower())
            else:
                return set(), set()
    return (pairs, words) if script_chars >= 6 else (set(), set())


@contextmanager
def _connect(db_path: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with concurrency-friendly pragmas.

    This is a derived, rebuildable cache that the gateway, CLI, and Dream may
    all touch; WAL + busy_timeout reduce spurious "database is locked" errors
    under that concurrency. Ported as a nocturne_memory idea (``52b47f4d``) onto
    hahobot's file-first surfaces.
    """
    if read_only:
        conn = sqlite3.connect(
            f"{db_path.resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=5.0,
        )
    else:
        conn = sqlite3.connect(db_path, timeout=5.0)

    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if not read_only:
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()
            if journal_mode is None or str(journal_mode[0]).casefold() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            yield conn
    finally:
        conn.close()


def extract_fragment_header(line: str) -> dict[str, str] | None:
    """Parse a metadata header line if present, returning its token dict.

    Returns ``None`` when *line* is not a valid ``<!-- ts:... tag:... src:... -->``
    header (so the caller can treat the whole line as fragment body).
    """
    match = _HEADER_RE.match(line.strip())
    if not match:
        return None
    tokens = {m.group("key"): m.group("value") for m in _TOKEN_RE.finditer(match.group("body"))}
    return tokens or None


def parse_memory_fragments(
    text: str, *, default_ts: str, include_detached_headings: bool = True
) -> list[dict[str, Any]]:
    """Split MEMORY.md *text* by blank-line boundaries, returning fragment dicts.

    Each dict has keys: id, fragment, ts, tag, src, fragment_order, char_len.

    ``id`` is ``sha256(fragment_body)[:16]`` (lowercase hex). Whitespace-only
    sections are skipped. Leading Markdown headings stay with the next body
    across blank lines unless the caller needs the original paragraphs for stable
    export receipts. Headers like
    ``<!-- ts:YYYY-MM-DDTHH:MM tag:WORD src:WORD -->`` on the first line are
    parsed and stripped from the body; remaining body becomes ``fragment``.
    Tokens may appear in any order; missing tokens default to
    ``tag=legacy``/``src=unknown``/``ts=default_ts``.
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    fragments: list[dict[str, Any]] = []
    headings: list[str] = []
    metadata: dict[str, str] = {}
    for block in re.split(r"\n\s*\n", normalized):
        lines = block.strip().splitlines()
        pending_headings = len(headings)
        found_header = False
        for index, line in enumerate(lines):
            if _HEADING_RE.match(line):
                headings.append(line)
            elif not found_header and (header := extract_fragment_header(line)):
                if metadata:
                    # A new tagged block supersedes a previous tagged section with no facts.
                    del headings[:pending_headings]
                metadata = header
                found_header = True
            else:
                body = "\n".join([*headings, "\n".join(lines[index:]).strip()])
                break
        else:
            # A heading or metadata comment alone is not a retrievable fact.
            if not include_detached_headings:
                headings.clear()
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        fragments.append(
            {
                "id": digest,
                "fragment": body,
                "ts": metadata.get("ts", default_ts),
                "tag": metadata.get("tag", _LEGACY_TAG),
                "src": metadata.get("src", _UNKNOWN_SRC),
                "fragment_order": len(fragments),
                "char_len": len(body),
            }
        )
        headings.clear()
        metadata = {}
    return fragments


class MemoryFactsSQLiteIndex:
    """Persona-local derived FTS index over MEMORY.md fragments."""

    DB_FILENAME = "facts.sqlite"
    _INDEX_VERSION = 1  # Heading-aware fragments. Rebuild older derived caches on first use.

    def __init__(self, memory_dir: Path) -> None:
        self.memory_dir = memory_dir
        self.db_path = memory_dir / self.DB_FILENAME

    def rebuild(self, fragments: list[dict[str, Any]], *, source_mtime_ns: int) -> int:
        """Atomically replace the index contents. Returns the fragment count."""
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._create_schema(conn)
            # A contentless FTS5 table supports delete-all in place of DELETE.
            conn.execute("INSERT INTO facts_fts(facts_fts) VALUES ('delete-all')")
            conn.execute("DELETE FROM facts")
            for fragment in fragments:
                self._insert_fragment(conn, fragment, source_mtime_ns=source_mtime_ns)
            conn.execute(f"PRAGMA user_version={self._INDEX_VERSION}")
        return len(fragments)

    def search(
        self,
        *,
        query: str,
        limit: int,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the FTS index. BM25 sort. Empty query falls through to recent."""
        if not self.db_path.exists():
            raise FileNotFoundError(self.db_path)
        if not query.strip():
            return self.recent(limit=limit, tag=tag)

        if contains_unsegmented_script(query):
            return self._substring_search(query=query, limit=limit, tag=tag)

        where: list[str] = ["facts_fts MATCH ?"]
        params: list[Any] = [self._fts_query(query)]
        if tag:
            where.append("f.tag = ?")
            params.append(tag)
        params.append(max(1, min(limit, 50)))

        sql = f"""
            SELECT f.id, f.fragment, f.ts, f.tag, f.src, f.fragment_order, f.char_len
            FROM facts_fts
            JOIN facts f ON facts_fts.rowid = f.rowid
            WHERE {" AND ".join(where)}
            ORDER BY bm25(facts_fts), f.ts DESC
            LIMIT ?
        """
        with _connect(self.db_path, read_only=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def _substring_search(
        self,
        *,
        query: str,
        limit: int,
        tag: str | None,
    ) -> list[dict[str, Any]]:
        """Search scripts that SQLite FTS5 ``unicode61`` cannot segment."""
        terms = _substring_terms(query)
        where = ["instr(lower(fragment), lower(?)) > 0"] * len(terms)
        params: list[Any] = list(terms)
        if tag:
            where.append("tag = ?")
            params.append(tag)
        params.append(max(1, min(limit, 50)))
        sql = f"""
            SELECT id, fragment, ts, tag, src, fragment_order, char_len
            FROM facts
            WHERE {" AND ".join(where)}
            ORDER BY ts DESC, fragment_order DESC
            LIMIT ?
        """
        with _connect(self.db_path, read_only=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def search_turn(
        self, *, query: str, limit: int, tag: str | None = None
    ) -> list[dict[str, Any]]:
        """Prefer exact results; rank unsegmented natural-language misses by bigram overlap."""
        rows = self.search(query=query, limit=limit, tag=tag)
        if rows:
            return rows

        grams, words = _turn_recall_terms(query.strip())
        if len(grams) < 3:
            return []
        score = " + ".join("(instr(fragment, ?) > 0)" for _ in grams)
        where = ["instr(lower(fragment), ?) > 0"] * len(words)
        params: list[Any] = [*grams, *words]
        if tag:
            where.append("tag = ?")
            params.append(tag)
        where.append("score >= 3")
        params.append(max(1, min(limit, 50)))
        sql = f"""
            WITH ranked AS (
                SELECT *, {score} AS score FROM facts
            )
            SELECT id, fragment, ts, tag, src, fragment_order, char_len FROM ranked
            WHERE {" AND ".join(where)}
            ORDER BY score DESC, ts DESC, fragment_order DESC
            LIMIT ?
        """
        with _connect(self.db_path, read_only=True) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params)]

    def recent(self, *, limit: int, tag: str | None = None) -> list[dict[str, Any]]:
        """Return up to *limit* fragments ordered by ts DESC, fragment_order DESC."""
        if not self.db_path.exists():
            raise FileNotFoundError(self.db_path)

        where_sql = "1=1"
        params: list[Any] = []
        if tag:
            where_sql = "tag = ?"
            params.append(tag)
        params.append(max(1, min(limit, 50)))

        sql = f"""
            SELECT id, fragment, ts, tag, src, fragment_order, char_len
            FROM facts
            WHERE {where_sql}
            ORDER BY ts DESC, fragment_order DESC
            LIMIT ?
        """
        with _connect(self.db_path, read_only=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def ensure_current(
        self,
        fragments: list[dict[str, Any]],
        *,
        source_mtime_ns: int,
    ) -> None:
        """Rebuild when the parser version or the indexed source revision differs."""
        if self.db_path.exists():
            with _connect(self.db_path, read_only=True) as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version == self._INDEX_VERSION:
                    row = conn.execute("SELECT source_mtime_ns FROM facts LIMIT 1").fetchone()
                    if row == (source_mtime_ns,) or (row is None and not fragments):
                        return
        self.rebuild(fragments, source_mtime_ns=source_mtime_ns)

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS facts (
                id TEXT PRIMARY KEY,
                fragment TEXT NOT NULL,
                ts TEXT NOT NULL,
                tag TEXT NOT NULL,
                src TEXT NOT NULL,
                fragment_order INTEGER NOT NULL,
                char_len INTEGER NOT NULL,
                source_mtime_ns INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                id UNINDEXED,
                fragment,
                content=''
            )
            """
        )

    def _insert_fragment(
        self,
        conn: sqlite3.Connection,
        fragment: dict[str, Any],
        *,
        source_mtime_ns: int,
    ) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO facts(
                id, fragment, ts, tag, src, fragment_order, char_len, source_mtime_ns
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fragment["id"],
                fragment["fragment"],
                fragment["ts"],
                fragment["tag"],
                fragment["src"],
                int(fragment["fragment_order"]),
                int(fragment["char_len"]),
                source_mtime_ns,
            ),
        )
        rowid = conn.execute(
            "SELECT rowid FROM facts WHERE id = ?",
            (fragment["id"],),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO facts_fts(rowid, id, fragment) VALUES (?, ?, ?)",
            (rowid, fragment["id"], fragment["fragment"]),
        )

    @staticmethod
    def _fts_query(query: str) -> str:
        tokens = [token.replace('"', '""') for token in query.split() if token.strip()]
        if not tokens:
            return '""'
        return " OR ".join(f'"{token}"' for token in tokens)
