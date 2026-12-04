# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Saved connections from VS Code's database extensions and Oracle's tools, picked by name in chat.

The password never travels through chat: it comes from SQLTools' plain-text setting (the user's choice),
the OS credential store (`schemagate-mcp login NAME`), or SCHEMAGATE_DB_PASSWORD.
"""
import json
import sqlite3

import pytest
from sqlalchemy.engine import make_url

from schemagate import dbprofiles
from schemagate.connect import ConnectError

SETTINGS = """{
  // VS Code writes comments and trailing commas into settings.json
  "editor.fontSize": 14,
  "mssql.connections": [
    {"server": "sql.example.com,1444", "database": "Sales", "authenticationType": "SqlLogin",
     "user": "reporter", "profileName": "sales-prod", "savePassword": true, "emptyPasswordInput": false},
    {"server": "corp-sql", "database": "HR", "authenticationType": "Integrated", "profileName": "hr-windows"},
    {"connectionString": "Server=tcp:az.database.windows.net,1433;Database=ops;User ID=ops_ro;",
     "profileName": "azure-ops", "authenticationType": "SqlLogin"},
  ],
  "pgsql.connections": [
    {"server": "pg.example.com", "port": 6432, "database": "analytics", "user": "ana",
     "profileName": "analytics", "authenticationType": "SqlLogin"},
  ],
  /* SQLTools */
  "sqltools.connections": [
    {"name": "local mysql", "driver": "MySQL", "server": "127.0.0.1", "port": 3306, "database": "shop",
     "username": "root", "password": "pl@in/text", "previewLimit": 50},
    {"name": "files", "driver": "SQLite", "database": "C:/data/app.db"},
    {"name": "ask me", "driver": "PostgreSQL", "server": "h", "database": "d", "username": "u",
     "askForPassword": true},
    {"name": "cs", "driver": "PostgreSQL", "connectString": "postgresql://cs_user@cs-host:5432/csdb"},
    {"name": "weird", "driver": "Cassandra", "server": "c"},
  ],
}"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = tmp_path / "settings.json"
    s.write_text(SETTINGS, "utf-8")
    home = tmp_path / "DBTools" / "connections" / "Ab12Cd34Ef56Gh78Ij90Kl"
    home.mkdir(parents=True)
    (home / "dbtools.properties").write_text(
        "name=ORA docs\ntype=ORACLE_DATABASE\nconnectionString=//ora\\:1521/docs\nuserName=SGDOCS\n", "utf-8")
    monkeypatch.setattr(dbprofiles, "stored_password", lambda name: {"ask me": "kept-in-keyring"}.get(name))
    return {"SCHEMAGATE_VSCODE_SETTINGS": str(s), "SCHEMAGATE_DBTOOLS_HOME": str(tmp_path / "DBTools")}


def test_every_extension_format_is_found(env):
    got = {c["name"]: c for c in dbprofiles.discover(env)}
    assert set(got) == {"sales-prod", "hr-windows", "azure-ops", "analytics", "local mysql", "files", "ask me",
                        "cs", "weird", "ORA docs"}
    s = got["sales-prod"]
    assert (s["type"], s["host"], s["port"], s["database"], s["user"]) == ("mssql", "sql.example.com", "1444",
                                                                          "Sales", "reporter")
    a = got["azure-ops"]
    assert (a["host"], a["port"], a["database"], a["user"]) == ("az.database.windows.net", "1433", "ops", "ops_ro")
    assert got["analytics"]["port"] == "6432" and got["ORA docs"]["source"].startswith("Oracle")


def test_what_a_tool_shows_has_no_secret(env):
    shown = json.dumps([dbprofiles.public(c) for c in dbprofiles.discover(env)])
    assert "pl@in/text" not in shown and "connectString" not in shown and "_password" not in shown
    pub = {c["name"]: dbprofiles.public(c) for c in dbprofiles.discover(env)}
    assert pub["hr-windows"]["usable"] is False and "Integrated" in pub["hr-windows"]["why_not"]
    assert pub["weird"]["usable"] is False


def test_plaintext_sqltools_password_is_used(env):
    u = make_url(dbprofiles.resolve(dbprofiles.find("local mysql", env), env))
    assert (u.drivername, u.host, u.port, u.username, u.password, u.database) == (
        "mysql+pymysql", "127.0.0.1", 3306, "root", "pl@in/text", "shop")


def test_keyring_password_is_used(env):
    assert make_url(dbprofiles.resolve(dbprofiles.find("ask me", env), env)).password == "kept-in-keyring"


def test_no_password_says_the_one_command_to_run(env):
    with pytest.raises(ConnectError, match=r'schemagate-mcp login "sales-prod"'):
        dbprofiles.resolve(dbprofiles.find("sales-prod", env), env)


def test_the_form_password_never_goes_to_another_host(env):
    # SCHEMAGATE_DB_PASSWORD belongs to the database typed into the form; a saved connection elsewhere must
    # not be sent it
    with pytest.raises(ConnectError, match="schemagate-mcp login"):
        dbprofiles.resolve(dbprofiles.find("analytics", env), {**env, "SCHEMAGATE_DB_PASSWORD": "form-db-secret"})


def test_connect_string_and_file_and_oracle(env, monkeypatch):
    monkeypatch.setattr(dbprofiles, "stored_password", lambda name: "p")
    u = make_url(dbprofiles.resolve(dbprofiles.find("cs", env), env))
    assert (u.host, u.username, u.password) == ("cs-host", "cs_user", "p")
    assert make_url(dbprofiles.resolve(dbprofiles.find("files", env), env)).database == "C:/data/app.db"
    o = make_url(dbprofiles.resolve(dbprofiles.find("ORA docs", env), env))
    assert (o.username, o.query["dsn"]) == ("SGDOCS", "ora:1521/docs")
    a = make_url(dbprofiles.resolve(dbprofiles.find("analytics", env), env))
    assert (a.drivername, a.port, a.password) == ("postgresql+psycopg", 6432, "p")


