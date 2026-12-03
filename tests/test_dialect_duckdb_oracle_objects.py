"""DuckDB's catalog-qualified schemas and Oracle's maintained objects (1.22.2). No database needed; the live
DuckDB check runs only where duckdb-engine is installed."""
import re

import pytest

from schemagate.dialects import _info_schema_filter
from schemagate.dialects import duckdb as ddb
from schemagate.dialects import oracle


def test_duckdb_catalog_qualified_schema_filters_on_both_columns():
    where, params = _info_schema_filter("duckdb", "shop.main", "current_schema()")
    assert where == "table_catalog = :c AND table_schema = :s" and params == {"c": "shop", "s": "main"}


def test_bare_schema_and_other_dialects_are_unchanged():
    assert _info_schema_filter("duckdb", "main", "x") == ("table_schema = :s", {"s": "main"})
    assert _info_schema_filter("postgresql", "a.b", "x") == ("table_schema = :s", {"s": "a.b"})
    assert _info_schema_filter("mysql", None, "DATABASE()") == ("table_schema = DATABASE()", {})


@pytest.mark.parametrize("schema, internal", [
    ("system.main", True), ("temp.main", True), ("shop.information_schema", True), ("shop.pg_catalog", True),
    ("shop.main", False), ("shop.sales", False), ("main", False)])
def test_duckdb_engine_catalogs_are_internal(schema, internal):
    assert ddb.looks_internal(schema) is internal


@pytest.mark.parametrize("name, maintained", [
    ("DR$SG_PASSAGES_TEXT$I", True), ("DM$VPALL_MINILM_L12_V2", True), ("BIN$abc==$0", True),
    ("MLOG$_ORDERS", True), ("VECTOR$IDX$1", True), ("SYS_IOT_OVER_123", True),
    ("SG_PASSAGES", False), ("ORDERS", False), ("DRIVERS", False), ("DM_STATS", False)])
def test_oracle_maintained_object_pattern(name, maintained):
    assert bool(re.match(oracle._MAINTAINED_OBJECT_PATTERN, name)) is maintained


def test_live_duckdb_reflects_tables_on_any_sqlalchemy(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    pytest.importorskip("duckdb_engine")
    from sqlalchemy import create_engine
    from schemagate.introspect import reflect
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers(id INTEGER PRIMARY KEY, name VARCHAR); CREATE SCHEMA sales;"
                "CREATE TABLE sales.orders(id INTEGER, customer_id INTEGER)")
    con.close()
    docs = reflect(create_engine(f"duckdb:///{path.as_posix()}"))
    names = sorted(d.name for d in docs)
    assert names == ["customers", "orders"], names
    assert all(d.columns for d in docs)
