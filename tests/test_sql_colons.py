"""A user's SQL reaches the database exactly as written, colons included.

SQLAlchemy's `text()` reads `:name` as a parameter inside string literals too, and removes a backslash before a
colon. BIRD's `WHERE time LIKE '_:%:__.___'` (formula_1, questions 938 and 990) was rejected with "a value is
required for bind parameter '__'". `answer.as_statement` escapes exactly the colons `text()` would rewrite.
"""
from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy.dialects import mssql, mysql, oracle, postgresql, sqlite as sqlite_d

from schemagate import Catalog, mcp_server
from schemagate.answer import as_statement

CASES = [
    "SELECT t FROM r WHERE t LIKE '_:%:__.___'",   # BIRD formula_1: a lap time
    "SELECT 'at :noon'",                           # a word after a colon, inside a string
    "SELECT '5'::int",                             # PostgreSQL cast
    "SELECT 'a:b'",
    "SELECT '09:30:00'",
    r"SELECT 'C:\:x', 'y\:'",                      # a literal backslash before a colon
    "SELECT ':'",
    "SELECT 1 WHERE @a := 1",
    "SELECT ':a$b'",
    'SELECT 1 AS ":odd"',
    "SELECT x::text || ':' || y FROM t",
    "SELECT '%:%', '100%'",
    "SELECT ':' || ':x::'",
]


@pytest.mark.parametrize("dialect", [sqlite_d.dialect(), postgresql.dialect(), mysql.dialect(), mssql.dialect(),
                                     oracle.dialect()], ids=lambda d: d.name)
@pytest.mark.parametrize("sql", CASES)
def test_the_database_receives_exactly_what_was_written(dialect, sql):
    compiled = as_statement(sql).compile(dialect=dialect)
    out = str(compiled)
    if dialect.paramstyle in ("pyformat", "format"):
        out = out.replace("%%", "%")               # the driver turns %% back into % when it sends it
    assert out == sql
    assert not compiled.binds


@pytest.fixture
def served(tmp_path, monkeypatch):
    db = tmp_path / "laps.db"
    with sqlite3.connect(db) as c:
        c.executescript("CREATE TABLE results (driver TEXT, time TEXT, note TEXT);"
                        "INSERT INTO results VALUES ('ana', '1:34:50.616', 'at :noon'), ('ben', '+5.478', 'C:\\:x'),"
                        " ('cy', NULL, 'plain');")
    url = "sqlite:///" + db.as_posix()
    monkeypatch.delenv("SCHEMAGATE_MEMORY", raising=False)
    mcp_server.build_catalog(catalog=Catalog().bootstrap(url))
    monkeypatch.setattr(mcp_server, "_URL", url, raising=False)
    monkeypatch.setattr(mcp_server, "_ENGINE", None, raising=False)


def test_birds_lap_time_pattern_runs(served):
    out = mcp_server.run_query("SELECT driver FROM results WHERE time LIKE '_:%:__.___'")
    assert "error" not in out, out
    assert out["rows"] == [["ana"]]


def test_colons_and_backslashes_in_strings_match_what_is_stored(served):
    out = mcp_server.run_query("SELECT driver FROM results WHERE note = 'at :noon' OR note = 'C:\\:x' ORDER BY driver")
    assert out["rows"] == [["ana"], ["ben"]], out


def test_a_parameter_still_cannot_be_smuggled_in(served):
    """Nothing is ever bound to a user's SQL; `:name` outside a string is just text the database rejects."""
    out = mcp_server.run_query("SELECT driver FROM results WHERE driver = :who")
    assert "error" in out and "bind parameter" not in out["error"]
