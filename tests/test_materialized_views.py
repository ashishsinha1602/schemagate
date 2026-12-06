"""Materialized views reach the catalog, marked as what they are.

The unit half runs everywhere. The live half needs a database:

    SCHEMAGATE_PG_URL=postgresql://postgres:pw@127.0.0.1:5432/app       pytest tests/test_materialized_views.py
    SCHEMAGATE_ORACLE_URL=oracle+oracledb://app:pw@host:1521/?service_name=FREEPDB1  pytest tests/test_materialized_views.py

Everything the live tests create is named SGMV_* and dropped after.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import mssql, oracle, postgresql
from sqlalchemy import types as sat

from schemagate import Catalog, Principal
from schemagate.introspect import _type_text, _with_materialized_views


class _Insp:
    def __init__(self, mv=None, exc=None):
        self._mv, self._exc = mv, exc

    def get_materialized_view_names(self, schema=None):
        if self._exc:
            raise self._exc
        return list(self._mv or [])


def test_materialized_views_are_added_marked():
    names = [("orders", "TABLE"), ("big_orders", "VIEW")]
    out = _with_materialized_views(_Insp(["orders_per_minute"]), "public", names)
    assert out == names + [("orders_per_minute", "MATERIALIZED VIEW")]


def test_a_dialect_that_already_lists_them_as_views_has_them_relabelled_not_doubled():
    # Databricks and BigQuery return materialized views from get_view_names as well.
    names = [("t", "TABLE"), ("mv", "VIEW"), ("v", "VIEW")]
    out = _with_materialized_views(_Insp(["mv"]), None, names)
    assert out == [("t", "TABLE"), ("mv", "MATERIALIZED VIEW"), ("v", "VIEW")]


@pytest.mark.parametrize("insp", [_Insp(exc=NotImplementedError()), _Insp(exc=RuntimeError("ORA-00942")),
                                  object(), _Insp([])])
def test_no_support_or_a_refused_catalog_leaves_the_list_unchanged(insp):
    names = [("t", "TABLE")]
    assert _with_materialized_views(insp, None, names) == names


@pytest.mark.parametrize("sa_type, want", [
    (postgresql.TIMESTAMP(timezone=True), "TIMESTAMP WITH TIME ZONE"),
    (postgresql.TIME(timezone=True), "TIME WITH TIME ZONE"),
    (postgresql.TIMESTAMP(), "TIMESTAMP"),
    (oracle.TIMESTAMP(timezone=True), "TIMESTAMP WITH TIME ZONE"),
    (oracle.TIMESTAMP(local_timezone=True), "TIMESTAMP WITH LOCAL TIME ZONE"),
    (mssql.DATETIMEOFFSET(), "DATETIMEOFFSET"),
    (sat.Integer(), "INTEGER"),
])
def test_a_time_with_a_zone_says_so(sa_type, want):
    assert _type_text(sa_type) == want


def test_databricks_types_are_spelled_the_databricks_way():
    pytest.importorskip("databricks.sqlalchemy")
    from databricks.sqlalchemy import DatabricksDialect
    from databricks.sqlalchemy._types import TIMESTAMP
    d = DatabricksDialect()
    assert str(TIMESTAMP()) == "DATETIME", "the generic name this exists to avoid"
    assert _type_text(TIMESTAMP(), d) == "TIMESTAMP"
    assert _type_text(sat.String(), d) == "STRING"


def test_a_type_the_dialect_cannot_compile_falls_back_to_its_plain_name():
    assert _type_text(sat.NullType(), object()) == "NULL"


def test_object_kinds_relabels_and_never_raises(monkeypatch):
    from schemagate import dialects

    class _Eng:
        class dialect:
            name = "sgtest_kinds"

    monkeypatch.setitem(dialects.OBJECT_KINDS, "sgtest_kinds", lambda e, s: {"orders_live": "STREAMING TABLE"})
    assert dialects.object_kinds(_Eng(), "s") == {"orders_live": "STREAMING TABLE"}

    def boom(e, s):
        raise RuntimeError("PERMISSION_DENIED on information_schema")
    monkeypatch.setitem(dialects.OBJECT_KINDS, "sgtest_kinds", boom)
    assert dialects.object_kinds(_Eng(), "s") == {}


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._rows[0][0] if self._rows else None


class _Conn:
    """Records the SQL and returns canned rows: enough to drive a dialect hook without a warehouse."""

    def __init__(self, rows, current=None):
        self.rows, self.current, self.sql = rows, current, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, stmt, params=None):
        self.sql.append((str(stmt), params))
        return _Rows(self.rows)

    def exec_driver_sql(self, sql):
        self.sql.append((sql, None))
        return _Rows([(self.current,)])


class _FakeEngine:
    def __init__(self, name, conn, host=None, database=None):
        import types
        self.dialect = types.SimpleNamespace(name=name, normalize_name=lambda n: n.lower(),
                                             denormalize_name=lambda n: n.upper())
        self.url = types.SimpleNamespace(host=host, database=database)
        self._conn = conn

    def connect(self):
        return self._conn


def test_snowflake_dynamic_tables_are_labelled_by_their_reflected_name():
    from schemagate import dialects
    conn = _Conn([("ORDERS_PER_MINUTE",)])
    out = dialects.object_kinds(_FakeEngine("snowflake", conn), "sgmv_test")
    assert out == {"orders_per_minute": "DYNAMIC TABLE"}
    sql, params = conn.sql[-1]
    assert "is_dynamic = 'YES'" in sql and params == {"s": "SGMV_TEST"}


def test_bigquery_materialized_views_are_labelled_bare_and_dataset_qualified():
    from schemagate import dialects
    conn = _Conn([("orders_per_minute", "MATERIALIZED VIEW")])
    out = dialects.object_kinds(_FakeEngine("bigquery", conn, host="proj", database="sales"), None)
    assert out == {"orders_per_minute": "MATERIALIZED VIEW", "sales.orders_per_minute": "MATERIALIZED VIEW"}
    assert "`proj.sales`.INFORMATION_SCHEMA.TABLES" in conn.sql[-1][0]


def test_bigquery_hook_refuses_a_dataset_name_it_would_have_to_quote():
    from schemagate import dialects
    conn = _Conn([])
    assert dialects.object_kinds(_FakeEngine("bigquery", conn, host="proj"), "sales`; DROP") == {}
    assert conn.sql == []


def test_bigquery_types_are_spelled_the_bigquery_way():
    pytest.importorskip("sqlalchemy_bigquery")
    from sqlalchemy_bigquery import BigQueryDialect
    from schemagate.dialects import NATIVE_TYPE_NAMES
    assert "bigquery" in NATIVE_TYPE_NAMES
    d = BigQueryDialect()
    assert str(sat.String()) == "VARCHAR", "the generic name this exists to avoid"
    assert _type_text(sat.String(), d) == "STRING"
    assert _type_text(sat.Float(), d) == "FLOAT64"

# --------------------------------------------------------------------------- live

PG_URL = os.environ.get("SCHEMAGATE_PG_URL") or os.environ.get("SGBENCH_PG_URL")
ORA_URL = os.environ.get("SCHEMAGATE_ORACLE_URL")

PG_SETUP = [
    "DROP MATERIALIZED VIEW IF EXISTS sgmv_orders_per_minute",
    "DROP MATERIALIZED VIEW IF EXISTS sgmv_secret_totals",
    "DROP TABLE IF EXISTS sgmv_orders",
    "DROP ROLE IF EXISTS sgmv_reader",
    "CREATE ROLE sgmv_reader NOLOGIN",
    "CREATE TABLE sgmv_orders (order_id int PRIMARY KEY, customer text, amount numeric(10,2), "
    "created_at timestamptz)",
    "INSERT INTO sgmv_orders SELECT g, 'c' || (g % 7), g * 1.5, now() - g * interval '1 second' "
    "FROM generate_series(1, 200) g",
    "CREATE MATERIALIZED VIEW sgmv_orders_per_minute AS SELECT date_trunc('minute', created_at) AS minute, "
    "count(*) AS order_count, sum(amount) AS revenue FROM sgmv_orders GROUP BY 1",
    "CREATE MATERIALIZED VIEW sgmv_secret_totals AS SELECT customer, sum(amount) AS total FROM sgmv_orders GROUP BY 1",
    "GRANT USAGE ON SCHEMA public TO sgmv_reader",
    "GRANT SELECT ON sgmv_orders, sgmv_orders_per_minute TO sgmv_reader",
]
PG_TEARDOWN = [
    "DROP MATERIALIZED VIEW IF EXISTS sgmv_orders_per_minute",
    "DROP MATERIALIZED VIEW IF EXISTS sgmv_secret_totals",
    "DROP TABLE IF EXISTS sgmv_orders",
    "REVOKE ALL ON SCHEMA public FROM sgmv_reader",
    "DROP ROLE IF EXISTS sgmv_reader",
]


def _run(engine, statements, ignore_errors=False):
    for s in statements:
        try:
            with engine.begin() as c:
                c.execute(text(s))
        except Exception:
            if not ignore_errors:
                raise


@pytest.fixture(scope="module")
def pg():
    if not PG_URL:
        pytest.skip("set SCHEMAGATE_PG_URL to run")
    eng = create_engine(PG_URL)
    _run(eng, PG_SETUP)
    try:
        yield eng
    finally:
        _run(eng, PG_TEARDOWN, ignore_errors=True)


def _doc(cat, name):
    return next(d for d in cat._docs.values() if d.name.lower() == name.lower())


@pytest.mark.live
def test_pg_the_materialized_view_is_selected_and_shown_as_one(pg):
    cat = Catalog().bootstrap(pg)
    mv = _doc(cat, "sgmv_orders_per_minute")
    assert mv.kind == "MATERIALIZED VIEW"
    assert "date_trunc" in (mv.definition or "").lower()
    sel = cat.select("how many orders per minute and revenue per minute", top_k=6)
    assert any(t.endswith("sgmv_orders_per_minute") for t in sel.table_names), sel.table_names
    ddl = sel.prompt_fragment()
    assert "MATERIALIZED VIEW public.sgmv_orders_per_minute" in ddl
    assert "created_at TIMESTAMP WITH TIME ZONE" in ddl or "minute TIMESTAMP WITH TIME ZONE" in ddl


@pytest.mark.live
def test_pg_grants_still_decide_who_sees_a_materialized_view(pg):
    from schemagate.grants import restrict_from_grants
    cat = Catalog().bootstrap(pg)
    rep = restrict_from_grants(cat, pg, report=True)
    assert not any("sgmv_" in q for q in rep.objects_unmatched), rep.objects_unmatched
    reader = Principal("db:sgmv_reader", roles=frozenset({"sgmv_reader"}))
    seen = {t.split(".")[-1] for t in cat.select("customer totals and orders per minute",
                                                 top_k=20, principal=reader).table_names}
    assert "sgmv_orders_per_minute" in seen
    assert "sgmv_secret_totals" not in seen, "no SELECT grant: the reader must not see it"


ORA_SETUP = [
    "CREATE TABLE sgmv_orders (order_id NUMBER PRIMARY KEY, customer VARCHAR2(20), amount NUMBER, "
    "created_at TIMESTAMP WITH TIME ZONE)",
    "INSERT INTO sgmv_orders VALUES (1, 'c1', 10, SYSTIMESTAMP)",
    "INSERT INTO sgmv_orders VALUES (2, 'c2', 20, SYSTIMESTAMP)",
    "CREATE MATERIALIZED VIEW sgmv_orders_per_customer AS SELECT customer, COUNT(*) AS order_count, "
    "SUM(amount) AS revenue FROM sgmv_orders GROUP BY customer",
]
ORA_TEARDOWN = ["DROP MATERIALIZED VIEW sgmv_orders_per_customer", "DROP TABLE sgmv_orders PURGE"]


@pytest.fixture(scope="module")
def ora():
    if not ORA_URL:
        pytest.skip("set SCHEMAGATE_ORACLE_URL to run")
    eng = create_engine(ORA_URL)
    _run(eng, ORA_TEARDOWN, ignore_errors=True)
    _run(eng, ORA_SETUP)
    try:
        yield eng
    finally:
        _run(eng, ORA_TEARDOWN, ignore_errors=True)


@pytest.mark.live
def test_oracle_the_materialized_view_is_in_the_catalog(ora):
    cat = Catalog().bootstrap(ora)
    mv = _doc(cat, "sgmv_orders_per_customer")
    assert mv.kind == "MATERIALIZED VIEW"
    assert "WITH TIME ZONE" in next(c.type for c in _doc(cat, "sgmv_orders").columns if c.name == "created_at")
    sel = cat.select("order count and revenue per customer", top_k=6)
    assert any(t.lower().endswith("sgmv_orders_per_customer") for t in sel.table_names), sel.table_names


@pytest.mark.live
def test_oracle_grants_cover_the_materialized_view(ora):
    from schemagate.grants import restrict_from_grants
    cat = Catalog().bootstrap(ora)
    rep = restrict_from_grants(cat, ora, report=True)
    assert not any("sgmv_orders_per_customer" in q.lower() for q in rep.objects_unmatched), rep.objects_unmatched