def test_unsupported_and_unknown_names_explain(env):
    with pytest.raises(ConnectError, match="Integrated"):
        dbprofiles.resolve(dbprofiles.find("hr-windows", env), env)
    with pytest.raises(ConnectError, match="saved: ORA docs, analytics"):
        dbprofiles.find("nope", env)
    assert dbprofiles.find("SALES-PROD", env)["name"] == "sales-prod"


def test_jsonc_keeps_slashes_inside_strings():
    assert dbprofiles._jsonc('{"a": "http://x//y", /* c */ "b": [1,2,],}') == {"a": "http://x//y", "b": [1, 2]}


def test_a_broken_settings_file_is_skipped(tmp_path):
    bad = tmp_path / "s.json"
    bad.write_text("{not json", "utf-8")
    assert dbprofiles.discover({"SCHEMAGATE_VSCODE_SETTINGS": str(bad),
                                "SCHEMAGATE_DBTOOLS_HOME": str(tmp_path / "none")}) == []


# --- the tools ------------------------------------------------------------------------------------------

@pytest.fixture
def two_dbs(tmp_path, monkeypatch):
    paths = {}
    for name, table in (("first", "alpha"), ("second", "beta")):
        p = tmp_path / f"{name}.db"
        with sqlite3.connect(p) as c:
            c.execute(f"create table {table} (id integer primary key)")
            c.execute(f"insert into {table} values (1)")
        paths[name] = p
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"sqltools.connections": [
        {"name": "first db", "driver": "SQLite", "database": str(paths["first"])},
        {"name": "second db", "driver": "SQLite", "database": str(paths["second"])},
        {"name": "needs pw", "driver": "PostgreSQL", "server": "127.0.0.1", "port": 1, "database": "x",
         "username": "u"}]}), "utf-8")
    monkeypatch.setenv("SCHEMAGATE_VSCODE_SETTINGS", str(s))
    monkeypatch.setenv("SCHEMAGATE_DBTOOLS_HOME", str(tmp_path / "none"))
    for k in ("SCHEMAGATE_DATABASE_URL", "SCHEMAGATE_DB_TYPE", "SCHEMAGATE_DB_PASSWORD", "SCHEMAGATE_CONNECT_ARGS",
              "SCHEMAGATE_RESTRICT_FROM_GRANTS", "SCHEMAGATE_CATALOG_CONFIG", "SCHEMAGATE_MCP_TRANSPORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(dbprofiles, "stored_password", lambda name: None)
    return paths


def test_switching_databases_in_a_session(two_dbs, monkeypatch):
    from schemagate import mcp_server as m
    monkeypatch.setenv("SCHEMAGATE_DATABASE_URL", "demo")
    m.build_catalog()
    listed = m.list_connections()
    assert listed["count"] == 3 and "demo" in str(listed["current"])
    r = m.connect_database("first db")
    assert r["ok"] and r["objects"] == 1
    assert m.run_query("SELECT COUNT(*) FROM main.alpha")["rows"] == [[1]]
    r = m.connect_database("second db")
    assert r["ok"] and "beta" in json.dumps(m.list_objects())
    assert "error" in m.run_query("SELECT COUNT(*) FROM main.alpha")
    assert m.refresh_catalog()["ok"]                       # re-reads the database it switched to
    assert "beta" in json.dumps(m.list_objects())
    assert m.connect_database("demo")["ok"]


def test_a_failed_switch_keeps_the_current_database(two_dbs):
    from schemagate import mcp_server as m
    assert m.connect_database("first db")["ok"]
    r = m.connect_database("needs pw")
    assert r["ok"] is False and "schemagate-mcp login" in r["error"] and "first" in str(r["still_using"])
    r = m.connect_database("no such")
    assert r["ok"] is False and "first db" in r["error"]
    assert m.run_query("SELECT COUNT(*) FROM main.alpha")["rows"] == [[1]]


def test_the_tools_exist_only_on_a_local_server(monkeypatch):
    from schemagate import mcp_server as m
    monkeypatch.delenv("SCHEMAGATE_MCP_CONNECT", raising=False)
    monkeypatch.setenv("SCHEMAGATE_MCP_TRANSPORT", "stdio")
    assert m._connection_tools_enabled()
    for transport in ("http", "streamable-http", "sse"):
        monkeypatch.setenv("SCHEMAGATE_MCP_TRANSPORT", transport)
        assert not m._connection_tools_enabled()
    monkeypatch.setenv("SCHEMAGATE_MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("SCHEMAGATE_MCP_CONNECT", "0")
    assert not m._connection_tools_enabled()


def test_login_stores_the_password_without_echo(two_dbs, monkeypatch, capsys):
    from schemagate import mcp_server as m
    stored = {}
    monkeypatch.setattr(dbprofiles, "store_password", lambda n, p: stored.update({n: p}))
    monkeypatch.setattr("getpass.getpass", lambda prompt: "s3cret!")
    with pytest.raises(SystemExit) as e:
        m.main(["login", "needs pw"])
    assert e.value.code == 0 and stored == {"needs pw": "s3cret!"}
    assert "s3cret" not in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        m.main(["connections"])
    assert e.value.code == 0 and "first db" in capsys.readouterr().out
