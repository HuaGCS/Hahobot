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
_LEGACY_TAG = "legacy"
_UNKNOWN_SRC = "unknown"
_UNSEGMENTED_SCRIPTS = (
    r"\p{Han}\p{Hiragana}\p{Katakana}\p{Bopomofo}\p{Hangul}"
    r"\p{Thai}\p{Lao}\p{Myanmar}\p{Khmer}\u3040-\u30ff\uff66-\uff9f"
)
_UNSEGMENTED_SCRIPT_RE = regex.compile(f"[{_UNSEGMENTED_SCRIPTS}]")
_SCRIPT_RUN_RE = regex.compile(f"[{_UNSEGMENTED_SCRIPTS}]+|[^{_UNSEGMENTED_SCRIPTS}]+")
_WORD_RE = regex.compile(r"[\p{L}\p{M}\p{N}]+")
_MAX_SUBSTRING_TERMS = 500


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


def parse_memory_fragments(text: str, *, default_ts: str) -> list[dict[str, Any]]:
    """Split MEMORY.md *text* by blank-line boundaries, returning fragment dicts.

    Each dict has keys: id, fragment, ts, tag, src, fragment_order, char_len.

    ``id`` is ``sha256(fragment_body)[:16]`` (lowercase hex). Whitespace-only
    sections are skipped. Headers like
    ``<!-- ts:YYYY-MM-DDTHH:MM tag:WORD src:WORD -->`` on the first line are
    parsed and stripped from the body; remaining body becomes ``fragment``.
    Tokens may appear in any order; missing tokens default to
    ``tag=legacy``/``src=unknown``/``ts=default_ts``.
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    sections = [block for block in re.split(r"\n\s*\n", normalized) if block.strip()]

    fragments: list[dict[str, Any]] = []
    for order, raw in enumerate(sections):
        ts, tag, src, body = _split_header(raw, default_ts=default_ts)
        body = body.strip()
        if not body:
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        fragments.append(
            {
                "id": digest,
                "fragment": body,
                "ts": ts,
                "tag": tag,
                "src": src,
                "fragment_order": order,
                "char_len": len(body),
            }
        )
    return fragments


def _split_header(raw: str, *, default_ts: str) -> tuple[str, str, str, str]:
    """Extract metadata header (if any) from the first line of *raw*."""
    first, _, remainder = raw.partition("\n")
    match = _HEADER_RE.match(first.strip())
    if not match:
        return default_ts, _LEGACY_TAG, _UNKNOWN_SRC, raw
    tokens = {m.group("key"): m.group("value") for m in _TOKEN_RE.finditer(match.group("body"))}
    if not tokens:
        return default_ts, _LEGACY_TAG, _UNKNOWN_SRC, raw
    return (
        tokens.get("ts", default_ts),
        tokens.get("tag", _LEGACY_TAG),
        tokens.get("src", _UNKNOWN_SRC),
        remainder,
    )


class MemoryFactsSQLiteIndex:
    """Persona-local derived FTS index over MEMORY.md fragments."""

    DB_FILENAME = "facts.sqlite"

    def __init__(self, memory_dir: Path) -> None:
        self.memory_dir = memory_dir
        self.db_path = memory_dir / self.DB_FILENAME

    def rebuild(self, fragments: list[dict[str, Any]], *, source_mtime_ns: int) -> int:
        """Wipe and recreate the index from *fragments*. Returns count inserted."""
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        with _connect(self.db_path) as conn:
            self._drop_schema(conn)
            self._create_schema(conn)
            for fragment in fragments:
                self._insert_fragment(conn, fragment, source_mtime_ns=source_mtime_ns)
            conn.commit()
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

        if _UNSEGMENTED_SCRIPT_RE.search(query):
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
        """Rebuild when DB is missing or older than the source mtime."""
        try:
            db_mtime_ns = self.db_path.stat().st_mtime_ns
        except FileNotFoundError:
            self.rebuild(fragments, source_mtime_ns=source_mtime_ns)
            return
        if db_mtime_ns < source_mtime_ns:
            self.rebuild(fragments, source_mtime_ns=source_mtime_ns)

    def _drop_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute("DROP TABLE IF EXISTS facts_fts")
        conn.execute("DROP TABLE IF EXISTS facts")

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
