"""
Integration tests for trap_query function in db.py.

trap_query performs FTS5 full-text search over the traps store.
"""

import os
import sys
import sqlite3
import time
import importlib
import pytest

# Ensure parent directory is on path so db can be imported
_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _parent)

try:
    from db import trap_query
except ImportError:
    # Clear cached db module so we can import from .staged
    sys.modules.pop("db", None)
    sys.path.insert(0, os.path.join(_parent, ".staged"))
    from db import trap_query


TRAPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS traps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS traps_fts USING fts5(
    content,
    content_rowid=id,
    content='traps'
);

CREATE TRIGGER IF NOT EXISTS traps_fts_insert AFTER INSERT ON traps BEGIN
    INSERT INTO traps_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS traps_fts_update AFTER UPDATE ON traps BEGIN
    UPDATE traps_fts SET content = new.content WHERE rowid = new.id;
END;
CREATE TRIGGER IF NOT EXISTS traps_fts_delete AFTER DELETE ON traps BEGIN
    DELETE FROM traps_fts WHERE rowid = old.id;
END;
"""


@pytest.fixture
def conn():
    """Return an in-memory SQLite connection with the traps schema initialized."""
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(TRAPS_SCHEMA)
    yield connection
    connection.close()


def _insert_trap(conn, content):
    """Helper to insert a trap row and return its id."""
    cursor = conn.execute(
        "INSERT INTO traps (content, created_at) VALUES (?, ?)",
        (content, time.time()),
    )
    conn.commit()
    return cursor.lastrowid


def test_trap_query_returns_results_when_traps_match(conn):
    """Verify that trap_query returns matching traps."""
    _insert_trap(conn, "always check for null pointers")
    _insert_trap(conn, "never trust user input")

    result = trap_query(conn, "null pointers")

    assert "error" not in result
    assert result["count"] == 1
    assert len(result["results"]) == 1
    assert "null pointers" in result["results"][0]["content"]
    assert result["query"] == "null pointers"


def test_trap_query_respects_limit_parameter(conn):
    """Verify that the limit parameter caps the number of results."""
    for i in range(10):
        _insert_trap(conn, f"trap number {i} with common keyword")

    result = trap_query(conn, "common keyword", limit=3)

    assert "error" not in result
    assert result["count"] == 3
    assert len(result["results"]) == 3


def test_trap_query_returns_empty_list_when_no_matches(conn):
    """Verify that trap_query returns an empty list when nothing matches."""
    _insert_trap(conn, "some unrelated content")

    result = trap_query(conn, "nonexistent term")

    assert "error" not in result
    assert result["count"] == 0
    assert result["results"] == []


def test_trap_query_store_integration_write_and_query_back(conn):
    """Verify that writing a trap and querying it back works end-to-end."""
    content = "integration test trap content"
    trap_id = _insert_trap(conn, content)

    result = trap_query(conn, "integration test")

    assert "error" not in result
    assert result["count"] == 1
    assert result["results"][0]["id"] == trap_id
    assert result["results"][0]["content"] == content
    assert "created_at" in result["results"][0]


def test_trap_query_empty_query_string(conn):
    """Verify behavior when an empty query string is provided."""
    _insert_trap(conn, "some content here")

    result = trap_query(conn, "")

    # FTS5 MATCH with empty string typically returns an error or empty results
    assert "error" in result or result["count"] == 0


def test_trap_query_special_characters(conn):
    """Verify that special characters in the query are handled gracefully."""
    _insert_trap(conn, "normal content")

    result = trap_query(conn, "!@#$%^&*()")

    # Should not crash; may return error or empty results
    assert "results" in result or "error" in result
