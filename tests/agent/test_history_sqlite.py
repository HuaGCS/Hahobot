"""Regression tests for the archive index connection lifetime."""

import sqlite3

import pytest

from hahobot.agent.history_sqlite import _connect


def test_connection_closes_on_success_and_rollback(tmp_path):
    path = tmp_path / "history.sqlite"
    with _connect(path) as conn:
        conn.execute("CREATE TABLE example (n INTEGER)")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")
    with pytest.raises(ValueError, match="abort"), _connect(path) as failed:
        failed.execute("INSERT INTO example VALUES (1)")
        raise ValueError("abort")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        failed.execute("SELECT 1")
    with _connect(path) as fresh:
        assert fresh.execute("SELECT * FROM example").fetchall() == []
