"""SCHEMAGATE_RESTRICT_FROM_GRANTS on an engine with no grant reader must not stop the server (1.22.4).

1.22.3 put the switch in the registry install prompt with default 1, and on SQLite, DuckDB, SQL Server, Snowflake
and BigQuery the server then exited on start with NotImplementedError -- found by a from-scratch install. The
prompt now defaults to 0, and the server starts either way and logs what it did not apply.
"""
import json
import logging
import sqlite3
from pathlib import Path

from schemagate import mcp_server

ROOT = Path(__file__).resolve().parent.parent


def test_the_server_starts_on_sqlite_with_the_switch_on(tmp_path, monkeypatch, caplog):
    db = tmp_path / "shop.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, total REAL)")
    con.commit()
    con.close()
    monkeypatch.setenv("SCHEMAGATE_RESTRICT_FROM_GRANTS", "1")
    monkeypatch.setenv("SCHEMAGATE_HOME", str(tmp_path / "home"))
    with caplog.at_level(logging.WARNING, logger="schemagate.mcp"):
        cat = mcp_server._reflect(f"sqlite:///{db.as_posix()}", None)
    assert [d.name for d in cat.objects()] == ["orders"]
    assert any("nothing was restricted from grants" in r.getMessage() for r in caplog.records)


def test_the_install_prompt_defaults_the_switch_off():
    """On by default, a caller without an identity sees only what is granted to everyone -- an empty database
    for most new users. The prompt offers it; the user turns it on when the client sends identities."""
    d = json.loads((ROOT / "server.json").read_text("utf-8"))
    for pkg in d["packages"]:
        var = next(v for v in pkg["environmentVariables"] if v["name"] == "SCHEMAGATE_RESTRICT_FROM_GRANTS")
        assert var.get("default") == "0" and var.get("isRequired") is False
