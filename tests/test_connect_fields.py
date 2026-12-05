# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""The install form's separate connection fields, and bare URL schemes that had no installed driver.

A one-click MCP install asked for one SQLAlchemy URL. That is where people went wrong: a password with
`@` or `/` must be percent-encoded, the driver must be named, Oracle wants `?service_name=`. The form now
asks for type, host, port, user, password and database, and the server builds the URL.
"""
import json
import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from schemagate import connect
from schemagate.connect import ConnectError, FIELD_TYPES, from_env, from_fields, with_installed_driver

ROOT = Path(__file__).resolve().parents[1]
NASTY = "p@ss:w/rd?#%& é"


def _url(**f):
    url, args = from_fields(f)
    assert args == {}
    return make_url(url)


def test_demo_needs_nothing_else():
    assert from_fields({"type": "demo"}) == ("demo", {})


def test_a_password_with_url_characters_arrives_exactly_as_typed():
    u = _url(type="postgresql", host="db.example.com", user="app", password=NASTY, database="sales")
    assert u.drivername == "postgresql+psycopg"
    assert u.password == NASTY and u.username == "app"
    assert u.host == "db.example.com" and u.database == "sales" and u.port is None


def test_a_password_keeps_its_spaces():
    assert _url(type="mysql", host="h", user="u", password=" two words ").password == " two words "


@pytest.mark.parametrize("kind,driver", [("postgresql", "postgresql+psycopg"), ("postgres", "postgresql+psycopg"),
                                         ("mysql", "mysql+pymysql"), ("mariadb", "mysql+pymysql")])
def test_each_type_names_the_driver_the_install_ships(kind, driver):
    u = _url(type=kind, host="h", port="6000", user="u", password="p", database="d")
    assert (u.drivername, u.port) == (driver, 6000)


def test_sql_server_uses_pymssql_when_installed(monkeypatch):
    monkeypatch.setattr(connect, "_has_module", lambda m: m == "pymssql")
    assert _url(type="mssql", host="h", user="sa", password="p", database="d").drivername == "mssql+pymssql"
    monkeypatch.setattr(connect, "_has_module", lambda m: False)
    assert _url(type="sqlserver", host="h", user="sa", password="p", database="d").drivername == "mssql+pyodbc"


def test_oracle_service_name_goes_where_the_driver_reads_it():
    u = _url(type="oracle", host="dbhost", port="1521", user="scott", password="t", database="FREEPDB1")
    assert u.drivername == "oracle+oracledb" and u.query["service_name"] == "FREEPDB1" and u.database is None


@pytest.mark.parametrize("dsn", ["(description=(address=(protocol=tcps)(port=1522)(host=adb.example.com))"
                                 "(connect_data=(service_name=x_low.adb.oraclecloud.com)))",
                                 "dbhost:1521/FREEPDB1", "mydb_high"])
def test_oracle_connect_strings_go_to_the_driver_as_dsn(dsn):
    host = None if dsn == "mydb_high" else "ignored-host"
    u = _url(type="oracle", host=host, user="ADMIN", password=NASTY, database=dsn)
    assert u.query["dsn"] == dsn and u.password == NASTY and u.host is None


def test_file_databases_take_the_path(tmp_path):
    p = str(tmp_path / "shop.db")
    assert _url(type="sqlite", database=p).database == p
    assert _url(type="duckdb", database=p).drivername == "duckdb"


def test_databricks_from_workspace_token_and_warehouse():
    u = _url(type="databricks", host="https://dbc-1.cloud.databricks.com/", password="dapi123",
             database="samples.tpch", options="http_path=/sql/1.0/warehouses/abc")
    assert u.drivername == "databricks" and u.username == "token" and u.password == "dapi123"
    assert u.host == "dbc-1.cloud.databricks.com"
    assert dict(u.query) == {"http_path": "/sql/1.0/warehouses/abc", "catalog": "samples", "schema": "tpch"}


def test_snowflake_and_bigquery():
    s = _url(type="snowflake", host="xy12345.us-east-1", user="u", password="p", database="DB/PUBLIC",
             options="warehouse=WH;role=ANALYST")
    assert (s.host, s.database, dict(s.query)) == ("xy12345.us-east-1", "DB/PUBLIC",
                                                  {"warehouse": "WH", "role": "ANALYST"})
    b = _url(type="bigquery", host="my-project", database="sales")
    assert (b.drivername, b.host, b.database) == ("bigquery", "my-project", "sales")
    assert _url(type="bigquery", database="my-project/sales").host == "my-project"


@pytest.mark.parametrize("fields,msg", [
    ({"type": "nosuch"}, "unknown database type"),
    ({"type": "postgresql"}, "needs a host"),
    ({"type": "postgresql", "host": "h", "port": "54x"}, "port must be a number"),
    ({"type": "sqlite"}, "file path"),
    ({"type": "databricks", "host": "h"}, "http_path"),
    ({"type": "snowflake"}, "account"),
])
def test_a_wrong_field_says_which(fields, msg):
    with pytest.raises(ConnectError, match=msg):
        from_fields(fields)


def test_from_env_is_off_unless_a_type_is_set():
    assert from_env({}) is None
    assert from_env({"SCHEMAGATE_DB_TYPE": "  "}) is None
    assert from_env({"SCHEMAGATE_DB_TYPE": "demo", "SCHEMAGATE_DB_HOST": ""}) == ("demo", {})


@pytest.mark.parametrize("url,installed,want", [
    ("postgres://u:p@h/d", {"psycopg"}, "postgresql+psycopg://u:p@h/d"),
    ("postgresql://u:p@h/d", {"psycopg2"}, "postgresql+psycopg2://u:p@h/d"),
    ("mysql://u:p@h/d", {"pymysql"}, "mysql+pymysql://u:p@h/d"),
    ("mariadb://u:p@h/d", {"pymysql"}, "mysql+pymysql://u:p@h/d"),
    ("mysql://u:p@h/d", {"MySQLdb", "pymysql"}, "mysql+mysqldb://u:p@h/d"),
    ("sqlserver://u:p@h/d", {"pymssql"}, "mssql+pymssql://u:p@h/d"),
    ("mssql://u:p@h/d?driver=ODBC+Driver+18+for+SQL+Server", {"pymssql"},
     "mssql://u:p@h/d?driver=ODBC+Driver+18+for+SQL+Server"),
    ("oracle://u:p@h/?service_name=x", {"oracledb"}, "oracle+oracledb://u:p@h/?service_name=x"),
    ("postgresql+asyncpg://u:p@h/d", set(), "postgresql+asyncpg://u:p@h/d"),
    ("sqlite:///x.db", set(), "sqlite:///x.db"),
    ("demo", set(), "demo"),
])
def test_bare_schemes_use_an_installed_driver(monkeypatch, url, installed, want):
    monkeypatch.setattr(connect, "_has_module", lambda m: m in installed)
    assert with_installed_driver(url) == want


def test_the_server_builds_its_url_from_the_fields(monkeypatch, tmp_path):
    from schemagate import mcp_server
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id integer primary key, name text)")
    for k in ("SCHEMAGATE_DATABASE_URL", "SCHEMAGATE_CONNECT_ARGS", "SCHEMAGATE_CATALOG_CONFIG",
              "SCHEMAGATE_RESTRICT_FROM_GRANTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SCHEMAGATE_DATABASE_URL", "")          # what an empty form answer looks like
    monkeypatch.setenv("SCHEMAGATE_DB_TYPE", "sqlite")
    monkeypatch.setenv("SCHEMAGATE_DB_NAME", str(db))
    cat = mcp_server.build_catalog()
    assert any("customers" in n for n in cat._docs)
    assert make_url(mcp_server.os.environ["SCHEMAGATE_DATABASE_URL"]).database == str(db)


def test_a_url_wins_over_the_fields(monkeypatch):
    from schemagate import mcp_server
    monkeypatch.setenv("SCHEMAGATE_DATABASE_URL", "demo")
    monkeypatch.setenv("SCHEMAGATE_DB_TYPE", "postgresql")       # would fail: no host
    assert len(mcp_server.build_catalog()._docs) > 0


def test_a_bad_field_stops_the_server_with_the_reason(monkeypatch):
    from schemagate import mcp_server
    monkeypatch.delenv("SCHEMAGATE_DATABASE_URL", raising=False)
    monkeypatch.setenv("SCHEMAGATE_DB_TYPE", "postgresql")
    with pytest.raises(SystemExit, match="needs a host"):
        mcp_server.build_catalog()


# --- Oracle connections saved in SQL Developer for VS Code / SQLcl -----------------------------------------

def _save(home, folder, text):
    d = home / "connections" / folder
    d.mkdir(parents=True)
    (d / "dbtools.properties").write_text(text, "utf-8")
    (d / "credentials.sso").write_bytes(b"\xa1\xf8N8 opaque wallet")   # never read


@pytest.fixture
def store(tmp_path):
    home = tmp_path / "DBTools"
    # SQLcl / the VS Code extension: Java properties, `:` escaped in the connect string
    _save(home, "Xk3vS9qLm2Rt7Yb1Wc8DfA", "#Wed Dec 03 15:30:00 MST 2026\nname=sales_prod\n"
          "type=ORACLE_DATABASE\nconnectionString=//dbhost\\:1521/salespdb\nuserName=REPORTER\n")
    # imported from SQL Developer desktop
    _save(home, "Qw8Er5Ty2Ui9Op4As7Df1G", "name=HR Basic\ntype=ORACLE_BASIC\nhost=hrdb.internal\nport=1522\n"
          "serviceName=hrpdb\nuserName=hr\n")
    _save(home, "Zx1Cv2Bn3Mm4Nb5Vc6Xz7L", "name = legacy sid\ntype=ORACLE_BASIC\nhost=old\nport=1521\nsid=ORCL\n"
          "userName=scott\n")
    _save(home, "Lk9Jh8Gf7Ds6Ap5Oi4Uy3T", "name=adb\ntype=ORACLE_DATABASE\nconnectionString=(description\\=(address\\="
          "(protocol\\=tcps)(port\\=1522)(host\\=adb.us-ashburn-1.oraclecloud.com))(connect_data\\=(service_name\\="
          "x_low.adb.oraclecloud.com)))\nuserName=ADMIN\n")
    _save(home, "Mn2Bv3Cx4Za5Sd6Fg7Hj8K", "name=custom\ntype=ORACLE_DATABASE\n"
          "url=jdbc\\:oracle\\:thin\\:@//cust\\:1521/svc\nuserName=u\n")
    _save(home, "Po0Iu9Yt8Re7Wq6As5Df4G", "name=cloud\ntype=OCI_DBTOOLS\nociProfile=DEFAULT\n")
    return {"SCHEMAGATE_DBTOOLS_HOME": str(home)}


@pytest.mark.parametrize("name,user,dsn", [
    ("sales_prod", "REPORTER", "dbhost:1521/salespdb"),
    ("HR Basic", "hr", "hrdb.internal:1522/hrpdb"),
    ("hr basic", "hr", "hrdb.internal:1522/hrpdb"),                    # case is forgiven when unambiguous
    ("legacy sid", "scott", "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=old)(PORT=1521))(CONNECT_DATA=(SID=ORCL)))"),
    ("adb", "ADMIN", "(description=(address=(protocol=tcps)(port=1522)(host=adb.us-ashburn-1.oraclecloud.com))"
                     "(connect_data=(service_name=x_low.adb.oraclecloud.com)))"),
    ("custom", "u", "cust:1521/svc"),
])
def test_a_saved_connection_is_found_by_name(store, name, user, dsn):
    assert connect.saved_oracle_connection(name, store) == {"user": user, "dsn": dsn}


def test_the_form_uses_the_saved_connection_and_the_typed_password(store):
    url, args = from_env({**store, "SCHEMAGATE_DB_TYPE": "oracle", "SCHEMAGATE_DB_CONNECTION": "sales_prod",
                          "SCHEMAGATE_DB_PASSWORD": NASTY})
    u = make_url(url)
    assert (u.drivername, u.username, u.password, u.query["dsn"]) == (
        "oracle+oracledb", "REPORTER", NASTY, "dbhost:1521/salespdb")


def test_a_connection_name_alone_means_oracle(store):
    url, _ = from_env({**store, "SCHEMAGATE_DB_TYPE": "demo", "SCHEMAGATE_DB_CONNECTION": "HR Basic",
                       "SCHEMAGATE_DB_PASSWORD": "pw"})
    assert make_url(url).query["dsn"] == "hrdb.internal:1522/hrpdb"
    assert from_env({**store, "SCHEMAGATE_DB_CONNECTION": "HR Basic", "SCHEMAGATE_DB_PASSWORD": "pw"})


def test_a_typed_user_overrides_the_saved_one(store):
    url, _ = from_env({**store, "SCHEMAGATE_DB_TYPE": "oracle", "SCHEMAGATE_DB_CONNECTION": "sales_prod",
                       "SCHEMAGATE_DB_USER": "OTHER", "SCHEMAGATE_DB_PASSWORD": "pw"})
    assert make_url(url).username == "OTHER"


@pytest.mark.parametrize("name,password,msg", [
    ("sales_prod", None, "type its password"),
    ("nosuch", "pw", "saved: HR Basic, adb, cloud, custom, legacy sid, sales_prod"),
    ("cloud", "pw", "OCI_DBTOOLS"),
])
def test_saved_connection_errors_say_what_to_do(store, name, password, msg):
    env = {**store, "SCHEMAGATE_DB_TYPE": "oracle", "SCHEMAGATE_DB_CONNECTION": name}
    if password:
        env["SCHEMAGATE_DB_PASSWORD"] = password
    with pytest.raises(ConnectError, match=re.escape(msg)):
        from_env(env)


def test_the_default_store_locations(tmp_path):
    homes = connect.dbtools_homes({"APPDATA": str(tmp_path / "Roaming"), "USERPROFILE": str(tmp_path)})
    assert homes[0] == str(tmp_path / "Roaming" / "DBTools") and str(tmp_path / ".dbtools") in homes


def test_java_properties_escapes_and_continuations():
    p = connect._java_properties("! c\n# c\na\\ b = x\\=y\nc:1\\u00e9\nlong=one \\\n    two\nempty=\n")
    assert p == {"a b": "x=y", "c": "1é", "long": "one two", "empty": ""}


def test_the_install_form_offers_every_type_as_a_pick_list():
    doc = json.loads((ROOT / "server.json").read_text("utf-8"))
    assert doc.get("title") == "schemagate"
    for pkg in doc["packages"]:
        env = {v["name"]: v for v in pkg["environmentVariables"]}
        t = env["SCHEMAGATE_DB_TYPE"]
        assert t["choices"] == list(FIELD_TYPES) and t["default"] == "demo" and t["isRequired"]
        assert env["SCHEMAGATE_DB_PASSWORD"]["isSecret"] and env["SCHEMAGATE_DATABASE_URL"]["isSecret"]
        assert not env["SCHEMAGATE_DATABASE_URL"]["isRequired"]
        for name, v in env.items():
            if name != "SCHEMAGATE_DB_TYPE":
                assert not v["isRequired"], name
        assert set(connect.FIELD_ENV.values()) <= set(env)


def test_a_snowflake_key_file_is_a_connect_argument_not_a_url_parameter():
    """snowflake-sqlalchemy refuses `private_key_file` in a URL ("cannot be set via the URL query string for
    safety reasons"), and Snowflake requires MFA from password users, so without this a key pair could not be
    used from the form at all. Measured on a paid account: the password login fails with 390197."""
    url, args = from_fields({"type": "snowflake", "host": "org-acct", "user": "SVC", "database": "DB/SCH",
                             "options": "warehouse=WH&private_key_file=/keys/k.p8&private_key_file_pwd=s3"})
    assert args == {"private_key_file": "/keys/k.p8", "private_key_file_pwd": "s3"}
    assert "private_key" not in url and "warehouse=WH" in url and url.startswith("snowflake://SVC@org-acct/DB/SCH")
    url, args = from_fields({"type": "snowflake", "host": "org-acct", "user": "u", "password": "p",
                             "options": "warehouse=WH"})
    assert args == {} and "warehouse=WH" in url
